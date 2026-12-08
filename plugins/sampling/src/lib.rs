use std::error::Error;
use std::fmt;

const UNIT_FLOAT_SCALE: f64 = 1.0 / ((1u64 << 53) as f64);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SamplingError {
    ZeroState,
    InvalidBound,
    InvalidRange,
    NegativeWeight,
    NonFiniteWeight,
    TotalWeightOverflow,
    InvalidUnitSample,
    LengthMismatch { items: usize, weights: usize },
}

impl fmt::Display for SamplingError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SamplingError::ZeroState => write!(f, "rng state must not be all zeros"),
            SamplingError::InvalidBound => write!(f, "bound must be positive"),
            SamplingError::InvalidRange => write!(f, "low must be less than or equal to high"),
            SamplingError::NegativeWeight => write!(f, "weight must be non-negative"),
            SamplingError::NonFiniteWeight => write!(f, "weight must be finite"),
            SamplingError::TotalWeightOverflow => write!(f, "total weight must be finite"),
            SamplingError::InvalidUnitSample => {
                write!(f, "unit sample must be finite and in [0.0, 1.0)")
            }
            SamplingError::LengthMismatch { items, weights } => write!(
                f,
                "items length ({items}) does not match weights length ({weights})"
            ),
        }
    }
}

impl Error for SamplingError {}

#[inline]
fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9e37_79b9_7f4a_7c15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SamplingRng {
    state: [u64; 4],
}

impl SamplingRng {
    pub fn from_seed(seed: u64) -> Self {
        let mut sm = seed;
        let s0 = splitmix64(&mut sm);
        let s1 = splitmix64(&mut sm);
        let s2 = splitmix64(&mut sm);
        let s3 = splitmix64(&mut sm);
        Self {
            state: [s0, s1, s2, s3],
        }
    }

    pub fn from_state(state: [u64; 4]) -> Result<Self, SamplingError> {
        if state == [0, 0, 0, 0] {
            return Err(SamplingError::ZeroState);
        }
        Ok(Self { state })
    }

    #[inline]
    pub fn state(&self) -> [u64; 4] {
        self.state
    }

    #[inline]
    pub fn next_u64(&mut self) -> u64 {
        let result = self.state[1]
            .wrapping_mul(5)
            .rotate_left(7)
            .wrapping_mul(9);
        let t = self.state[1] << 17;

        self.state[2] ^= self.state[0];
        self.state[3] ^= self.state[1];
        self.state[1] ^= self.state[2];
        self.state[0] ^= self.state[3];
        self.state[2] ^= t;
        self.state[3] = self.state[3].rotate_left(45);

        result
    }

    #[inline]
    pub fn uniform_float(&mut self) -> f64 {
        ((self.next_u64() >> 11) as f64) * UNIT_FLOAT_SCALE
    }

    pub fn rand_below(&mut self, bound: u64) -> Result<u64, SamplingError> {
        if bound == 0 {
            return Err(SamplingError::InvalidBound);
        }
        let threshold = bound.wrapping_neg() % bound;
        loop {
            let r = self.next_u64();
            if r >= threshold {
                return Ok(r % bound);
            }
        }
    }

    pub fn randint(&mut self, low: i64, high: i64) -> Result<i64, SamplingError> {
        if low > high {
            return Err(SamplingError::InvalidRange);
        }
        let span = (high as i128 - low as i128 + 1) as u128;
        if span == (1u128 << 64) {
            let r = self.next_u64();
            return Ok((low as i128 + r as i128) as i64);
        }
        let offset = self.rand_below(span as u64)?;
        Ok((low as i128 + offset as i128) as i64)
    }

    pub fn choice_index(&mut self, count: usize) -> Option<usize> {
        if count == 0 {
            return None;
        }
        let idx = self
            .rand_below(count as u64)
            .expect("count is guaranteed positive");
        Some(idx as usize)
    }

    pub fn choice<'a, T>(&mut self, items: &'a [T]) -> Option<&'a T> {
        self.choice_index(items.len()).map(|idx| &items[idx])
    }

    pub fn weighted_index(&mut self, weights: &[f64]) -> Result<Option<usize>, SamplingError> {
        let dist = WeightedDistribution::new(weights)?;
        Ok(dist.sample_index(self))
    }

    pub fn weighted_choice<'a, T>(
        &mut self,
        items: &'a [T],
        weights: &[f64],
    ) -> Result<Option<&'a T>, SamplingError> {
        if items.len() != weights.len() {
            return Err(SamplingError::LengthMismatch {
                items: items.len(),
                weights: weights.len(),
            });
        }
        Ok(self.weighted_index(weights)?.map(|idx| &items[idx]))
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct WeightedDistribution {
    cumulative: Vec<f64>,
    total_weight: f64,
    last_positive_idx: Option<usize>,
}

