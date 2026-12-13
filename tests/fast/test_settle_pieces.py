# -*- coding: UTF-8 -*-
"""
随时间变化的数值按分钟精确结算：怎么切段，合计都与整段一样
==========================================================
- 8 分钟按 1+7、5+3、八个 1 分钟切开结算，与整段 8 分钟结算得到的疲劳、睡眠中减少的疲劳、玩家的精液、
  视觉系技艺消耗的理智、醉酒值完全相同，且等于手算的精确值（这几项没有随机抽取）。
- 精液吸收与饥饿在 5 分钟格上等于手算值（随机浮动固定为 100%）。
"""

import datetime
from collections.abc import Callable
from fractions import Fraction
from unittest import mock

from plugins import clock_beat_registry, hunger as hunger_plugin
from Script.Core import constant, num
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Modules.domains import (
    dirty,
    h_meters,
    hunger,
    needs,
    player_ability,
)
from Script.Settle import realtime_settle
from tests.fast.base import FastTestCase
from tests import kernel_data
from tests.chara_activity import behave
from Script.Modules.domains import identity

CUTS = {
    "8": [0, 8],
    "1+7": [0, 1, 8],
    "5+3": [0, 5, 8],
    "8x1": list(range(9)),
}
""" 8 分钟的四种切法：从开局时刻算起的切点分钟数 """


