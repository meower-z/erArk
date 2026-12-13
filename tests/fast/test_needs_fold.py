# -*- coding: UTF-8 -*-
"""
生理需求的 add 操作与直接用 min、max 夹住同值同类型
===================================================
直接写是 min(x + d, 上限) 与 max(x - d, 0)。结果在界以内、正好在界上、越过界，
needs.add 都与直接写的值相等、类型相同；needs.set 只换给出的项。
"""

from Script.Core import num
from Script.Core.num import Num
from Script.Modules.domains import needs
from tests import kernel_data
from tests.fast.base import FastTestCase

KINDS: dict[str, tuple[Num, Num, Num]] = {
    "whole": (num.from_int(230), num.from_int(5), num.from_int(240)),
    "fractional": (Num(2_395_000), Num(3_333), Num(2_405_000)),
    "small_step": (num.from_int(230), Num(972), num.from_int(240)),
}
""" 每种数值：(当前值, 每次加的量, 上限) """


class NeedsFoldTest(FastTestCase):
    """needs.add / needs.set 的结果与直接计算逐一比较"""

    def setUp(self) -> None:
        """初始化 0 号角色供需求写入"""
        super().setUp()
        self.world.chara(0, "博士")

    def _added(
        self,
        x: Num,
        by: Num,
        *,
        max: Num | None = None,
        min: Num | None = None,
    ) -> Num:
        with kernel_data.scratch():
            needs.set(0, tired=x)
            needs.add(0, "tired", by, max=max, min=min)
            value = needs.get(0, "tired")
        assert type(value) is int
        return Num(value)

    def assertSame(self, got: Num, want: Num) -> None:
        """
        值相等且类型相同
        Keyword arguments:
        got -- needs.add 的结果
        want -- 直接写的结果
        """
        self.assertEqual(got, want)
        self.assertIs(type(got), type(want))

    def test_capped_add(self) -> None:
        """加量后按上限夹住：低于、正好、高于上限"""
        for name, (start, by, cap) in KINDS.items():
            for steps in (0, 1, 2, 3, 100):
                with self.subTest(name, steps=steps):
                    x = Num(start + by * steps - by)
                    self.assertSame(
                        self._added(x, by, max=cap), Num(min(x + by, cap))
                    )
            with self.subTest(name, at="cap"):
                x = Num(cap - by)
                self.assertSame(
                    self._added(x, by, max=cap), Num(min(x + by, cap))
                )

    def test_floored_subtract(self) -> None:
        """减量后按 0 夹住：高于、正好、低于 0"""
        for name, (_, by, _) in KINDS.items():
            for x in (Num(by * 3), by, Num(0)):
                with self.subTest(name, x=x):
                    self.assertSame(
                        self._added(x, Num(-by), min=Num(0)),
                        Num(max(x - by, 0)),
                    )

    def test_set_replaces_given_stats(self) -> None:
        """set 只换给出的项，别的项不动"""
        with kernel_data.scratch():
            before = dict(needs.of(0))
            needs.set(0, milk=Num(46_250))
            needs.set(0, urine=Num(10_000), tired=Num(20_000))
            got = dict(needs.of(0))
        self.assertEqual(
            got,
            {**before, "urine": 10_000, "tired": 20_000, "milk": 46_250},
        )
