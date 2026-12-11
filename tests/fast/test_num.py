"""连续数值的转换、显示取整与随机浮动"""

import random
from fractions import Fraction
from unittest import mock

from Script.Core import num
from tests.fast.base import FastTestCase


class NumTest(FastTestCase):
    """exact、shown 与 jitter 的取值"""

    def test_exact_float_is_four_decimals(self) -> None:
        """浮点与分数按四位小数四舍六入五成双转为定点整数 Num"""
        self.assertEqual(num.exact(0.1), 1000)
        self.assertEqual(num.exact(1 / 3), 3333)
        self.assertEqual(num.exact(2 / 3), 6667)
        self.assertIs(type(num.exact(3)), int)
        self.assertEqual(num.exact(3), 30_000)
        self.assertEqual(num.exact("0.25"), 2500)
        self.assertEqual(num.exact(Fraction(7, 72)), 972)

    def test_shown_floors(self) -> None:
        """显示向下取整，负数也一样"""
        self.assertEqual(num.shown(num.exact(Fraction(7, 2))), 3)
        self.assertEqual(num.shown(num.exact(Fraction(-1, 2))), -1)
        self.assertIs(type(num.shown(num.exact(Fraction(7, 2)))), int)

    def test_jitter_draws_once(self) -> None:
        """jitter 只抽一次整百分比"""
        with mock.patch.object(random, "randint", return_value=90) as draw:
            self.assertEqual(
                num.jitter(num.from_int(10), 80, 120), num.from_int(9)
            )
        draw.assert_called_once_with(80, 120)

    def test_div_round_matches_fraction_round_all_signs_and_ties(self) -> None:
        """div_round 对正负、半数成双与超 53 位大整数均与 round(Fraction) 完全一致"""
        self.assertEqual(num.SCALE, 10_000)
        with self.assertRaises(ZeroDivisionError):
            num.div_round(1, 0)
        with self.assertRaises(ZeroDivisionError):
            num.div_round(0, 0)
        for a in range(-25, 26):
            for b in range(-12, 13):
                if b == 0:
                    continue
                self.assertEqual(
                    num.div_round(a, b),
                    round(Fraction(a, b)),
                    f"div_round({a}, {b}) mismatch",
                )
        big = 1 << 80
        for num_val, den_val in (
            (big + 1, 2),
            (big + 3, 2),
            (-(big + 1), 2),
            (-(big + 3), 2),
            (big + 1, -2),
            (-(big + 1), -2),
        ):
            self.assertEqual(
                num.div_round(num_val, den_val),
                round(Fraction(num_val, den_val)),
            )

    def test_fixed_point_primitives(self) -> None:
        """验证 from_int、from_ratio、mul_ratio、mul_fp 与 to_float 语义"""
        self.assertEqual(num.from_int(0), 0)
        self.assertEqual(num.from_int(1), 10_000)
        self.assertEqual(num.from_int(-5), -50_000)
        self.assertEqual(num.from_int(99_999), 999_990_000)

        self.assertEqual(num.from_ratio(11, 60), 1833)
        self.assertEqual(num.from_ratio(7, 72), 972)
        self.assertEqual(num.from_ratio(4, 5), 8000)
        self.assertEqual(num.from_ratio(3, 4), 7500)
        self.assertEqual(num.from_ratio(3, 8), 3750)
        self.assertEqual(num.from_ratio(1, 3), 3333)
        self.assertEqual(num.from_ratio(1, 12), 833)
        self.assertEqual(num.from_ratio(-1, 3), -3333)
        self.assertEqual(num.from_ratio(1, 20_000), 0)
        self.assertEqual(num.from_ratio(3, 20_000), 2)
        self.assertEqual(num.from_ratio(-1, 20_000), 0)
        self.assertEqual(num.from_ratio(-3, 20_000), -2)
        with self.assertRaises(ZeroDivisionError):
            num.from_ratio(1, 0)

        self.assertEqual(num.mul_ratio(num.Num(10_000), 3, 4), 7500)
        self.assertEqual(num.mul_ratio(num.Num(10_000), 1, 3), 3333)
        self.assertEqual(num.mul_ratio(num.Num(-10_000), 1, 3), -3334)
        self.assertEqual(num.mul_fp(num.Num(15_000), num.Num(20_000)), 30_000)
        self.assertEqual(num.mul_fp(num.Num(-15_000), num.Num(5_000)), -7_500)
        self.assertEqual(num.mul_fp(num.Num(-1), num.Num(1)), -1)
        self.assertEqual(num.to_float(num.Num(12_345)), 1.2345)
        self.assertEqual(num.to_float(num.Num(-5_000)), -0.5)
