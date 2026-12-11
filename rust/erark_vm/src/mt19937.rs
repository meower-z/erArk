//! Bit-identical CPython 3.12 Mersenne Twister (`MT19937`) and FIPS 180-4 SHA-512 seeder.
//!
//! Matches `Modules/_randommodule.c` and `Lib/random.py` in CPython 3.12 line-for-line:
//! - `seed_u32_slice` (`init_by_array`)
//! - `seed_int` (signed integer; negative values use `abs(n)` like CPython)
//! - `seed_bytes_sha512` / `seed_str` (version-2 `int.from_bytes(b + sha512(b).digest())`)
//! - Version-3 `getstate` / `setstate`
//! - `genrand_u32`, `getrandbits_u64`, `getrandbits_words`
//! - 53-bit `random()`
//! - `_randbelow_with_getrandbits`, `randint`, and `choices_index` (`accumulate` + `bisect_right`)

use crate::abi::YieldReason;

/// Mersenne Twister state vector length.
pub const MT_N: usize = 624;
/// Mersenne Twister middle word offset.
pub const MT_M: usize = 397;
/// CPython `random.getstate()` format version.
pub const MT_STATE_VERSION: u32 = 3;

const MATRIX_A: u32 = 0x9908_b0df;
const UPPER_MASK: u32 = 0x8000_0000;
const LOWER_MASK: u32 = 0x7fff_ffff;

/// Serializable CPython version-3 MT19937 state tuple `(3, (mt[0..624], index), gauss_next)`.
#[derive(Debug, Clone, PartialEq)]
pub struct Mt19937State {
    pub version: u32,
    pub mt: [u32; MT_N],
    pub index: usize,
    pub gauss_next: Option<f64>,
}

/// Bit-identical CPython 3.12 MT19937 pseudorandom number generator.
#[derive(Debug, Clone)]
pub struct Mt19937 {
    mt: [u32; MT_N],
    index: usize,
    gauss_next: Option<f64>,
}

impl Default for Mt19937 {
    fn default() -> Self {
        Self::from_seed_int(0)
    }
}

impl Mt19937 {
    /// Create a generator seeded from a signed integer (matches `random.Random(seed)`).
    pub fn from_seed_int(seed: i128) -> Self {
        let mut rng = Self {
            mt: [0u32; MT_N],
            index: MT_N,
            gauss_next: None,
        };
        rng.seed_int(seed);
        rng
    }

    /// Create a generator seeded from UTF-8 string bytes via CPython version-2 SHA-512 seeding.
    pub fn from_seed_str(seed: &str) -> Self {
        let mut rng = Self {
            mt: [0u32; MT_N],
            index: MT_N,
            gauss_next: None,
        };
        rng.seed_str(seed);
        rng
    }

    /// Create a generator seeded from raw bytes via CPython version-2 SHA-512 seeding.
    pub fn from_seed_bytes(seed: &[u8]) -> Self {
        let mut rng = Self {
            mt: [0u32; MT_N],
            index: MT_N,
            gauss_next: None,
        };
        rng.seed_bytes_sha512(seed);
        rng
    }

    /// Initialize internal state from a single `u32` (`init_genrand` in `_randommodule.c`).
    fn init_genrand(&mut self, s: u32) {
        self.mt[0] = s;
        for i in 1..MT_N {
            let prev = self.mt[i - 1];
            self.mt[i] = 1_812_433_253u32
                .wrapping_mul(prev ^ (prev >> 30))
                .wrapping_add(i as u32);
        }
        self.index = MT_N;
    }

