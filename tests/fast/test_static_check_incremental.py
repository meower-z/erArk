# -*- coding: UTF-8 -*-
"""
静态检查方向 A 增量评估等价性与 363 人延迟预算测试
覆盖时钟推进、单角色键、离场角色、名册进出、全局模式/设施、索引损坏与重置等状态迁移，
证明增量引擎输出与冷全扫逐条一致，并在 363 人存档规模下满足 <= 50 ms 热回合延迟预算。
"""

from collections.abc import Mapping
from dataclasses import replace
import datetime
import time
from typing import cast

from Script.Design import game_time
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import (
    abilities,
    activity,
    dirty,
    facility,
    flags,
    h_state,
    hypnosis,
    modes,
    needs,
    power,
    roster,
    scene_state,
)
from Script.Modules.gameplay_resolution import working
from plugins.game_state_invariant_check import (
    CheckReport,
    IncrementalContractEngine,
    check_state,
)
from tests.fast.base import FastTestCase
from tests.fast.test_static_check_engine import build_bulk_game, set_char_key


class IncrementalEquivalenceTest(FastTestCase):
    """方向 A 增量评估与冷全扫跨状态迁移等价性测试。"""

    def test_incremental_matches_cold_across_transitions(self) -> None:
        """覆盖时钟、单角色域、离场角色、名册进出、全局域与索引损坏的完整等价性。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        g0 = build_bulk_game(clock, active_count=4, offstage_count=3)
        engine = IncrementalContractEngine()

        def verify(game: core.GameState, label: str) -> CheckReport:
            inc = engine.evaluate(game, include_external_config=False)
            cold = check_state(game, include_external_config=False)
            self.assertEqual(inc.failures, cold.failures, f"{label}: failures")
            self.assertEqual(inc.errors, cold.errors, f"{label}: errors")
            self.assertEqual(inc.warnings, cold.warnings, f"{label}: warnings")
            return inc

        verify(g0, "cold_init")

        rep_same = verify(g0, "identical_snap")
        self.assertTrue(rep_same.incremental)
        self.assertGreater(len(rep_same.skipped_ids), 240)

        g1 = replace(g0, clock=clock + 5)
        rep_tick = verify(g1, "clock_tick")
        self.assertGreater(len(rep_tick.skipped_ids), 200)

        n1 = cast(Mapping[str, core.JSON], g1.characters["1"].data[needs.KEY])
        g2 = set_char_key(
            g1, 1, needs.KEY, kernel_state.map_set(n1, "urine", -3)
        )
        rep_needs = verify(g2, "char_needs_error")
        self.assertGreater(len(rep_needs.skipped_ids), 200)
        self.assertIn("NUM-28", {f.check_id for f in rep_needs.errors})

        g3 = set_char_key(g2, 1, needs.KEY, g1.characters["1"].data[needs.KEY])
        verify(g3, "char_needs_repaired")

        g4 = set_char_key(
            g3,
            2,
            activity.BEHAVIOR,
            {
                "behavior_id": "share_blankly",
                "start_time": clock + 60,
                "duration": 5,
            },
        )
        rep_beh = verify(g4, "char_behavior_future")
        self.assertIn("BEHAV-11", {f.check_id for f in rep_beh.errors})

        g5 = set_char_key(
            g4, 5, dirty.KEY, {"semen_flow": ({"id": 99999, "amount": 5},)}
        )
        verify(g5, "offstage_dirty_mutation")

        off6 = cast(
            Mapping[str, Mapping[str, core.JSON]], g5.data[working.OFFSTAGE]
        )["6"]
        tal6 = cast(Mapping[str, core.JSON], off6[abilities.TALENT])
        g6 = set_char_key(
            g5, 6, abilities.TALENT, kernel_state.map_set(tal6, "1", 99)
        )
        rep_tal = verify(g6, "offstage_talent_error")
        self.assertIn("BODY-31", {f.check_id for f in rep_tal.errors})

        g7 = set_char_key(g6, 2, flags.KEY, {"is_h": True, "unconscious_h": 9})
        g7 = set_char_key(
            g7, 2, hypnosis.KEY, {"blockhead": True, "active_h": True}
        )
        g7 = set_char_key(g7, 2, h_state.KEY, {"vagina_c_flag": True})
        verify(g7, "flags_hypnosis_hstate")

        g8 = core.with_value(g7, None, modes.DEBUG, True)
        verify(g8, "debug_on")
        g9 = core.with_value(g8, None, modes.TIME_STOP, True)
        g9 = core.with_value(g9, None, modes.GROUP_SEX, True)
        verify(g9, "modes_flip")
        g10 = core.with_value(g9, None, modes.DEBUG, False)
        verify(g10, "debug_off")

        g11 = core.with_value(g10, None, facility.LEVEL, {"1": 99})
        g11 = core.with_value(g11, None, power.STORAGE, 999999)
        verify(g11, "global_facility_power")

        off5 = cast(Mapping[str, core.StateData], g11.data[working.OFFSTAGE])[
            "5"
        ]
        new_chars = g11.characters.set(
            "5",
            core.Character(
                action=core.Action(
                    who="5",
                    action_id="",
                    action_data=None,
                    start=g11.clock,
                    duration=0,
                ),
                data=off5,
            ),
        )
        g12 = roster.rebuild_state(
            scene_state.rebuild_state(replace(g11, characters=new_chars))
        )
        verify(g12, "roster_add_5")

        g13 = roster.rebuild_state(
            scene_state.rebuild_state(
                replace(g12, characters=g12.characters.delete("5"))
            )
        )
        verify(g13, "roster_remove_5")

        bad_idx = kernel_state.map_set(
            g13.index,
            scene_state.BY_ROOM,
            {"ghost_room": {"99": 99}},
        )
        g14 = replace(g13, index=bad_idx)
        verify(g14, "corrupted_scene_index")

        g15 = set_char_key(g13, 1, flags.KEY, {"is_h": True})
        g15 = set_char_key(g15, 1, activity.TARGET, 6)
        verify(g15, "h_target_offstage_same_pos")

        off_map = cast(Mapping[str, core.JSON], g15.data[working.OFFSTAGE])
        off6 = cast(Mapping[str, core.JSON], off_map["6"])
        off_moved = kernel_state.map_set(
            off_map,
            "6",
            kernel_state.map_set(off6, activity.POSITION, ("中枢", "控制中枢")),
        )
        g16 = core.with_value(g15, None, working.OFFSTAGE, off_moved)
        verify(g16, "h_target_offstage_moved_pos")

        engine.reset()
        rep_reset = verify(g16, "after_reset")
        self.assertFalse(rep_reset.incremental)


class IncrementalLatencyBudgetTest(FastTestCase):
    """363 人规模存档冷全扫与热回合增量评估延迟预算验证（<= 50 ms）。"""

    def test_363_char_cold_and_hot_incremental_latency(self) -> None:
        """60 在编 + 302 离场 + 玩家（363 人）下增量与冷扫等价且热回合远低于 50 ms。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        snap0 = build_bulk_game(clock, active_count=60, offstage_count=302)
        engine = IncrementalContractEngine()
        cold_report = engine.evaluate(snap0, include_external_config=False)
        self.assertFalse(cold_report.incremental)

        snap1 = replace(snap0, clock=clock + 5)
        for cid in range(1, 6):
            ch_needs = cast(
                Mapping[str, core.JSON],
                snap1.characters[str(cid)].data[needs.KEY],
            )
            snap1 = set_char_key(
                snap1,
                cid,
                needs.KEY,
                kernel_state.map_set(ch_needs, "tired", 20 + cid),
            )
            snap1 = set_char_key(
                snap1,
                cid,
                activity.BEHAVIOR,
                {
                    "behavior_id": "share_blankly",
                    "start_time": clock + 5,
                    "duration": 5,
                },
            )

        t0 = time.perf_counter()
        hot_report = engine.evaluate(snap1, include_external_config=False)
        hot_ms = (time.perf_counter() - t0) * 1000.0

        ref_report = check_state(snap1, include_external_config=False)
        self.assertTrue(hot_report.incremental)
        self.assertEqual(hot_report.failures, ref_report.failures)
        self.assertGreater(len(hot_report.skipped_ids), 170)
        self.assertLess(
            hot_ms,
            50.0,
            f"363人热回合增量耗时 {hot_ms:.2f} ms 超过 50 ms 预算",
        )
