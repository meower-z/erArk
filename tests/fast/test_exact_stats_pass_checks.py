# -*- coding: UTF-8 -*-
"""
分数数值通过游戏状态自检与读档修复
================================
随时间结算的连续数值（num.Num）可以是 Fraction。读档先跑读档修补步骤（reset.STEPS 的 repairs），
回合开始再跑自检：两者都要把 n + 1/3 当作合法数值，与整数 n 判得一样，修复也不能把分数改掉。
"""

from typing import cast

from Script.Core import num
from Script.Kernel import core
from Script.Modules.domains import h_meters, needs, status
from tests import hunger_level as hunger
from Script.Modules.save_load import reset
from plugins.game_state_invariant_check.check_registry import get_all_checks
from tests.fast.base import FastTestCase
from tests import kernel_data

THIRD = num.from_ratio(1, 3)
""" 加到每个数值上的零头 """
H_METERS = {"eja": num.from_int(100), "semen": num.from_int(10)}
""" h.meters 里的连续数值与测试用的整数部分，都在各自量程内 """
NEEDS = {
    "tired": num.from_int(48),
    "urine": num.from_int(100),
    "hit": num.from_int(500),
    "mana": num.from_int(500),
    "sanity": num.from_int(50),
    "sleep": num.from_int(66),
}
HUNGER_LEVEL = num.from_int(38)
""" body.needs 里的数值与测试用的整数部分，都在各自量程内 """


class ExactStatsPassChecksTest(FastTestCase):
    """自检与读档修复接受分数数值"""

    def setUp(self) -> None:
        """
        玩家与一名干员，数值上限足够大。GameState 数据的读写记在 core.world().speculate() 开的缓冲区里
        Keyword arguments:
        无
        Return arguments:
        无
        """
        super().setUp()
        self.charas = [
            self.world.chara(0, "博士"),
            self.world.chara(1, "干员"),
        ]
        self.enterContext(kernel_data.scratch())
        for chara in self.charas:
            kernel_data.set_needs(
                chara.cid, hit_max=1000, mana_max=1000, sanity_max=100
            )
            h_meters.set(chara.cid, semen_max=100)

    def set_stats(self, extra: num.Num) -> None:
        """
        把每个连续数值与生理需求设为整数部分加 extra，状态值 0 号设为 1 加 extra
        Keyword arguments:
        extra -- 零头（0 时数值都是整倍数）
        """
        for chara in self.charas:
            h_meters.set(
                chara.cid,
                **cast(
                    h_meters.HMetersUpdate,
                    {k: num.Num(v + extra) for k, v in H_METERS.items()},
                ),
            )
            needs.set(
                chara.cid,
                **cast(
                    needs.NeedsUpdate,
                    {k: num.Num(v + extra) for k, v in NEEDS.items()},
                ),
            )
            hunger.set(chara.cid, num.Num(HUNGER_LEVEL + extra))
            kernel_data.put(
                status.set, chara.cid, 0, num.Num(num.from_int(1) + extra)
            )

    def failures(self) -> set[tuple[str, str]]:
        """
        跑全部自检
        Keyword arguments:
        无
        Return arguments:
        set -- (检查编号, 涉及的角色id) 的集合
        """
        found = set()
        for check_id, (_name, run) in get_all_checks().items():
            for failure in run():
                found.add((check_id, str(failure.involved_character_ids)))
        return found

    def test_checks_judge_fractions_like_whole_numbers(self) -> None:
        """数值带 1/3 的零头时，自检报告的失败与整数时相同"""
        self.set_stats(num.Num(0))
        whole = self.failures()
        self.set_stats(THIRD)
        self.assertEqual(self.failures(), whole)

    def test_load_repair_keeps_fractions(self) -> None:
        """读档修补步骤不改带零头的数值并照常运行"""
        self.set_stats(THIRD)
        repairs = next(step for step in reset.STEPS if step.name == "repairs")
        repairs.run(core.world(), {"cause": "load"})
        for chara in self.charas:
            with self.subTest(chara=chara.cid):
                meters = h_meters.of(chara.cid).items()
                self.assertEqual(
                    {k: v for k, v in meters if k in H_METERS},
                    {k: v + THIRD for k, v in H_METERS.items()},
                )
                stats = needs.of(chara.cid).items()
                self.assertEqual(
                    {k: v for k, v in stats if k in NEEDS},
                    {k: v + THIRD for k, v in NEEDS.items()},
                )
                self.assertEqual(hunger.get(chara.cid), HUNGER_LEVEL + THIRD)
                self.assertEqual(
                    status.of(chara.cid)[0], num.from_int(1) + THIRD
                )
