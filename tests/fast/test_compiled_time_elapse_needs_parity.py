"""
编译原生 time_elapse 生理需求演化与 realtime_settle.py 差分等价测试（#1484）
==========================================================================
验证 Script/Modules/gameplay_resolution/time_hooks.py 编译快路径在 Rust 原生
与纯 Python 回退双后端下与 realtime_settle.character_aotu_change_value 精确等价，
覆盖清醒干员、香薰疲劳减缓、泌乳上限夹紧、时停、死亡、0 时长重叠、缺失身份表、
各需求上限封顶、慢路径豁免（玩家 0 / 休息 / 睡觉 / 醉酒 / 体内精液 / 精液流动 /
ticked != start）、5 分钟周期止钟与 native_output_hits > 0。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import datetime
from fractions import Fraction
from typing import Any
from unittest import mock

from immutables import Map

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import _native, core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    activity,
    dirty,
    first_record,
    flags,
    identity,
    modes,
    needs,
    playthrough,
    pregnancy,
)
from Script.Modules.gameplay_resolution import time_hooks
from Script.Settle import realtime_settle
from plugins import working_buffer as working
from plugins.expr import _expr, _native_callbacks
from plugins.expr._fallback import deterministic_jitter_factor_py
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class CompiledTimeElapseNeedsParityTest(FastTestCase):
    """验证编译原生 time_elapse 规则与 realtime_settle 的行为等价与互斥分区。"""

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
                        core.state().characters[who].data
                        if who in core.state().characters
                        else core.EMPTY_DATA
                    ),
                )
                for who in ("0", *(str(cid) for cid in npc_ids))
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(clock, characters, core.state().data),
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
                hit=800,
                hit_max=1000,
                mana=600,
                mana_max=1000,
                sanity=100,
                sanity_max=100,
                tired=10,
                hunger=20,
                urine=5,
                milk=0,
                drunk=0,
            )

    def _run_py_reference(
        self,
        base_state: core.GameState,
        cid: int,
        start: int,
        end: int,
    ) -> dict[str, Any]:
        """在指定基准状态上用与编译规则相同的确定性抖动因子运行 realtime_settle 参照实现。"""
        factors = [
            deterministic_jitter_factor_py(
                end, start, end, str(cid), "urine", 80, 120
            ),
            deterministic_jitter_factor_py(
                end, start, end, str(cid), "hunger", 80, 120
            ),
            deterministic_jitter_factor_py(
                end, start, end, str(cid), "milk", 80, 120
            ),
        ]
        idx = 0

        def det_randint(_lo: int, _hi: int) -> int:
            nonlocal idx
            val = factors[idx]
            idx += 1
            return val

        st_at_end = replace(base_state, clock=end)
        with (
            working.based_on(st_at_end),
            mock.patch("random.randint", side_effect=det_randint),
        ):
            realtime_settle.character_aotu_change_value(
                cid, game_time.at(end), game_time.at(start)
            )
            return dict(needs.of(cid))

    def test_compiled_fast_needs_matches_realtime_settle_across_scenarios(
        self,
    ) -> None:
        """覆盖清醒、香薰 8、泌乳自定义上限、时停、死亡、0 时长、封顶与慢路径豁免。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self._setup_world_state(
            base, npc_ids=(1, 2, 3, 4, 5, 6, 7, 8, 9), duration=20
        )
        kernel_data.put(flags.set, 2, aromatherapy=8)
        ca.talent(2)[27] = 1
        kernel_data.put(pregnancy.set_milk_max, 2, 150)
        kernel_data.set_needs(
            2, hit=Fraction(1501, 2), mana=Fraction(1199, 2), milk=149
        )
        ca.talent(3)[27] = 1
        kernel_data.set_needs(3, tired=160, urine=300, hunger=240, milk=200)
        kernel_data.put(activity.set_dead, 4, True)
        behave(5, constant.Behavior.WAIT, start_time=start_dt, duration=0)
        behave(6, constant.Behavior.REST, start_time=start_dt, duration=20)
        kernel_data.set_needs(7, drunk=10)
        with working.based_on(core.state()) as buf:
            with dirty.editing(8) as d:
                d.body_semen[8] = ["腹", 0, 0, 20]
            core.reset_state(core.preview(core.state(), buf.effects()))
        raw_id_tbl = core.value(core.state(), None, identity.KEY)
        assert isinstance(raw_id_tbl, Mapping)
        id_tbl = dict(raw_id_tbl)
        id_tbl.pop("9", None)
        core.reset_state(
            core.with_value(core.state(), None, identity.KEY, id_tbl)
        )

        snapshot = core.state()
        end = base + 5

        from Script.Design import handle_npc_ai

        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            mod = _native.load_native()
            if mod is not None and core._engine is not None:
                core._engine.reset_stats()
            core.step()
            rust_state = core.state()
            rust_stats = (
                dict(core._engine.stats())
                if (mod is not None and core._engine is not None)
                else {}
            )

        self.assertEqual(rust_state.clock, end)
        self.assertEqual(rust_state.data[time_hooks.TICKED], end)
        if mod is not None and core._engine is not None:
            self.assertGreater(rust_stats.get("native_output_hits", 0), 0)

        for cid in (1, 2, 3, 8):
            expected = self._run_py_reference(snapshot, cid, base, end)
            actual = dict(needs.of(cid, rust_state))
            self.assertEqual(
                actual, expected, f"mismatch for fast-path npc {cid}"
            )

        for cid in (4, 5, 9):
            self.assertEqual(
                needs.of(cid, rust_state),
                needs.of(cid, snapshot),
                f"expected untouched needs for npc {cid}",
            )

        self.assertGreater(needs.of(6, rust_state)["hit"], 800)
        self.assertLess(needs.of(7, rust_state)["drunk"], 10)
        self.assertEqual(dirty.body_semen_amount(8, 8, rust_state), 0)

        core.reset_state(snapshot)
        with (
            mock.patch.object(core, "_engine", None),
            mock.patch.object(_native_callbacks, "_rust", None),
            mock.patch.object(_expr, "_rust", None),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            py_effects = time_hooks._FAST_NEEDS_HOOK.evaluate(
                replace(snapshot, clock=end), base, end
            )
            py_after = core.preview(replace(snapshot, clock=end), py_effects)
        for cid in (1, 2, 3, 4, 5, 8, 9):
            self.assertEqual(
                needs.of(cid, py_after),
                needs.of(cid, rust_state),
                f"Rust vs Python fallback mismatch for npc {cid}",
            )
        patched_whos = {e.who for e in py_effects if isinstance(e, core.Change)}
        self.assertTrue(patched_whos.issubset({"1", "2", "8"}))
        self.assertNotIn("0", patched_whos)
        self.assertNotIn("6", patched_whos)
        self.assertNotIn("7", patched_whos)
        self.assertNotIn("9", patched_whos)

    def test_time_stop_skips_tired_but_updates_urine_hunger_milk(self) -> None:
        """时停开启时：疲劳不增加，尿意/饥饿/乳汁仍按精确公式演化。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1,), duration=20)
        ca.talent(1)[27] = 1
        kernel_data.set_world(modes.set_time_stop, True)
        snapshot = core.state()
        end = base + 5

        from Script.Design import handle_npc_ai

        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            core.step()
        after = core.state()
        expected = self._run_py_reference(snapshot, 1, base, end)
        self.assertEqual(dict(needs.of(1, after)), expected)
        self.assertEqual(
            needs.of(1, after)["tired"], needs.of(1, snapshot)["tired"]
        )
        self.assertGreater(
            needs.of(1, after)["urine"], needs.of(1, snapshot)["urine"]
        )
        self.assertGreater(
            needs.of(1, after)["milk"], needs.of(1, snapshot)["milk"]
        )

    def test_may_need_conscious_continuous_cross_midnight_24h_window(
        self,
    ) -> None:
        """跨午夜但未满 24 小时的破处记录必须命中 may_need_conscious_continuous。"""
        first_time = game_time.minutes(datetime.datetime(2019, 3, 1, 23, 0))
        next_day_within_24h = game_time.minutes(
            datetime.datetime(2019, 3, 2, 1, 0)
        )
        next_day_after_24h = first_time + 1440
        ch_data = {
            first_record.KEY: {
                "first_part_sex_dict": {"6": {"time": first_time}}
            },
            activity.POSITION: ("0", "0"),
        }
        self.assertTrue(
            realtime_settle.may_need_conscious_continuous(
                ch_data, None, None, None, next_day_within_24h, {}
            )
        )
        self.assertFalse(
            realtime_settle.may_need_conscious_continuous(
                ch_data, None, None, None, next_day_after_24h, {}
            )
        )

    def test_cross_character_needs_write_in_evolve_time_does_not_conflict(
        self,
    ) -> None:
        """evolve_time 内跨角色通过 working_buffer 修改清醒干员 body.needs 时不触发 patch/commit 冲突。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1, 2), duration=20)

        def mutate_npc_two_on_wake() -> None:
            needs.add(2, "hit", -50)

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
        after = core.state()
        self.assertEqual(needs.of(2, after)["hit"], 750)
        self.assertGreater(needs.of(1, after)["tired"], 10)
        self.assertGreater(needs.of(2, after)["tired"], 10)

    def test_active_semen_absorb_indexed_and_falls_back_cleanly(self) -> None:
        """部位 8 存在大于 0 精液量时命中 active_semen 桶并完整执行吸收与饥饿抵扣。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1, 2), duration=20)
        with working.based_on(core.state()) as buf:
            with dirty.editing(2) as d:
                d.body_semen[8] = ["腹", 20, 1, 20]
            core.reset_state(core.preview(core.state(), buf.effects()))

        from plugins import character_predicate_index as cpi

        self.assertEqual(
            cpi.members(core.state(), time_hooks.PRED_ACTIVE_SEMEN), ("2",)
        )
        from Script.Design import handle_npc_ai

        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            core.step()
        after = core.state()
        self.assertLess(dirty.body_semen_amount(2, 8, after), 20)
        self.assertGreater(needs.of(1, after)["tired"], 10)
        self.assertGreater(needs.of(2, after)["tired"], 10)

    def test_semen_flow_into_part_15_triggers_same_tick_absorb_parity(
        self,
    ) -> None:
        """精液从部位 2 流入空部位 15 时命中 active_semen，同拍执行流动与吸收并与基准一致。"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self._setup_world_state(base, npc_ids=(1, 2), duration=20)
        kernel_data.set_needs(2, hunger=100)
        with working.based_on(core.state()) as buf:
            with dirty.editing(2) as d:
                d.body_semen[2] = ["口", 10, 1, 10]
                d.semen_flow = [
                    {
                        "source": {"id": 2, "type": 0},
                        "targets": [
                            {"id": 15, "type": 0, "remaining_volume": 10}
                        ],
                    }
                ]
            core.reset_state(core.preview(core.state(), buf.effects()))

        snapshot = core.state()
        end = base + 5
        from plugins import character_predicate_index as cpi

        self.assertEqual(
            cpi.members(snapshot, time_hooks.PRED_ACTIVE_SEMEN), ("2",)
        )
        with (
            working.based_on(replace(snapshot, clock=end)),
            mock.patch("random.randint", return_value=100),
        ):
            realtime_settle.character_aotu_change_value(
                2, game_time.at(end), game_time.at(base)
            )
            expected_npc2 = dict(needs.of(2))
            expected_absorbed = dirty.view(2).absorbed_total_semen
            expected_part15 = dirty.body_semen_amount(2, 15)

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch("random.randint", return_value=100),
        ):
            core.step()
        after = core.state()
        self.assertEqual(dict(needs.of(2, after)), expected_npc2)
        self.assertEqual(
            dirty.view(2, after).absorbed_total_semen, expected_absorbed
        )
        self.assertEqual(dirty.body_semen_amount(2, 15, after), expected_part15)
        self.assertGreater(dirty.view(2, after).absorbed_total_semen, 0)
        self.assertLess(dirty.body_semen_amount(2, 15, after), 10)

    def test_may_need_early_end_cross_midnight_shower_window(self) -> None:
        """20:00~23:59 开始的工作/娱乐行为跨过午夜后，may_need_early_end 与静态索引仍返回 True。"""
        from Script.Design import handle_npc_ai

        beh_start = game_time.minutes(datetime.datetime(2019, 3, 1, 23, 30))
        after_midnight = game_time.minutes(datetime.datetime(2019, 3, 2, 0, 10))
        work_beh = next(iter(handle_npc_ai._get_work_or_ent_behaviors()))
        ch_data = {
            activity.BEHAVIOR: {
                "behavior_id": work_beh,
                "start_time": beh_start,
                "duration": 60,
            }
        }
        self.assertTrue(
            handle_npc_ai.may_need_early_end(
                ch_data, work_beh, beh_start, None, after_midnight
            )
        )
        ch_obj = core.Character(
            core.Action("1", core.idle.name, None, beh_start, 60),
            core.frozen_data(ch_data),
        )
        self.assertTrue(time_hooks._pred_early_end("1", ch_obj, core.state()))
