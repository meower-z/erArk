# -*- coding: UTF-8 -*-
"""
安静时段每 5 分钟固定止钟与中途提前结束检查测试
==============================================
验证场上无人结束行动的安静长时段里，clamp_time_elapse 仍无条件将单步时间推进夹紧在
至多 5 分钟，确保休息满血满气、白天睡眠自然醒、工作/娱乐淋浴时间以及动态中途条件都能
在最多 5 分钟内触发 Interrupt，同时保留更早的行动结束、0 点、委托到期与已知预约时刻。
"""

import datetime
from unittest import mock

from immutables import Map

from Script.Config import game_config
from Script.Core import constant, num
from Script.Design import game_time, handle_npc_ai, handle_premise
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    activity,
    chara_life,
    commission,
    flags,
    identity,
)
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import time_hooks
from Script.Settle import realtime_settle
from Script.System.Education_System import class_ai
from tests import chara_abilities as ca, chara_data, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase
from tests.world import STANDARD_OUTFIT


def _first_work_behavior_id() -> str:
    """从配置表取第一个带工作标签的行为标识"""
    for bid, data in game_config.config_behavior.items():
        if isinstance(bid, str) and "工作" in data.tag:
            return bid
    raise AssertionError("missing work behavior in game_config.config_behavior")


