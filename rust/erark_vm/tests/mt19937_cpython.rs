use erark_vm::abi::YieldReason;
use erark_vm::mt19937::{sha512, Mt19937, MT_N};

fn hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

fn assert_cpython_vectors(
    mut rng_state: Mt19937,
    exp_mt_head: [u32; 4],
    exp_mt_tail: [u32; 2],
    exp_u32: [u32; 5],
    exp_f64_bits: [u64; 5],
    exp_randints: [i64; 8],
    exp_choices: [usize; 10],
    exp_getrandbits: [u64; 8],
) {
    let st = rng_state.getstate();
    assert_eq!(st.version, 3);
    assert_eq!(st.index, MT_N);
    assert_eq!(&st.mt[..4], &exp_mt_head);
    assert_eq!(&st.mt[MT_N - 2..], &exp_mt_tail);

    let mut r_u32 = rng_state.clone();
    let u32s: Vec<u32> = (0..5).map(|_| r_u32.genrand_u32()).collect();
    assert_eq!(u32s.as_slice(), &exp_u32);

    let mut r_f64 = rng_state.clone();
    let fbits: Vec<u64> = (0..5).map(|_| r_f64.random().to_bits()).collect();
    assert_eq!(fbits.as_slice(), &exp_f64_bits);

    let mut r_ri = rng_state.clone();
    let ris: Vec<i64> = (0..8).map(|_| r_ri.randint(-10, 10).unwrap()).collect();
    assert_eq!(ris.as_slice(), &exp_randints);

    let mut r_ch = rng_state.clone();
    let weights = [0.5, 1.5, 3.0, 2.0];
    let chs: Vec<usize> = (0..10)
        .map(|_| r_ch.choices_index(&weights).unwrap())
        .collect();
    assert_eq!(chs.as_slice(), &exp_choices);

    let ks = [0u32, 1, 7, 32, 33, 48, 63, 64];
    let gbs: Vec<u64> = ks
        .iter()
        .map(|&k| rng_state.getrandbits(k).unwrap())
        .collect();
    assert_eq!(gbs.as_slice(), &exp_getrandbits);
}

#[test]
fn sha512_matches_cpython_hashlib() {
    assert_eq!(
        hex(&sha512(b"")),
        "cf83e1357eefb8bdf1542850d66d8007d620e4050b5715dc83f4a921d36ce9ce47d0d13c5d85f2b0ff8318d2877eec2f63b931bd47417a81a538327af927da3e"
    );
    assert_eq!(
        hex(&sha512(b"abc")),
        "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f"
    );
    assert_eq!(
        hex(&sha512(&[b'a'; 200])),
        "4b11459c33f52a22ee8236782714c150a3b2c60994e9acee17fe68947a3e6789f31e7668394592da7bef827cddca88c4e6f86e4df7ed1ae6cba71f3e98faee9f"
    );
}

#[test]
fn mt19937_cpython312_seed_zero() {
    assert_cpython_vectors(
        Mt19937::from_seed_int(0),
        [2147483648, 766982754, 497961170, 3952298588],
        [1057334138, 2902720905],
        [0xd82c07cd, 0x629f6fbe, 0xc2094cac, 0xe3e70682, 0x6baa9455],
        [
            0x3feb0580f98a7dbe,
            0x3fe84129978f9c1a,
            0x3fdaeaa51052e978,
            0x3fd092178fb945a6,
            0x3fe05c5ccdf19707,
        ],
        [2, 3, -9, -2, 6, 5, 2, -1],
        [3, 3, 2, 1, 2, 2, 3, 2, 2, 2],
        [
            0x0,
            0x1,
            0x31,
            0xc2094cac,
            0xe3e70682,
            0x42480a5d2f34,
            0x41717331f728b4fa,
            0x67a9c3787c65c1e5,
        ],
    );
}