    /// Seed from little-endian `u32` words (`init_by_array` in `_randommodule.c`).
    ///
    /// An empty slice is treated identically to `&[0]` (matching CPython `seed(0)`).
    pub fn seed_u32_slice(&mut self, key: &[u32]) {
        let fallback = [0u32];
        let key = if key.is_empty() { &fallback } else { key };

        self.init_genrand(19_650_218u32);
        let key_len = key.len();
        let mut i: usize = 1;
        let mut j: usize = 0;
        let mut k: usize = if MT_N > key_len { MT_N } else { key_len };

        while k > 0 {
            let prev = self.mt[i - 1];
            self.mt[i] = (self.mt[i] ^ ((prev ^ (prev >> 30)).wrapping_mul(1_664_525u32)))
                .wrapping_add(key[j])
                .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= MT_N {
                self.mt[0] = self.mt[MT_N - 1];
                i = 1;
            }
            if j >= key_len {
                j = 0;
            }
            k -= 1;
        }

        for _ in 0..(MT_N - 1) {
            let prev = self.mt[i - 1];
            self.mt[i] = (self.mt[i] ^ ((prev ^ (prev >> 30)).wrapping_mul(1_566_083_941u32)))
                .wrapping_sub(i as u32);
            i += 1;
            if i >= MT_N {
                self.mt[0] = self.mt[MT_N - 1];
                i = 1;
            }
        }

        self.mt[0] = UPPER_MASK;
        self.index = MT_N;
        self.gauss_next = None;
    }

    /// Seed from a signed integer (`random.seed(n)` in CPython uses `abs(n)` in LE `u32` words).
    pub fn seed_int(&mut self, n: i128) {
        let mut mag = n.unsigned_abs();
        if mag == 0 {
            self.seed_u32_slice(&[0u32]);
            return;
        }
        let mut words = [0u32; 4];
        let mut len = 0usize;
        while mag > 0 {
            words[len] = (mag & 0xFFFF_FFFF) as u32;
            mag >>= 32;
            len += 1;
        }
        self.seed_u32_slice(&words[..len]);
    }

    /// Seed from arbitrary-precision little-endian `u32` magnitude words (strips trailing zeros).
    pub fn seed_bigint_le_words(&mut self, words: &[u32]) {
        let mut end = words.len();
        while end > 0 && words[end - 1] == 0 {
            end -= 1;
        }
        if end == 0 {
            self.seed_u32_slice(&[0u32]);
        } else {
            self.seed_u32_slice(&words[..end]);
        }
    }

    /// Seed from raw bytes using CPython 3.12 version-2 SHA-512 seeding:
    /// `int.from_bytes(data + sha512(data).digest(), "big")`.
    pub fn seed_bytes_sha512(&mut self, data: &[u8]) {
        let digest = sha512(data);
        let mut combined = Vec::with_capacity(data.len() + digest.len());
        combined.extend_from_slice(data);
        combined.extend_from_slice(&digest);

        let mut words = Vec::with_capacity(combined.len().div_ceil(4));
        let mut end = combined.len();
        while end > 0 {
            let start = end.saturating_sub(4);
            let mut w = 0u32;
            for &byte in &combined[start..end] {
                w = (w << 8) | (byte as u32);
            }
            words.push(w);
            end = start;
        }
        self.seed_bigint_le_words(&words);
    }

    /// Seed from a UTF-8 string using CPython 3.12 version-2 seeding.
    pub fn seed_str(&mut self, s: &str) {
        self.seed_bytes_sha512(s.as_bytes());
    }

    /// Snapshot version-3 state matching `random.getstate()`.
    pub fn getstate(&self) -> Mt19937State {
        Mt19937State {
            version: MT_STATE_VERSION,
            mt: self.mt,
            index: self.index,
            gauss_next: self.gauss_next,
        }
    }

    /// Restore version-3 state matching `random.setstate(state)`.
    pub fn setstate(&mut self, state: Mt19937State) -> Result<(), YieldReason> {
        if state.version != MT_STATE_VERSION || state.index > MT_N {
            return Err(YieldReason::DeoptTrap);
        }
        self.mt = state.mt;
        self.index = state.index;
        self.gauss_next = state.gauss_next;
        Ok(())
    }