impl WeightedDistribution {
    pub fn new(weights: &[f64]) -> Result<Self, SamplingError> {
        let mut cumulative = Vec::with_capacity(weights.len());
        let mut total = 0.0_f64;
        let mut last_positive_idx = None;
        for (idx, &w) in weights.iter().enumerate() {
            if !w.is_finite() {
                return Err(SamplingError::NonFiniteWeight);
            }
            if w < 0.0 {
                return Err(SamplingError::NegativeWeight);
            }
            if w > 0.0 {
                last_positive_idx = Some(idx);
            }
            total += w;
            cumulative.push(total);
        }
        if !total.is_finite() {
            return Err(SamplingError::TotalWeightOverflow);
        }
        Ok(Self {
            cumulative,
            total_weight: total,
            last_positive_idx,
        })
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.cumulative.len()
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.cumulative.is_empty()
    }

    #[inline]
    pub fn total_weight(&self) -> f64 {
        self.total_weight
    }

    pub fn select_unit(&self, u: f64) -> Result<Option<usize>, SamplingError> {
        if !u.is_finite() || !(0.0..1.0).contains(&u) {
            return Err(SamplingError::InvalidUnitSample);
        }
        let Some(last_pos) = self.last_positive_idx else {
            return Ok(None);
        };
        let target = u * self.total_weight;
        let idx = self.cumulative.partition_point(|&c| c <= target);
        if idx < self.cumulative.len() {
            Ok(Some(idx))
        } else {
            Ok(Some(last_pos))
        }
    }

    pub fn sample_index(&self, rng: &mut SamplingRng) -> Option<usize> {
        let last_pos = self.last_positive_idx?;
        let u = rng.uniform_float();
        let target = u * self.total_weight;
        let idx = self.cumulative.partition_point(|&c| c <= target);
        if idx < self.cumulative.len() {
            Some(idx)
        } else {
            Some(last_pos)
        }
    }

    pub fn sample_item<'a, T>(
        &self,
        rng: &mut SamplingRng,
        items: &'a [T],
    ) -> Result<Option<&'a T>, SamplingError> {
        if items.len() != self.cumulative.len() {
            return Err(SamplingError::LengthMismatch {
                items: items.len(),
                weights: self.cumulative.len(),
            });
        }
        Ok(self.sample_index(rng).map(|idx| &items[idx]))
    }
}

pub fn weighted_index(
    rng: &mut SamplingRng,
    weights: &[f64],
) -> Result<Option<usize>, SamplingError> {
    rng.weighted_index(weights)
}

pub fn weighted_choice<'a, T>(
    rng: &mut SamplingRng,
    items: &'a [T],
    weights: &[f64],
) -> Result<Option<&'a T>, SamplingError> {
    rng.weighted_choice(items, weights)
}