#[test]
fn mt19937_cpython312_seed_101_and_neg_101() {
    for seed in [101i128, -101i128] {
        assert_cpython_vectors(
            Mt19937::from_seed_int(seed),
            [2147483648, 3093710910, 1075073805, 252742673],
            [156694491, 3739850838],
            [0x94c662cd, 0xd8dcb35f, 0x31db6e32, 0xe88b7591, 0xf71ab247],
            [
                0x3fe298cc5b6372cd,
                0x3fc8edb71e88b758,
                0x3feee3564a282b26,
                0x3fed9136f56f486d,
                0x3fdde599a0635ef8,
            ],
            [8, -4, 7, 1, 4, -9, 6, -4],
            [2, 1, 3, 3, 2, 2, 1, 1, 2, 2],
            [
                0x0,
                0x1,
                0x6c,
                0x31db6e32,
                0x1e88b7591,
                0xec898a0ac984,
                0x3bcb33465bd21b6a,
                0xa9d936500c6bdf0d,
            ],
        );
    }
}

#[test]
fn mt19937_cpython312_seed_102() {
    assert_cpython_vectors(
        Mt19937::from_seed_int(102),
        [2147483648, 449503413, 2304229388, 1841619782],
        [848656298, 2961881147],
        [0x25ee8c4c, 0xad219146, 0x9dafe6be, 0x5bb58492, 0x2b7087bd],
        [
            0x3fc2f7462ad21914,
            0x3fe3b5fcd56ed612,
            0x3fc5b843d8dee318,
            0x3fe6ccdb5ea4c725,
            0x3fe3735d20badd27,
        ],
        [-6, 9, 1, -5, 7, 9, -5, 2],
        [1, 2, 1, 2, 2, 2, 2, 2, 0, 2],
        [
            0x0,
            0x0,
            0x56,
            0x9dafe6be,
            0x5bb58492,
            0xb6668dee318d,
            0x4dcd748da931c942,
            0x6263f0db2eb749c1,
        ],
    );
}

#[test]
fn mt19937_cpython312_seed_bigint() {
    assert_cpython_vectors(
        Mt19937::from_seed_int((1i128 << 100) + 7),
        [2147483648, 3348466590, 4206461118, 526288615],
        [1370840456, 2769964928],
        [0x6a81b40c, 0x1518ea91, 0x53a6deb6, 0x88f43d2a, 0x8e81f6de],
        [
            0x3fdaa06d00a8c754,
            0x3fd4e9b7ac47a1e8,
            0x3fe1d03ed966b06b,
            0x3fe743c6af088736,
            0x3fdd185c9c9c76b4,
        ],
        [3, -8, 0, 7, 7, 1, 4, 8],
        [2, 2, 2, 3, 2, 2, 2, 3, 2, 2],
        [
            0x0,
            0x0,
            0xa,
            0x53a6deb6,
            0x188f43d2a,
            0xba1e59ac1aff,
            0x3a30b933c221cd9f,
            0x8f1fb584938ed6bf,
        ],
    );
}

#[test]
fn mt19937_cpython312_seed_str_sha512() {
    assert_cpython_vectors(
        Mt19937::from_seed_str("abc"),
        [2147483648, 3033767631, 3731467275, 1283546901],
        [1027075241, 206913776],
        [0xc5a367ff, 0xfd18d240, 0x8ee42c32, 0x75cfda88, 0xb5a3ec8b],
        [
            0x3fe8b46cfff46349,
            0x3fe1dc8585d73f6a,
            0x3fe6b47d93ab4973,
            0x3fd6ad492fa823c0,
            0x3fea7b69cb1952e5,
        ],
        [7, 4, 1, 1, -5, -2, -9, -4],
        [3, 2, 2, 2, 3, 3, 3, 1, 1, 3],
        [
            0x0,
            0x1,
            0x7e,
            0x8ee42c32,
            0x175cfda88,
            0x5ab5ead25cc8,
            0x69eda726f504781d,
            0xe8b6f57dc654b967,
        ],
    );

    assert_cpython_vectors(
        Mt19937::from_seed_str(""),
        [2147483648, 3998504632, 1077928791, 1497925970],
        [1433537355, 1946200131],
        [0xf5d15920, 0x7458f93c, 0x986ceb00, 0x34f68880, 0x6354bc50],
        [
            0x3feeba2b25d163e4,
            0x3fe30d9d60d3da22,
            0x3fd8d52f16ea3076,
            0x3fe7797eef02ec3e,
            0x3fcc44402db32d80,
        ],
        [4, 9, -4, 2, -3, 0, 9, -10],
        [3, 2, 2, 3, 1, 2, 2, 3, 2, 2],
        [
            0x0,
            0x1,
            0x3a,
            0x986ceb00,
            0x34f68880,
            0xbbcbdd460eca,
            0x1c444027c0bb0f86,
            0x57ebec07db32d819,
        ],
    );
}