    /// Access cached `gauss_next` (kept in sync with Python `Random.gauss_next`).
    pub const fn gauss_next(&self) -> Option<f64> {
        self.gauss_next
    }

    /// Update cached `gauss_next`.
    pub fn set_gauss_next(&mut self, val: Option<f64>) {
        self.gauss_next = val;
    }

    /// Generate the next raw 32-bit unsigned integer (`genrand_uint32` in `_randommodule.c`).
    #[inline]
    pub fn genrand_u32(&mut self) -> u32 {
        const MAG01: [u32; 2] = [0u32, MATRIX_A];

        if self.index >= MT_N {
            for kk in 0..(MT_N - MT_M) {
                let y = (self.mt[kk] & UPPER_MASK) | (self.mt[kk + 1] & LOWER_MASK);
                self.mt[kk] = self.mt[kk + MT_M] ^ (y >> 1) ^ MAG01[(y & 1) as usize];
            }
            for kk in (MT_N - MT_M)..(MT_N - 1) {
                let y = (self.mt[kk] & UPPER_MASK) | (self.mt[kk + 1] & LOWER_MASK);
                self.mt[kk] =
                    self.mt[kk + MT_M - MT_N] ^ (y >> 1) ^ MAG01[(y & 1) as usize];
            }
            let y = (self.mt[MT_N - 1] & UPPER_MASK) | (self.mt[0] & LOWER_MASK);
            self.mt[MT_N - 1] = self.mt[MT_M - 1] ^ (y >> 1) ^ MAG01[(y & 1) as usize];
            self.index = 0;
        }

        let mut y = self.mt[self.index];
        self.index += 1;

        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^= y >> 18;
        y
    }

    /// Generate a 53-bit IEEE-754 uniform float in `[0.0, 1.0)` (`random_random` in `_randommodule.c`).
    #[inline]
    pub fn random(&mut self) -> f64 {
        let a = (self.genrand_u32() >> 5) as f64;
        let b = (self.genrand_u32() >> 6) as f64;
        (a * 67_108_864.0 + b) * (1.0 / 9_007_199_254_740_992.0)
    }

    /// Generate `k` random bits into little-endian `u32` words (`random_getrandbits`).
    pub fn getrandbits_words(&mut self, k: u32) -> Vec<u32> {
        if k == 0 {
            return Vec::new();
        }
        if k <= 32 {
            return vec![self.genrand_u32() >> (32 - k)];
        }
        let words = (((k - 1) / 32) + 1) as usize;
        let mut out = Vec::with_capacity(words);
        let mut remaining = k;
        for _ in 0..words {
            let mut r = self.genrand_u32();
            if remaining < 32 {
                r >>= 32 - remaining;
            }
            out.push(r);
            remaining = remaining.saturating_sub(32);
        }
        out
    }

    /// Generate `k` random bits (`0 <= k <= 64`) as a `u64` (`random_getrandbits`).
    #[inline]
    pub fn getrandbits(&mut self, k: u32) -> Result<u64, YieldReason> {
        if k == 0 {
            return Ok(0);
        }
        if k <= 32 {
            return Ok((self.genrand_u32() >> (32 - k)) as u64);
        }
        if k <= 64 {
            let lo = self.genrand_u32() as u64;
            let hi = (self.genrand_u32() >> (64 - k)) as u64;
            return Ok(lo | (hi << 32));
        }
        Err(YieldReason::DeoptTrap)
    }

    /// Generate `k` random bits (`0 <= k <= 128`) as a `u128`.
    fn getrandbits_u128(&mut self, k: u32) -> u128 {
        if k == 0 {
            return 0;
        }
        if k <= 32 {
            return (self.genrand_u32() >> (32 - k)) as u128;
        }
        let words = (((k - 1) / 32) + 1) as usize;
        let mut remaining = k;
        let mut acc = 0u128;
        for i in 0..words {
            let mut r = self.genrand_u32();
            if remaining < 32 {
                r >>= 32 - remaining;
            }
            acc |= (r as u128) << (i * 32);
            remaining = remaining.saturating_sub(32);
        }
        acc
    }

