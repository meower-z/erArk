# -*- coding: UTF-8 -*-
"""
常规 NPC 原生步行迁移（walking_movement + character_location）集成与边界测试
==========================================================================
验证多跳步行原生快路径、途中虚拟投影、房间占人与边界回退、TargetLeft 及存读档兼容。
"""

from __future__ import annotations

from collections.abc import Mapping
import datetime
import os
import types
from unittest import mock

from Script.Config import game_config, map_config
from Script.Core import constant
from Script.Design import (
    character_move,
    game_time,
    map_handle,
)
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    activity,
    flags,
    needs,
    playthrough,
    scene_state,
    wardrobe,
)
from Script.Modules.gameplay_resolution import (
    actions,
    intent,
    starts,
    time_hooks,
)
from Script.Modules.npc_action_choice import choose, walking_bridge
from Script.Modules.save_load import kernel_state
from Script.Settle import realtime_settle
from plugins import (
    character_location,
    walking_movement,
    working_buffer as working,
)
from plugins.expr import _native_callbacks_py
from plugins.game_state_invariant_check.context import CheckContext
from tests import kernel_data, world
from tests.fast.base import FastTestCase

START_DT = datetime.datetime(2026, 5, 4, 10, 0)

ROOM_A = ["中枢", "会议室"]
ROOM_B = ["中枢", "走廊"]
ROOM_C = ["中枢", "指挥室"]
ROOM_D = ["中枢", "茶水间"]
ROOM_P = ["中枢", "博士办公室"]
PATH_A = os.sep.join(ROOM_A)
PATH_B = os.sep.join(ROOM_B)
PATH_C = os.sep.join(ROOM_C)
PATH_D = os.sep.join(ROOM_D)
PATH_P = os.sep.join(ROOM_P)


def _linear_graph() -> dict[str, dict[str, int]]:
    return {
        PATH_A: {PATH_B: 2},
        PATH_B: {PATH_A: 2, PATH_C: 3},
        PATH_C: {PATH_B: 3, PATH_D: 2},
        PATH_D: {PATH_C: 2},
        PATH_P: {PATH_B: 2},
    }