#[test]
fn mt19937_million_draw_cpython312_checksums() {
    let mut r1 = Mt19937::from_seed_int(101);
    let mut acc1 = 0u64;
    for _ in 0..1_000_000 {
        acc1 = acc1.wrapping_mul(1_315_423_911).wrapping_add(r1.random().to_bits());
    }
    assert_eq!(acc1, 0x9770_61b1_03ff_279f);

    let mut r2 = Mt19937::from_seed_str("abc");
    let mut acc2 = 0u64;
    for _ in 0..1_000_000 {
        acc2 = acc2.wrapping_mul(1_315_423_911).wrapping_add(r2.random().to_bits());
    }
    assert_eq!(acc2, 0x4bbd_9711_a14d_b388);
}

#[test]
fn mt19937_state_roundtrip_and_traps() {
    let mut rng = Mt19937::from_seed_int(101);
    for _ in 0..700 {
        let _ = rng.random();
    }
    rng.set_gauss_next(Some(1.25));
    let saved = rng.getstate();
    let expected: Vec<u64> = (0..16).map(|_| rng.random().to_bits()).collect();

    rng.seed_str("other");
    assert_eq!(rng.gauss_next(), None);
    rng.setstate(saved.clone()).unwrap();
    assert_eq!(rng.gauss_next(), Some(1.25));
    let replayed: Vec<u64> = (0..16).map(|_| rng.random().to_bits()).collect();
    assert_eq!(replayed, expected);

    let mut bad_ver = saved.clone();
    bad_ver.version = 2;
    assert_eq!(rng.setstate(bad_ver), Err(YieldReason::DeoptTrap));

    let mut bad_idx = saved;
    bad_idx.index = MT_N + 1;
    assert_eq!(rng.setstate(bad_idx), Err(YieldReason::DeoptTrap));

    assert_eq!(rng.randbelow(0), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.randbelow_u128(0), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.randint(5, 4), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.choices_index(&[]), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.choices_index(&[0.0, 0.0]), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.choices_index(&[f64::NAN]), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.choices_index(&[f64::INFINITY]), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.getrandbits(65), Err(YieldReason::DeoptTrap));
    assert_eq!(rng.getrandbits_u128(129), Err(YieldReason::DeoptTrap));
}

#[test]
fn mt19937_cpython312_u128_wide_paths() {
    let mut r1 = Mt19937::from_seed_int(101);
    let full_i64: Vec<i64> = (0..6)
        .map(|_| r1.randint(i64::MIN, i64::MAX).unwrap())
        .collect();
    assert_eq!(
        full_i64,
        vec![
            6_403_189_993_313_297_101,
            -2_606_991_088_245_164_122,
            1_882_358_019_273_718_312,
            -3_901_072_525_628_312_787,
            5_220_661_480_021_728_737,
            8_690_370_870_326_840_580,
        ]
    );

    let mut r2 = Mt19937::from_seed_int(101);
    let ks = [0u32, 1, 32, 64, 65, 96, 127, 128];
    let wide_bits: Vec<u128> = ks
        .iter()
        .map(|&k| r2.getrandbits_u128(k).unwrap())
        .collect();
    assert_eq!(
        wide_bits,
        vec![
            0x0u128,
            0x1,
            0xd8dc_b35f,
            0xe88b_7591_31db_6e32,
            0x1_8a0a_c984_f71a_b247,
            0xc6bd_f0d7_7966_68d5_bd21_b6a,
            0x4d0f_bd52_36ea_fa28_80e6_b5d0_a9d9_3650,
            0x7c47_5718_49dc_9b34_eae3_732d_38c1_15d6,
        ]
    );

    let mut r3 = Mt19937::from_seed_int(101);
    let bound = (1u128 << 80) + 12_345;
    let wide_below: Vec<u128> = (0..4)
        .map(|_| r3.randbelow_u128(bound).unwrap())
        .collect();
    assert_eq!(
        wide_below,
        vec![
            0x63b6_d8dc_b35f_94c6_62cdu128,
            0xef2c_5bd2_1b6a_ec89_b7a6,
            0x7182_9a1f_7aa5_36ea_fa28,
            0xf88e_49dc_9b34_eae3_732d,
        ]
    );
}