class SettlePiecesTest(FastTestCase):
    """分段结算的合计与精确值"""

    def behave(self, who: int, behavior_id: str, minutes: int) -> None:
        """
        角色从开局时刻起做一个行为
        Keyword arguments:
        who -- 角色id
        behavior_id -- 行为id
        minutes -- 分钟数
        """
        behave(who, behavior_id, start_time=game_time.now(), duration=minutes)

    def settle(self, who: int, cuts: list[int]) -> None:
        """
        从开局时刻起按切点依次结算，每段从上一个切点到下一个
        Keyword arguments:
        who -- 角色id
        cuts -- 从开局时刻算起的切点分钟数，递增
        """
        start = game_time.now()
        for since, now in zip(cuts, cuts[1:], strict=False):
            realtime_settle.character_aotu_change_value(
                who,
                start + datetime.timedelta(minutes=now),
                start + datetime.timedelta(minutes=since),
            )

    def by_cuts(
        self,
        prepare: Callable[[], identity.Identity],
        read: Callable[[identity.Identity], object],
    ) -> dict[str, object]:
        """
        每种切法在复原的世界里各结算一次，读写的 GameState 数据记在以复原后的状态为底的缓冲区里
        Keyword arguments:
        prepare -- 造出角色、摆好行为，返回要读的角色
        read -- 结算后读出的数值
        Return arguments:
        dict -- 切法到读出的数值
        """
        out = {}
        for name, cuts in CUTS.items():
            self.world.reset()
            with kernel_data.scratch():
                chara = prepare()
                self.settle(chara.cid, cuts)
                out[name] = read(chara)
        return out

    def assert_exact(self, values: dict[str, object], expected: int) -> None:
        """
        四种切法都等于手算值
        Keyword arguments:
        values -- 切法 -> 读出的数值
        expected -- 手算的精确值
        """
        self.assertEqual(values, dict.fromkeys(CUTS, expected))

    def npc(self, behavior_id: str) -> identity.Identity:
        """
        造玩家与一名干员，干员从开局时刻起做 8 分钟的 behavior_id
        Keyword arguments:
        behavior_id -- 行为id
        Return arguments:
        Character -- 干员
        """
        self.world.chara(0, "博士")
        chara = self.world.chara(1, "干员")
        self.behave(1, behavior_id, 8)
        return chara

    def test_tired(self) -> None:
        """干员醒着等待 8 分钟：疲劳每分钟加 972，合计 7776"""

        def prepare() -> identity.Identity:
            chara = self.npc(constant.Behavior.WAIT)
            needs.set(chara.cid, tired=num.Num(0))
            return chara

        self.assert_exact(
            self.by_cuts(prepare, lambda c: needs.of(c.cid)["tired"]),
            8 * 972,
        )

    def test_sleep_tired(self) -> None:
        """睡 8 分钟：疲劳 100 每分钟减 3333，合计减 26664"""

        def prepare() -> identity.Identity:
            chara = self.npc(constant.Behavior.SLEEP)
            needs.set(chara.cid, tired=num.from_int(100))
            return chara

        self.assert_exact(
            self.by_cuts(prepare, lambda c: needs.of(c.cid)["tired"]),
            num.from_int(100) - 8 * 3333,
        )

    def test_player_semen(self) -> None:
        """玩家等待 8 分钟：精液加 8 * 500 = 4000"""

        def prepare() -> identity.Identity:
            player = self.world.chara(0, "博士")
            h_meters.set(0, semen=num.Num(0), semen_max=100)
            self.behave(0, constant.Behavior.WAIT, 8)
            return player

        self.assert_exact(
            self.by_cuts(prepare, lambda c: h_meters.of(c.cid)["semen"]),
            4000,
        )

    def test_visual_sanity(self) -> None:
        """视觉系技艺开着等待 8 分钟：理智 100 每分钟减 833，合计减 6664"""

        def prepare() -> identity.Identity:
            player = self.world.chara(0, "博士")
            kernel_data.put(player_ability.set, player.cid, visual=True)
            kernel_data.set_needs(player.cid, sanity=num.from_int(100))
            self.behave(0, constant.Behavior.WAIT, 8)
            return player

        self.assert_exact(
            self.by_cuts(
                prepare, lambda c: kernel_data.needs_of(c.cid)["sanity"]
            ),
            num.from_int(100) - 8 * 833,
        )

    def test_drunk(self) -> None:
        """微醺（醉酒值 40）、不饿不饱、醒着等待 8 分钟：醉酒值减 8000"""

        def prepare() -> identity.Identity:
            chara = self.npc(constant.Behavior.WAIT)
            kernel_data.set_needs(chara.cid, drunk=num.from_int(40))
            hunger.set(chara.cid, num.from_int(120))
            return chara

        self.assert_exact(
            self.by_cuts(
                prepare, lambda c: kernel_data.needs_of(c.cid)["drunk"]
            ),
            num.from_int(40) - 8000,
        )

    def settle_beats(self, who: int, cuts: list[int]) -> None:
        """按运行态顺序依次执行 realtime_settle、饥饿增长节拍与精液吸收"""
        start = game_time.now()
        start_min = game_time.minutes(start)
        for since, now in zip(cuts, cuts[1:], strict=False):
            until_dt = start + datetime.timedelta(minutes=now)
            since_dt = start + datetime.timedelta(minutes=since)
            active_min = realtime_settle.get_true_add_time(
                who, until_dt, since_dt
            )
            realtime_settle.character_aotu_change_value(who, until_dt, since_dt)
            beat = clock_beat_registry.CharacterBeat(
                str(who), start_min + since, start_min + now, active_min, False
            )
            view = contract.view(hunger_plugin.PLUGIN.id)
            changes = (
                *hunger_plugin.growth_beat(view, beat),
                *realtime_settle.settle_post_beat(view, beat),
            )
            if changes:
                contract.commit_changes(
                    core.world(), changes, {hunger_plugin.PLUGIN.id: 0}
                )

    def test_absorb_and_hunger_on_grid(self) -> None:
        """体内 250 ml、饥饿 100、体力气力全满，5 分钟：吸收 25000，饥饿加 37500 再减 25000"""
        self.npc(constant.Behavior.WAIT)
        self.enterContext(kernel_data.scratch())
        with dirty.editing(1) as d:
            d.body_semen[8][1] = num.from_int(250)
        hunger.set(1, num.from_int(100))
        with (
            mock.patch("random.randint", return_value=100),
            mock.patch.object(contract.KeyedRng, "randint", return_value=100),
        ):
            self.settle_beats(1, [0, 5])
        self.assertEqual(
            dirty.body_semen_amount(1, 8), num.exact(Fraction(495, 2))
        )
        self.assertEqual(
            dirty.get(1, "absorbed_total_semen"), num.exact(Fraction(5, 2))
        )
        self.assertEqual(hunger.get(1), num.exact(Fraction(405, 4)))

    def test_hunger_rate_on_grid(self) -> None:
        """体力剩一半、气力全满，5 分钟：饥饿加 5 * 3/4 * (2 - 50/100) = 45/8"""
        chara = self.npc(constant.Behavior.WAIT)
        kernel_data.set_needs(chara.cid, hit=num.from_int(50))
        self.enterContext(kernel_data.scratch())
        hunger.set(1, num.Num(0))
        with mock.patch.object(contract.KeyedRng, "randint", return_value=100):
            self.settle_beats(1, [0, 5])
        self.assertEqual(hunger.get(1), num.exact(Fraction(45, 8)))
