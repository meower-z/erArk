"""
time_hooks.evolve_time 生理需求演化与 realtime_settle.py 等价测试
==================================================================
验证 Script/Modules/gameplay_resolution/time_hooks.py 在移除 plugins.expr
编译快路径后，直接经由单一真源 realtime_settle.character_aotu_change_value
结算清醒干员、香薰疲劳减缓、泌乳上限夹紧、时停、死亡、0 时长重叠、缺失身份表、
各需求上限封顶、休息/醉酒/体内精液与跨角色写入场景。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import datetime
from fractions import Fraction
from typing import Any
from unittest import mock

from immutables import Map

from plugins import clock_beat_registry, hunger as hunger_plugin
from Script.Core import constant, num
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    activity,
    dirty,
    flags,
    hunger,
    identity,
    modes,
    needs,
    playthrough,
    pregnancy,
)
from Script.Modules.gameplay_resolution import time_hooks
from Script.Settle import realtime_settle
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class CompiledTimeElapseNeedsParityTest(FastTestCase):
    """验证 evolve_time 单一真源结算与 realtime_settle 的行为等价与边界处理。"""

    def _setup_world_state(
        self,
        clock: int,
        *,
        npc_ids: tuple[int, ...] = (1,),
        duration: int = 30,
        urine_diff: int = 2,
    ) -> None:
        self.world.chara(0, "博士")
        for cid in npc_ids:
            self.world.chara(cid, f"干员{cid}")
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, clock, duration),
                    (
                        core.world().character_data(who)
                        if core.world().has_character(who)
                        else core.EMPTY_DATA
                    ),
                )
                for who in ("0", *(str(cid) for cid in npc_ids))
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(clock, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: clock,
                    time_hooks.SETTLED_DAY: game_time.day(clock),
                },
            )
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 11, urine_diff
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 12, 1
        )
        start_dt = game_time.at(clock)
        for cid in (0, *npc_ids):
            ca.zero_tables(cid)
            behave(
                cid,
                constant.Behavior.WAIT,
                start_time=start_dt,
                duration=duration,
            )
            kernel_data.set_needs(
                cid,
                hit=num.from_int(800),
                hit_max=1000,
                mana=num.from_int(600),
                mana_max=1000,
                sanity=num.from_int(100),
                sanity_max=100,
                tired=num.from_int(10),
                urine=num.from_int(5),
                milk=num.Num(0),
                drunk=num.Num(0),
            )
            kernel_data.put(hunger.set, cid, num.from_int(20))

    def _run_py_reference(
        self,
        base_state: core.GameState,
        cid: int,
        start: int,
        end: int,
        *,
        jitter_factor: int = 100,
    ) -> dict[str, Any]:
        """在指定基准状态上用固定抖动因子运行 realtime_settle 参照实现。"""
        st_at_end = replace(base_state, clock=end)
        with (
            kernel_data.scratch(st_at_end),
            mock.patch("random.randint", return_value=jitter_factor),
        ):
            realtime_settle.character_aotu_change_value(
                cid, game_time.at(end), game_time.at(start)
            )
            active_min = realtime_settle.get_true_add_time(
                cid, game_time.at(end), game_time.at(start)
            )
            beat = clock_beat_registry.CharacterBeat(
                str(cid), start, end, active_min, False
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
            return {**needs.of(cid), "hunger": hunger.get(cid)}

    def test_evolve_time_matches_realtime_settle_across_scenarios(
        self,
    ) -> None:
        """覆盖清醒、香薰 8、泌乳自定义上限、死亡、0 时长、封顶、休息、醉酒与体内精液。"""
        self.assertFalse(hasattr(time_hooks, "_FAST_NEEDS_HOOK"))
        self.assertFalse(hasattr(needs, "_MAP_RULE"))
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self._setup_world_state(
            base, npc_ids=(1, 2, 3, 4, 5, 6, 7, 8, 9), duration=20
        )
        kernel_data.put(flags.set, 2, aromatherapy=8)
        ca.talent(2)[27] = 1
        kernel_data.put(pregnancy.set_milk_max, 2, 150)
        kernel_data.set_needs(
            2,
            hit=num.exact(Fraction(1501, 2)),
            mana=num.exact(Fraction(1199, 2)),
            milk=num.from_int(149),
        )
        ca.talent(3)[27] = 1
        kernel_data.set_needs(
            3,
            tired=num.from_int(160),
            urine=num.from_int(300),
            milk=num.from_int(200),
        )
        kernel_data.put(hunger.set, 3, num.from_int(240))
        kernel_data.put(activity.set_dead, 4, True)
        behave(5, constant.Behavior.WAIT, start_time=start_dt, duration=0)
        behave(6, constant.Behavior.REST, start_time=start_dt, duration=20)
        kernel_data.set_needs(7, drunk=num.from_int(10))
        with kernel_data.writing():
            with dirty.editing(8) as d:
                d.body_semen[8] = ["腹", num.from_int(20), 1, 20]
        raw_id_tbl = core.world().global_data().get(identity.KEY)
        assert isinstance(raw_id_tbl, Mapping)
        id_tbl = dict(raw_id_tbl)
        id_tbl.pop("9", None)
        core.reset_state(
            core.with_value(
                core.world().snapshot_with_index(), None, identity.KEY, id_tbl
            )
        )

        snapshot = core.world().snapshot_with_index()
        end = base + 5

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch("random.randint", return_value=100),
        ):
            core.step()
            after = core.world().snapshot_with_index()

        self.assertEqual(after.clock, end)
        self.assertEqual(after.data[time_hooks.TICKED], end)

        for cid in (1, 2, 3):
            expected = self._run_py_reference(snapshot, cid, base, end)
            actual = {**needs.of(cid, after), "hunger": hunger.get(cid, after)}
            self.assertEqual(actual, expected, f"mismatch for npc {cid}")

        for cid in (4, 5, 9):
            self.assertEqual(
                needs.of(cid, after),
                needs.of(cid, snapshot),
                f"expected untouched needs for npc {cid}",
            )
            self.assertEqual(
                hunger.get(cid, after),
                hunger.get(cid, snapshot),
                f"expected untouched hunger for npc {cid}",
            )

        self.assertGreater(needs.of(6, after)["hit"], num.from_int(800))
        self.assertLess(needs.of(7, after)["drunk"], num.from_int(10))
        self.assertLess(dirty.body_semen_amount(8, 8, after), num.from_int(20))

    def test_time_stop_skips_tired_but_updates_urine_hunger_milk(self) -> None:
        """时停开启时：疲劳不增加，尿意/饥饿/乳汁仍按精确公式演化。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1,), duration=20)
        ca.talent(1)[27] = 1
        kernel_data.set_world(modes.set_time_stop, True)
        snapshot = core.world().snapshot_with_index()
        end = base + 5

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch("random.randint", return_value=100),
        ):
            core.step()
        after = core.world().snapshot_with_index()
        expected = self._run_py_reference(snapshot, 1, base, end)
        self.assertEqual(
            {**needs.of(1, after), "hunger": hunger.get(1, after)}, expected
        )
        self.assertGreater(hunger.get(1, after), hunger.get(1, snapshot))
        self.assertEqual(
            needs.of(1, after)["tired"], needs.of(1, snapshot)["tired"]
        )
        self.assertGreater(
            needs.of(1, after)["urine"], needs.of(1, snapshot)["urine"]
        )
        self.assertGreater(
            needs.of(1, after)["milk"], needs.of(1, snapshot)["milk"]
        )

    def test_cross_character_needs_write_in_evolve_time_does_not_conflict(
        self,
    ) -> None:
        """evolve_time 内跨角色直接修改清醒干员 body.needs 时不触发冲突。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1, 2), duration=20)

        def mutate_npc_two_on_wake() -> None:
            needs.add(2, "hit", num.from_int(-50))

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch.object(
                time_hooks,
                "_wake_the_woken",
                side_effect=mutate_npc_two_on_wake,
            ),
        ):
            core.step()
        after = core.world().snapshot_with_index()
        self.assertEqual(needs.of(2, after)["hit"], num.from_int(750))
        self.assertGreater(needs.of(1, after)["tired"], num.from_int(10))
        self.assertGreater(needs.of(2, after)["tired"], num.from_int(10))