class PeriodicClockStopTest(FastTestCase):
    """验证安静时段无条件 5 分钟止钟与三类内置/动态 early_end 中途检查"""

    def setUp(self) -> None:
        """搭建玩家 0 与干员 1 的最小后端世界，并屏蔽无关全局事件"""
        super().setUp()
        self.world.chara(0, "博士")
        self.npc = self.world.chara(1, "干员").cid
        self.enterContext(
            mock.patch.object(
                core, "_events", ["gameplay_resolution.time_hooks.NewDay"]
            )
        )

    def _setup_quiet_stretch(
        self,
        start_dt: datetime.datetime,
        duration: int,
        npc_behavior: str,
        *,
        player_duration: int | None = None,
    ) -> int:
        """建立玩家与干员均持续长行动的安静起始状态，返回起始时钟分钟数"""
        base = game_time.minutes(start_dt)
        p_dur = duration if player_duration is None else player_duration
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        state = core.world().snapshot_with_index()
        characters = Map(
            {
                "0": core.Character(
                    core.Action("0", core.idle.name, None, base, p_dur),
                    (
                        state.characters["0"].data
                        if "0" in state.characters
                        else core.EMPTY_DATA
                    ),
                ),
                str(self.npc): core.Character(
                    core.Action(
                        str(self.npc), core.idle.name, None, base, duration
                    ),
                    (
                        state.characters[str(self.npc)].data
                        if str(self.npc) in state.characters
                        else core.EMPTY_DATA
                    ),
                ),
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                },
            )
        )
        for cid in (0, self.npc):
            ca.zero_tables(cid)
            chara_data.seed(cid, STANDARD_OUTFIT)
        behave(0, constant.Behavior.WAIT, start_time=start_dt, duration=p_dur)
        behave(self.npc, npc_behavior, start_time=start_dt, duration=duration)
        kernel_data.set_needs(
            0,
            hit=num.from_int(1000),
            hit_max=1000,
            mana=num.from_int(1000),
            mana_max=1000,
            sanity=num.from_int(100),
            sanity_max=100,
            tired=num.Num(0),
            urine=num.Num(0),
            drunk=num.Num(0),
        )
        kernel_data.put(hunger.set, 0, num.Num(0))
        return base

    def test_quiet_stretch_resting_full_recovery_triggers_early_end(
        self,
    ) -> None:
        """60 分钟安静休息中体力与气力回满且疲劳归零时，在第 5 分钟立刻提前结束休息"""
        start_dt = datetime.datetime(2019, 3, 1, 10, 0)
        base = self._setup_quiet_stretch(start_dt, 60, constant.Behavior.REST)
        kernel_data.set_needs(
            self.npc,
            hit=num.from_int(990),
            hit_max=1000,
            mana=num.from_int(990),
            mana_max=1000,
            tired=num.Num(0),
            drunk=num.Num(0),
        )
        with (
            mock.patch("random.randint", return_value=100),
            mock.patch.object(realtime_settle, "settle_tired"),
            mock.patch.object(
                class_ai, "get_student_leave_time", return_value=None
            ),
        ):
            core.step()
        self.assertEqual(core.world().clock, base + 5)
        self.assertIs(
            core.world().action(str(self.npc)).status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_quiet_stretch_sleeping_natural_wake_up_triggers_early_end(
        self,
    ) -> None:
        """60 分钟安静白天睡眠中疲劳归零且体力气力回满时，在恢复后 5 分钟内自然醒来"""
        start_dt = datetime.datetime(2019, 3, 1, 10, 0)
        base = self._setup_quiet_stretch(start_dt, 60, constant.Behavior.SLEEP)
        kernel_data.set_needs(
            self.npc,
            hit=num.from_int(990),
            hit_max=1000,
            mana=num.from_int(990),
            mana_max=1000,
            tired=num.from_int(2),
            sleep=num.Num(0),
            drunk=num.Num(0),
        )
        kernel_data.put(flags.set, self.npc, sleep=True)
        with (
            mock.patch("random.randint", return_value=0),
            mock.patch.object(
                class_ai, "get_student_leave_time", return_value=None
            ),
        ):
            core.step()
            self.assertEqual(core.world().clock, base + 5)
            self.assertIs(
                core.world().action(str(self.npc)).status,
                core.ActionStatus.IN_PROGRESS,
            )
            core.step()
        self.assertEqual(core.world().clock, base + 10)
        self.assertIs(
            core.world().action(str(self.npc)).status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_quiet_stretch_work_shower_time_triggers_early_end(self) -> None:
        """60 分钟安静工作处于淋浴时段且未洗澡时，在第 5 分钟立刻提前结束工作"""
        start_dt = datetime.datetime(2019, 3, 1, 20, 0)
        work_bid = _first_work_behavior_id()
        base = self._setup_quiet_stretch(start_dt, 60, work_bid)
        kernel_data.set_needs(
            self.npc,
            hit=num.from_int(1000),
            hit_max=1000,
            mana=num.from_int(1000),
            mana_max=1000,
            tired=num.Num(0),
            urine=num.Num(0),
            drunk=num.Num(0),
        )
        kernel_data.put(hunger.set, self.npc, num.Num(0))

        def remaining_at_least_30(cid: int) -> int:
            beh = activity.behavior(cid)
            end_dt = game_time.get_sub_date(
                minute=beh.duration, old_date=beh.start_time
            )
            rem = int((end_dt - game_time.now()).total_seconds() / 60)
            return 1 if rem >= 30 else 0

        with (
            mock.patch.object(realtime_settle, "character_aotu_change_value"),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(
                handle_premise,
                "handle_still_30_minutes_before_end",
                side_effect=remaining_at_least_30,
            ),
            mock.patch.object(
                class_ai, "get_student_leave_time", return_value=None
            ),
        ):
            core.step()
        self.assertEqual(core.world().clock, base + 5)
        self.assertIs(
            core.world().action(str(self.npc)).status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_quiet_stretch_catches_dynamic_early_end_within_five_minutes(
        self,
    ) -> None:
        """60 分钟安静时段中动态条件在第 12 分钟成立时，单步不超 5 分钟并在第 15 分钟打断"""
        start_dt = datetime.datetime(2019, 3, 1, 10, 0)
        base = self._setup_quiet_stretch(start_dt, 60, constant.Behavior.WAIT)
        visited: list[int] = []

        def dynamic_early_end(cid: int) -> bool:
            return cid == self.npc and core.world().clock >= base + 12

        with (
            mock.patch.object(realtime_settle, "character_aotu_change_value"),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(
                handle_npc_ai, "early_end", side_effect=dynamic_early_end
            ),
        ):
            for _ in range(3):
                core.step()
                visited.append(core.world().clock)
        self.assertEqual(visited, [base + 5, base + 10, base + 15])
        self.assertIs(
            core.world().action(str(self.npc)).status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_periodic_stop_preserves_exact_shorter_boundaries(self) -> None:
        """5 分钟止钟不覆盖更早的行动结束、0 点、委托到期与学生上课预约时刻"""
        start_dt = datetime.datetime(2019, 3, 1, 10, 0)
        base = self._setup_quiet_stretch(
            start_dt, 60, constant.Behavior.WAIT, player_duration=3
        )
        with (
            mock.patch.object(realtime_settle, "character_aotu_change_value"),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()
        self.assertEqual(core.world().clock, base + 3)

        base = self._setup_quiet_stretch(start_dt, 60, constant.Behavior.WAIT)
        due_dt = start_dt + datetime.timedelta(minutes=8)
        kernel_data.written(commission.start, 2, [], due_dt, [])
        kernel_data.put(
            chara_life.work_type.set, self.npc, class_ai.STUDENT_WORK_TYPE
        )
        leave_dt = start_dt + datetime.timedelta(minutes=7)
        with (
            mock.patch.object(realtime_settle, "character_aotu_change_value"),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch.object(
                class_ai, "get_student_leave_time", return_value=leave_dt
            ),
        ):
            core.step()
            self.assertEqual(core.world().clock, base + 5)
            core.step()
            self.assertEqual(core.world().clock, base + 7)
            core.step()
            self.assertEqual(core.world().clock, base + 8)
            self.assertIn(2, commission.finished())
            self.assertIn(identity.KEY, core.world().global_data())

        midnight_start = datetime.datetime(2019, 3, 1, 23, 57)
        base = self._setup_quiet_stretch(
            midnight_start, 60, constant.Behavior.WAIT
        )
        with (
            mock.patch.object(realtime_settle, "character_aotu_change_value"),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()
        self.assertEqual(core.world().clock, base + 3)