    /// Exact CPython 3.12 `Random._randbelow_with_getrandbits(n)` for `n > 0`.
    ///
    /// Note: even for `n == 1`, CPython calls `getrandbits(1)` in a rejection loop.
    #[inline]
    pub fn randbelow(&mut self, n: u64) -> Result<u64, YieldReason> {
        if n == 0 {
            return Err(YieldReason::DeoptTrap);
        }
        let k = 64 - n.leading_zeros();
        loop {
            let r = self.getrandbits(k)?;
            if r < n {
                return Ok(r);
            }
        }
    }

    /// Exact CPython 3.12 `Random._randbelow_with_getrandbits(n)` for `u128` widths.
    fn randbelow_u128(&mut self, n: u128) -> Result<u128, YieldReason> {
        if n == 0 {
            return Err(YieldReason::DeoptTrap);
        }
        let k = 128 - n.leading_zeros();
        loop {
            let r = self.getrandbits_u128(k);
            if r < n {
                return Ok(r);
            }
        }
    }

    /// Exact CPython 3.12 `Random.randint(lo, hi)` (inclusive `[lo, hi]`).
    pub fn randint(&mut self, lo: i64, hi: i64) -> Result<i64, YieldReason> {
        if hi < lo {
            return Err(YieldReason::DeoptTrap);
        }
        let width = (hi as i128 - lo as i128 + 1) as u128;
        let off = if width <= u64::MAX as u128 {
            self.randbelow(width as u64)? as u128
        } else {
            self.randbelow_u128(width)?
        };
        Ok((lo as i128 + off as i128) as i64)
    }

    /// Exact CPython 3.12 `Random.choices(range(len), weights=weights, k=1)[0]`.
    ///
    /// Builds left-to-right cumulative sums matching `itertools.accumulate(weights)` and
    /// selects via `bisect.bisect_right(cum_weights, self.random() * total, 0, len - 1)`.
    pub fn choices_index(&mut self, weights: &[f64]) -> Result<usize, YieldReason> {
        if weights.is_empty() {
            return Err(YieldReason::DeoptTrap);
        }
        let mut cum = Vec::with_capacity(weights.len());
        let mut acc = 0.0f64;
        for &w in weights {
            acc += w;
            cum.push(acc);
        }
        let total = acc;
        if !(total > 0.0 && total.is_finite()) {
            return Err(YieldReason::DeoptTrap);
        }
        let target = self.random() * total;
        let mut lo = 0usize;
        let mut hi = cum.len() - 1;
        while lo < hi {
            let mid = (lo + hi) / 2;
            if target < cum[mid] {
                hi = mid;
            } else {
                lo = mid + 1;
            }
        }
        Ok(lo)
    }
}