pub fn choice<'a, T>(rng: &mut SamplingRng, items: &'a [T]) -> Option<&'a T> {
    rng.choice(items)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic_sequence_and_state_roundtrip() {
        let mut a = SamplingRng::from_seed(0);
        let mut b = SamplingRng::from_seed(0);
        let mut c = SamplingRng::from_seed(1);

        let seq_a: Vec<u64> = (0..16).map(|_| a.next_u64()).collect();
        let seq_b: Vec<u64> = (0..16).map(|_| b.next_u64()).collect();
        let seq_c: Vec<u64> = (0..16).map(|_| c.next_u64()).collect();
        assert_eq!(seq_a, seq_b);
        assert_ne!(seq_a, seq_c);

        let saved = a.state();
        let mut restored = SamplingRng::from_state(saved).unwrap();
        for _ in 0..32 {
            assert_eq!(a.next_u64(), restored.next_u64());
        }
        assert_eq!(SamplingRng::from_state([0, 0, 0, 0]), Err(SamplingError::ZeroState));
    }

    #[test]
    fn uniform_float_and_integer_range_bounds() {
        let mut rng = SamplingRng::from_seed(42);
        for _ in 0..1000 {
            let f = rng.uniform_float();
            assert!((0.0..1.0).contains(&f));
            let b = rng.rand_below(7).unwrap();
            assert!(b < 7);
            let r = rng.randint(-3, 5).unwrap();
            assert!((-3..=5).contains(&r));
        }
        assert_eq!(rng.rand_below(0), Err(SamplingError::InvalidBound));
        assert_eq!(rng.rand_below(1), Ok(0));
        assert_eq!(rng.randint(5, 5), Ok(5));
        assert_eq!(rng.randint(6, 5), Err(SamplingError::InvalidRange));

        let full = rng.randint(i64::MIN, i64::MAX).unwrap();
        let _ = full;
    }

    #[test]
    fn unweighted_choice_and_empty_no_advance() {
        let mut rng = SamplingRng::from_seed(99);
        let state_before = rng.state();
        assert_eq!(rng.choice_index(0), None);
        assert_eq!(choice(&mut rng, &[] as &[&str]), None);
        assert_eq!(rng.state(), state_before);

        let items = ["alpha", "beta", "gamma"];
        let mut seen = [false; 3];
        for _ in 0..64 {
            let picked = *choice(&mut rng, &items).unwrap();
            let pos = items.iter().position(|&x| x == picked).unwrap();
            seen[pos] = true;
        }
        assert!(seen.iter().all(|&v| v));
    }

    #[test]
    fn weighted_validation_and_edge_cases() {
        let mut rng = SamplingRng::from_seed(7);
        let before = rng.state();
        assert_eq!(weighted_index(&mut rng, &[]), Ok(None));
        assert_eq!(weighted_index(&mut rng, &[0.0, 0.0, -0.0]), Ok(None));
        assert_eq!(rng.state(), before);

        assert_eq!(
            WeightedDistribution::new(&[1.0, -0.1]),
            Err(SamplingError::NegativeWeight)
        );
        assert_eq!(
            WeightedDistribution::new(&[0.0, -1.0]),
            Err(SamplingError::NegativeWeight)
        );
        assert_eq!(
            WeightedDistribution::new(&[1.0, f64::NAN]),
            Err(SamplingError::NonFiniteWeight)
        );
        assert_eq!(
            WeightedDistribution::new(&[1.0, f64::INFINITY]),
            Err(SamplingError::NonFiniteWeight)
        );
        assert_eq!(
            WeightedDistribution::new(&[1.0, f64::NEG_INFINITY]),
            Err(SamplingError::NonFiniteWeight)
        );
        assert_eq!(
            WeightedDistribution::new(&[1e308, 1e308]),
            Err(SamplingError::TotalWeightOverflow)
        );

        let items = ["a", "b"];
        assert_eq!(
            weighted_choice(&mut rng, &items, &[1.0]),
            Err(SamplingError::LengthMismatch {
                items: 2,
                weights: 1
            })
        );
    }

    #[test]
    fn weighted_never_selects_zero_weight_entries() {
        let dist = WeightedDistribution::new(&[0.0, 2.0, 0.0, 3.0, 0.0]).unwrap();
        assert_eq!(dist.len(), 5);
        assert!(!dist.is_empty());
        assert_eq!(dist.total_weight(), 5.0);

        assert_eq!(dist.select_unit(0.0), Ok(Some(1)));
        assert_eq!(dist.select_unit(0.3999999999), Ok(Some(1)));
        assert_eq!(dist.select_unit(0.4), Ok(Some(3)));
        assert_eq!(dist.select_unit(1.0 - f64::EPSILON / 2.0), Ok(Some(3)));
        assert_eq!(dist.select_unit(-0.1), Err(SamplingError::InvalidUnitSample));
        assert_eq!(dist.select_unit(1.0), Err(SamplingError::InvalidUnitSample));
        assert_eq!(dist.select_unit(f64::NAN), Err(SamplingError::InvalidUnitSample));

        let mut rng = SamplingRng::from_seed(12345);
        let mut counts = [0usize; 5];
        for _ in 0..2000 {
            let idx = dist.sample_index(&mut rng).unwrap();
            counts[idx] += 1;
        }
        assert_eq!(counts[0], 0);
        assert_eq!(counts[2], 0);
        assert_eq!(counts[4], 0);
        assert!(counts[1] > 700 && counts[1] < 900);
        assert!(counts[3] > 1100 && counts[3] < 1300);
    }

    #[test]
    fn weighted_distribution_matches_one_shot_weighted_index() {
        let weights = [0.0, 1.5, 0.0, 2.5, 6.0, 0.0];
        let dist = WeightedDistribution::new(&weights).unwrap();
        let mut rng_a = SamplingRng::from_seed(2026);
        let mut rng_b = SamplingRng::from_seed(2026);
        for _ in 0..200 {
            assert_eq!(
                dist.sample_index(&mut rng_a),
                rng_b.weighted_index(&weights).unwrap()
            );
        }
        assert_eq!(rng_a.state(), rng_b.state());
    }

    #[test]
    fn weighted_distribution_sample_item_and_length_mismatch() {
        let dist = WeightedDistribution::new(&[0.0, 1.0, 0.0]).unwrap();
        let mut rng = SamplingRng::from_seed(11);
        let items = ["zero_a", "winner", "zero_b"];
        assert_eq!(dist.sample_item(&mut rng, &items), Ok(Some(&"winner")));
        assert_eq!(
            dist.sample_item(&mut rng, &["only_one"]),
            Err(SamplingError::LengthMismatch {
                items: 1,
                weights: 3
            })
        );
    }
}