class NativeNpcWalkingTest(FastTestCase):
    """覆盖原生 NPC 步行路径、虚拟投影、边界回退与存读档兼容的综合测试。"""

    def setUp(self) -> None:
        super().setUp()
        world.set_clock(START_DT)
        for room in (ROOM_A, ROOM_B, ROOM_C, ROOM_D, ROOM_P):
            self.world.scene(room)
        self.player = self.world.chara(0, "博士", position=ROOM_P)
        self.npc = self.world.chara(1, "干员甲", position=ROOM_A)
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        projected = kernel_data.reprojected(core.state())
        batch = core.StateBatch(projected)
        batch.set_value("0", character_location.LOCATION_KEY, PATH_P)
        batch.set_value("1", character_location.LOCATION_KEY, PATH_A)
        core.reset_state(batch.finish())

        self._prev_table = walking_movement.get_routing_table()
        walking_movement.set_map_graph(_linear_graph())
        self.addCleanup(self._restore_map_graph)

    def _restore_map_graph(self) -> None:
        if self._prev_table is not None:
            map_config._register_walking_map_graph()
        else:
            walking_movement.clear_map_graph()

    def _set_player_long_wait(self, minutes: int = 60) -> None:
        st = core.state()
        act0 = core.Action("0", core.idle.name, None, st.clock, minutes)
        chars = st.characters.set(
            "0", core.Character(act0, st.characters["0"].data)
        )
        core.reset_state(core.GameState(st.clock, chars, st.data, st.index))

    def _start_hop1_and_reach_b(self) -> None:
        """让干员 1 通过 legacy starts.behave 完成第 1 跳（A -> B，最终目标 D）。"""
        self._set_player_long_wait(60)
        hop1_act = intent.behavior_action(
            1,
            {
                "behavior_id": constant.Behavior.MOVE,
                "minutes": 2,
                "target": 1,
                "state": constant.CharacterStatus.STATUS_MOVE,
                "move": {"to": list(ROOM_D), "show": False},
            },
        )

        def fake_route_step(src: str, dst: str) -> tuple[list[str], int] | None:
            tbl = walking_movement.get_routing_table()
            assert tbl is not None
            nxt = tbl.next_hop(src, dst)
            if nxt is None:
                return None
            return nxt.split(os.sep), tbl.hop_duration(src, nxt)

        with mock.patch.object(
            map_handle, "route_step", side_effect=fake_route_step
        ):
            st = core.state()
            done1 = core.Action(
                "1",
                core.idle.name,
                None,
                st.clock,
                0,
                status=core.ActionStatus.FINISHED,
                end_settled=True,
            )
            chars = st.characters.set(
                "1", core.Character(done1, st.characters["1"].data)
            )
            core.reset_state(core.GameState(st.clock, chars, st.data, st.index))
            with mock.patch.object(choose, "choose", return_value=hop1_act):
                for _ in range(4):
                    core.step()
                    if activity.position_tuple(1) == tuple(ROOM_B):
                        break

    def test_multi_hop_walk_uses_native_rust_fast_path_and_zero_legacy_behave(
        self,
    ) -> None:
        """第 1 跳走 legacy 后，第 2..N 跳全部走 walking_movement.walk，零 legacy starts.behave，原生命中 > 0"""
        self._start_hop1_and_reach_b()
        self.assertEqual(activity.position_tuple(1), tuple(ROOM_B))
        self.assertEqual(
            walking_movement.destination_of(core.state(), "1"), PATH_D
        )

        eng = core._engine
        before_stats = dict(eng.stats()) if eng is not None else {}

        with (
            mock.patch.object(
                starts,
                "behave",
                side_effect=AssertionError(
                    "hops 2..N must not call starts.behave"
                ),
            ),
            mock.patch.object(
                choose,
                "choose",
                side_effect=AssertionError(
                    "hops 2..N must not call choose.choose"
                ),
            ),
        ):
            saw_walk_c = False
            saw_walk_c_finished = False
            saw_walk_d = False
            for _ in range(20):
                core.step()
                act1 = core.state().characters["1"].action
                if act1.action_id == walking_movement.WALK_ACTION_ID:
                    pos = activity.position_tuple(1)
                    if pos == tuple(ROOM_C) and not saw_walk_c:
                        saw_walk_c = True
                        beh = activity.behavior(1)
                        self.assertEqual(
                            beh.behavior_id, constant.Behavior.MOVE
                        )
                        self.assertEqual(beh.move_target, ROOM_C)
                        self.assertEqual(beh.move_final_target, ROOM_D)
                        self.assertEqual(beh.move_src, ROOM_A)
                        self.assertEqual(beh.duration, 3)
                        self.assertEqual(
                            activity.state(1),
                            constant.CharacterStatus.STATUS_MOVE,
                        )
                        self.assertEqual(scene_state.occupants(PATH_C), (1,))
                        self.assertEqual(scene_state.occupants(PATH_B), ())
                        self.assertIn(1, scene_state.occupants_view(PATH_C))
                        ctx = CheckContext(core.state())
                        self.assertEqual(ctx.position_tuple(1), tuple(ROOM_C))
                        self.assertEqual(
                            ctx.behavior(1).behavior_id, constant.Behavior.MOVE
                        )
                        self.assertEqual(ctx.behavior(1).move_target, ROOM_C)
                        self.assertEqual(
                            ctx.behavior(1).move_final_target, ROOM_D
                        )
                        self.assertEqual(
                            ctx.state(1), constant.CharacterStatus.STATUS_MOVE
                        )
                        self.assertEqual(ctx.room_occupants(PATH_C), (1,))
                        since_dt = game_time.at(act1.start)
                        mid_dt = game_time.at(act1.start + 2)
                        self.assertEqual(
                            realtime_settle.get_true_add_time(
                                1, mid_dt, since_dt
                            ),
                            2,
                        )
                    elif (
                        pos == tuple(ROOM_C)
                        and act1.status is core.ActionStatus.FINISHED
                    ):
                        saw_walk_c_finished = True
                        self.assertEqual(
                            activity.state(1),
                            constant.CharacterStatus.STATUS_ARDER,
                        )
                    elif pos == tuple(ROOM_D):
                        saw_walk_d = True
                        self.assertIsNone(
                            walking_movement.destination_of(core.state(), "1")
                        )
                        self.assertEqual(
                            activity.behavior(1).move_final_target, []
                        )
                        self.assertEqual(scene_state.occupants(PATH_D), (1,))
                        break

        self.assertTrue(saw_walk_c, "应经过原生步行跳点 C")
        self.assertTrue(
            saw_walk_c_finished, "跳点 C 到期后状态应回落为 STATUS_ARDER"
        )
        self.assertTrue(saw_walk_d, "应经原生步行抵达终点 D")

        if eng is not None:
            after_stats = dict(eng.stats())
            self.assertGreater(
                after_stats["native_body_hits"],
                before_stats["native_body_hits"],
            )
            self.assertGreater(
                after_stats["native_maintainer_hits"],
                before_stats["native_maintainer_hits"],
            )

    def test_boundary_fallbacks_player_room_lock_private_follow_and_carry(
        self,
    ) -> None:
        """进入玩家房间、离开玩家房间、锁门、私密房间、强制跟随均透明回退给 legacy choose；CARRY_MOVE 不挂接 destination"""
        self._start_hop1_and_reach_b()
        st = core.state()

        with working.based_on(st) as buf:
            activity.set_position(0, ROOM_C)
            st_entering_player = core.preview(st, buf.effects())
        self.assertIsNone(
            walking_bridge._can_use_native_walk_hop(
                st_entering_player, "1", PATH_D
            )
        )

        with working.based_on(st) as buf:
            activity.set_position(0, ROOM_B)
            st_leaving_player = core.preview(st, buf.effects())
        self.assertIsNone(
            walking_bridge._can_use_native_walk_hop(
                st_leaving_player, "1", PATH_D
            )
        )

        with working.based_on(st) as buf:
            scene_state.set_close_flag(PATH_B, 1)
            st_cur_locked = core.preview(st, buf.effects())
        self.assertIsNone(
            walking_bridge._can_use_native_walk_hop(st_cur_locked, "1", PATH_D)
        )

        with working.based_on(st) as buf:
            activity.set_position(1, ROOM_C)
            scene_state.set_close_flag(PATH_D, 1)
            st_dest_locked = core.preview(st, buf.effects())
        self.assertIsNone(
            walking_bridge._can_use_native_walk_hop(st_dest_locked, "1", PATH_D)
        )

        orig_tags = list(constant.scene_data[PATH_D].scene_tag)
        try:
            constant.scene_data[PATH_D].scene_tag = ["Dr_room"]
            with working.based_on(st) as buf:
                activity.set_position(1, ROOM_C)
                st_private = core.preview(st, buf.effects())
            self.assertIsNone(
                walking_bridge._can_use_native_walk_hop(st_private, "1", PATH_D)
            )
        finally:
            constant.scene_data[PATH_D].scene_tag = orig_tags

        with working.based_on(st) as buf:
            flags.set(1, is_follow=2)
            st_follow = core.preview(st, buf.effects())
        self.assertIsNone(
            walking_bridge._can_use_native_walk_hop(st_follow, "1", PATH_D)
        )

        carry_act = intent.behavior_action(
            1,
            {
                "behavior_id": constant.Behavior.CARRY_MOVE,
                "minutes": 2,
                "target": 1,
                "state": constant.CharacterStatus.STATUS_CARRY_MOVE,
                "fields": {
                    "behavior.move_target": tuple(ROOM_B),
                    "behavior.move_final_target": tuple(ROOM_D),
                },
            },
        )
        with working.based_on(st) as buf:
            activity.set_behavior(
                1,
                behavior_id=constant.Behavior.CARRY_MOVE,
                move_final_target=ROOM_D,
            )
            activity.set_position(1, ROOM_C)
            starts._sync_walk_destination(1, carry_act, tuple(ROOM_B))
            self.assertEqual(
                working.take_emitted(walking_movement.DESTINATION_KEY), ()
            )

    def test_cancel_movement_plan_clears_native_destination(self) -> None:
        """cancel_movement_plan 同步清空 move_final_target 与 walking_movement.destination"""
        self._start_hop1_and_reach_b()
        self.assertEqual(
            walking_movement.destination_of(core.state(), "1"), PATH_D
        )
        kernel_data.put(character_move.cancel_movement_plan, 1)
        self.assertIsNone(walking_movement.destination_of(core.state(), "1"))
        self.assertEqual(activity.behavior(1).move_final_target, [])

    def test_target_left_fires_when_target_walks_away_natively(self) -> None:
        """当目标干员通过原生 walking_movement.walk 离开房间时，以其为交互对象的干员触发 TargetLeft"""
        self._start_hop1_and_reach_b()
        self.world.chara(2, "干员乙", position=ROOM_B)
        st = core.state()
        act2 = core.Action(
            "2",
            actions.behave.name,
            {"behavior_id": constant.Behavior.WAIT, "minutes": 30},
            st.clock,
            30,
        )
        data2 = (
            st.characters["2"].data if "2" in st.characters else core.EMPTY_DATA
        )
        data2 = data2.set(character_location.LOCATION_KEY, PATH_B)
        data2 = data2.set(activity.POSITION, tuple(ROOM_B))
        data2 = data2.set(activity.TARGET, 1)
        chars = st.characters.set("2", core.Character(act2, data2))
        core.reset_state(core.GameState(st.clock, chars, st.data, st.index))

        for _ in range(10):
            core.step()
            if activity.position_tuple(1) == tuple(ROOM_C):
                break
        self.assertEqual(activity.position_tuple(1), tuple(ROOM_C))
        self.assertEqual(
            core.state().characters["1"].action.action_id,
            walking_movement.WALK_ACTION_ID,
        )
        for _ in range(5):
            if (
                core.state().characters["2"].action.status
                is core.ActionStatus.INTERRUPTED
            ):
                break
            core.step()
        self.assertIs(
            core.state().characters["2"].action.status,
            core.ActionStatus.INTERRUPTED,
        )

    def test_save_encode_mirrors_location_and_reset_normalizes_separators(
        self,
    ) -> None:
        """落盘编码将 character_location.location 镜像到 activity.position；读档 Reset 补齐并规范化异系统分隔符"""
        self._start_hop1_and_reach_b()
        for _ in range(10):
            core.step()
            if activity.position_tuple(1) == tuple(ROOM_C):
                break
        st = core.state()
        self.assertEqual(
            st.characters["1"].data[character_location.LOCATION_KEY], PATH_C
        )
        self.assertEqual(
            st.characters["1"].data[activity.POSITION], tuple(ROOM_B)
        )

        encoded = kernel_state.encode(st)
        self.assertEqual(
            encoded["characters"]["1"]["data"][activity.POSITION], ROOM_C
        )

        foreign = "\\" if os.sep == "/" else "/"
        from Script.Modules.save_load import reset as save_reset

        batch = core.StateBatch(st)
        batch.set_value("0", character_location.LOCATION_KEY, None)
        batch.set_value(
            "1", character_location.LOCATION_KEY, foreign.join(ROOM_C)
        )
        batch.set_value(
            "1", walking_movement.DESTINATION_KEY, foreign.join(ROOM_D)
        )
        dirty_loaded = batch.finish()
        synced = save_reset._sync_character_location(
            dirty_loaded, {"cause": "load"}
        )
        self.assertEqual(
            synced.characters["0"].data[character_location.LOCATION_KEY], PATH_P
        )
        self.assertEqual(
            synced.characters["1"].data[character_location.LOCATION_KEY], PATH_C
        )
        self.assertEqual(
            synced.characters["1"].data[walking_movement.DESTINATION_KEY],
            PATH_D,
        )

    def test_non_player_scene_move_event_adv_filter_detects_global_mod_event(
        self,
    ) -> None:
        """动态事件预筛在发现 adv_id=='0' 的非 place_0 NPC 移动事件时安全停用原生快速路径"""
        has_global, excluded = (
            walking_bridge._non_player_scene_move_event_info()
        )
        self.assertFalse(has_global)
        self.assertIsInstance(excluded, frozenset)

        fake_event = types.SimpleNamespace(
            adv_id="0", premise={"sys_1": 1, "in_gym_room": 1}
        )
        with (
            mock.patch.dict(
                game_config.config_event,
                {"__mod_global_npc_move__": fake_event},
            ),
            mock.patch.dict(
                game_config.config_event_status_data,
                {
                    constant.Behavior.MOVE: [
                        *game_config.config_event_status_data.get(
                            constant.Behavior.MOVE, ()
                        ),
                        "__mod_global_npc_move__",
                    ]
                },
            ),
        ):
            has_global_mod, _ = (
                walking_bridge._non_player_scene_move_event_info()
            )
            self.assertTrue(has_global_mod)

    def test_native_walk_hop_needs_evolve_via_fast_hook_parity(self) -> None:
        """原生多跳步行期间 _FAST_NEEDS_HOOK 按 action_start/duration 准确推进生理需求并与 Python 回退逐位一致"""
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 11, 2
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 12, 1
        )
        kernel_data.set_world(needs.set, 1, hunger=10)
        self._start_hop1_and_reach_b()
        for _ in range(4):
            core.step()
            if (
                core.state().characters["1"].action.action_id
                == walking_movement.WALK_ACTION_ID
            ):
                break
        st_walk = core.state()
        act = st_walk.characters["1"].action
        self.assertEqual(act.action_id, walking_movement.WALK_ACTION_ID)
        stored_beh = st_walk.characters["1"].data[activity.BEHAVIOR]
        assert isinstance(stored_beh, Mapping)
        stored_start = stored_beh["start_time"]
        stored_dur = stored_beh.get("duration", 0)
        assert isinstance(stored_start, int)
        assert isinstance(stored_dur, int)
        self.assertLessEqual(stored_start + stored_dur, act.start)

        needs_before = needs.of(1, st_walk)
        tired_before = needs_before["tired"]
        urine_before = needs_before["urine"]
        hunger_before = needs_before["hunger"]
        target_clock = act.end_time
        while core.state().clock < target_clock:
            core.step()
        st_after = core.state()
        needs_after = needs.of(1, st_after)
        self.assertEqual(
            needs_after["tired"],
            tired_before + act.duration * realtime_settle.TIRED_PER_MINUTE_NPC,
        )
        self.assertGreater(needs_after["urine"], urine_before)
        self.assertGreater(needs_after["hunger"], hunger_before)

        st_at_end = core.GameState(
            act.end_time, st_walk.characters, st_walk.data
        )
        py_fx = _native_callbacks_py.eval_time_elapse_py(
            st_at_end,
            act.start,
            act.end_time,
            time_hooks.FAST_NEEDS_RULES,
            (),
            False,
            False,
        )
        py_changes = [
            fx
            for fx in py_fx
            if isinstance(fx, core.Change)
            and fx.who == "1"
            and fx.key == needs.KEY
        ]
        self.assertEqual(len(py_changes), 1)
        patch_val = py_changes[0].operand
        assert isinstance(patch_val, Mapping)
        self.assertEqual(patch_val["tired"], needs_after["tired"])
        self.assertEqual(patch_val["urine"], needs_after["urine"])
        self.assertEqual(patch_val["hunger"], needs_after["hunger"])

    def test_may_need_conscious_continuous_reads_character_location_index(
        self,
    ) -> None:
        """原生步行更新 character_location 后，may_need_conscious_continuous 按最新位置与 by_location 占人判定裸露检查"""
        ch_data = {
            activity.POSITION: tuple(ROOM_A),
            character_location.LOCATION_KEY: PATH_C,
            wardrobe.KEY: {"cloth_wear": {"6": 0, "9": 0}},
        }
        by_location = {
            PATH_A: ("1",),
            PATH_C: ("1", "2", "3"),
        }
        self.assertTrue(
            realtime_settle.may_need_conscious_continuous(
                ch_data,
                None,
                None,
                None,
                game_time.minutes(START_DT),
                by_location,
            )
        )
        by_location_quiet = {
            PATH_A: ("1", "2", "3"),
            PATH_C: ("1", "2"),
        }
        self.assertFalse(
            realtime_settle.may_need_conscious_continuous(
                ch_data,
                None,
                None,
                None,
                game_time.minutes(START_DT),
                by_location_quiet,
            )
        )