/// Pure-Rust FIPS 180-4 SHA-512 (zero external crate dependencies).
pub fn sha512(input: &[u8]) -> [u8; 64] {
    const H_INIT: [u64; 8] = [
        0x6a09e667f3bcc908,
        0xbb67ae8584caa73b,
        0x3c6ef372fe94f82b,
        0xa54ff53a5f1d36f1,
        0x510e527fade682d1,
        0x9b05688c2b3e6c1f,
        0x1f83d9abfb41bd6b,
        0x5be0cd19137e2179,
    ];

    const K: [u64; 80] = [
        0x428a2f98d728ae22, 0x7137449123ef65cd, 0xb5c0fbcfec4d3b2f, 0xe9b5dba58189dbbc,
        0x3956c25bf348b538, 0x59f111f1b605d019, 0x923f82a4af194f9b, 0xab1c5ed5da6d8118,
        0xd807aa98a3030242, 0x12835b0145706fbe, 0x243185be4ee4b28c, 0x550c7dc3d5ffb4e2,
        0x72be5d74f27b896f, 0x80deb1fe3b1696b1, 0x9bdc06a725c71235, 0xc19bf174cf692694,
        0xe49b69c19ef14ad2, 0xefbe4786384f25e3, 0x0fc19dc68b8cd5b5, 0x240ca1cc77ac9c65,
        0x2de92c6f592b0275, 0x4a7484aa6ea6e483, 0x5cb0a9dcbd41fbd4, 0x76f988da831153b5,
        0x983e5152ee66dfab, 0xa831c66d2db43210, 0xb00327c898fb213f, 0xbf597fc7beef0ee4,
        0xc6e00bf33da88fc2, 0xd5a79147930aa725, 0x06ca6351e003826f, 0x142929670a0e6e70,
        0x27b70a8546d22ffc, 0x2e1b21385c26c926, 0x4d2c6dfc5ac42aed, 0x53380d139d95b3df,
        0x650a73548baf63de, 0x766a0abb3c77b2a8, 0x81c2c92e47edaee6, 0x92722c851482353b,
        0xa2bfe8a14cf10364, 0xa81a664bbc423001, 0xc24b8b70d0f89791, 0xc76c51a30654be30,
        0xd192e819d6ef5218, 0xd69906245565a910, 0xf40e35855771202a, 0x106aa07032bbd1b8,
        0x19a4c116b8d2d0c8, 0x1e376c085141ab53, 0x2748774cdf8eeb99, 0x34b0bcb5e19b48a8,
        0x391c0cb3c5c95a63, 0x4ed8aa4ae3418acb, 0x5b9cca4f7763e373, 0x682e6ff3d6b2b8a3,
        0x748f82ee5defb2fc, 0x78a5636f43172f60, 0x84c87814a1f0ab72, 0x8cc702081a6439ec,
        0x90befffa23631e28, 0xa4506cebde82bde9, 0xbef9a3f7b2c67915, 0xc67178f2e372532b,
        0xca273eceea26619c, 0xd186b8c721c0c207, 0xeada7dd6cde0eb1e, 0xf57d4f7fee6ed178,
        0x06f067aa72176fba, 0x0a637dc5a2c898a6, 0x113f9804bef90dae, 0x1b710b35131c471b,
        0x28db77f523047d84, 0x32caab7b40c72493, 0x3c9ebe0a15c9bebc, 0x431d67c49c100d4c,
        0x4cc5d4becb3e42b6, 0x597f299cfc657e2a, 0x5fcb6fab3ad6faec, 0x6c44198c4a475817,
    ];

    let bit_len = (input.len() as u128) * 8;
    let padded_len = (input.len() + 17).div_ceil(128) * 128;
    let mut msg = Vec::with_capacity(padded_len);
    msg.extend_from_slice(input);
    msg.push(0x80);
    msg.resize(padded_len - 16, 0);
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut h = H_INIT;
    let mut w = [0u64; 80];

    for chunk in msg.chunks_exact(128) {
        for (i, word_bytes) in chunk.chunks_exact(8).enumerate() {
            w[i] = u64::from_be_bytes([
                word_bytes[0],
                word_bytes[1],
                word_bytes[2],
                word_bytes[3],
                word_bytes[4],
                word_bytes[5],
                word_bytes[6],
                word_bytes[7],
            ]);
        }
        for i in 16..80 {
            let s0 = w[i - 15].rotate_right(1) ^ w[i - 15].rotate_right(8) ^ (w[i - 15] >> 7);
            let s1 = w[i - 2].rotate_right(19) ^ w[i - 2].rotate_right(61) ^ (w[i - 2] >> 6);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }

        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..80 {
            let s1 = e.rotate_right(14) ^ e.rotate_right(18) ^ e.rotate_right(41);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(28) ^ a.rotate_right(34) ^ a.rotate_right(39);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }

        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }

    let mut out = [0u8; 64];
    for (i, word) in h.iter().enumerate() {
        out[i * 8..(i + 1) * 8].copy_from_slice(&word.to_be_bytes());
    }
    out
}
