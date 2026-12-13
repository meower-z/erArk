# -*- coding: UTF-8 -*-
"""
单层持久化反向房间索引（scene.by_room）专项回归测试
===================================================
覆盖 #806、#809、#811、#812、#813、#826 与每房间细粒度读追踪隔离：
- 仅监听房间 C 的触发器与 TargetLeft 不因无关房间 A/B 移动被唤醒，进出 C 时精准唤醒。
- 直接 AddCharacter / RemoveCharacter / StateChange 经 apply_effects 与 preview 同步 scene.by_room。
- 无界面子进程用 BACKEND_LOAD_ORDER 完成 save/load 往返与后续移动，零 Tk 导入。
- 读档 Reset 先归位 roster.offstage 再重建 scene.by_room；单步外写单次 Reset；PLACE-27 检出反向残留。
"""

import os
from collections.abc import Mapping
from unittest import mock

from immutables import Map

from Script.Core import save_handle
from Script.Design import character_behavior
from Script.Kernel import core, state as kernel_state_mod, triggers
from Script.Modules import load_order
from Script.Modules.domains import _store, activity, flags, identity, roster
from Script.Modules.domains import scene_state
from Script.Modules.gameplay_resolution import actions
from plugins.game_state_invariant_check.checks import check_place
from tests import kernel_data, kernel_project
from tests.education._outside_step import outside_step_keys
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.ui_free_subprocess import run_ui_free

ROOM_A = ("中枢", "走廊")
ROOM_A_PATH = os.sep.join(ROOM_A)
ROOM_B = ("中枢", "博士房间")
ROOM_B_PATH = os.sep.join(ROOM_B)
ROOM_C = ("医疗", "门诊室")
ROOM_C_PATH = os.sep.join(ROOM_C)


def _by_room(state: core.GameState) -> Mapping[str, core.JSON]:
    raw = state.index[scene_state.BY_ROOM]
    assert kernel_state_mod.is_persistent_map(raw)
    return raw


HEADLESS_SCENE_ROUND_TRIP = """
import os
from Script.Kernel import core, state as kernel_state_mod
from Script.Modules import backend_load_order
from Script.Modules.domains import _store, activity, roster, scene_state
from Script.Modules.save_load import kernel_state

core.load(backend_load_order.BACKEND_LOAD_ORDER)
room_a, room_b = ("中枢", "走廊"), ("中枢", "博士房间")
path_a, path_b = os.sep.join(room_a), os.sep.join(room_b)
base = core.GameState(0, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
core.reset_state(base)
with core.world().speculate() as w:
    _store.unpark_character(w, "0")
    activity.set_position(0, room_a)
    activity.set_position(1, room_a)
    activity.set_position(2, room_b)
    roster.set_active((1, 2), characters={})
    core.sync_world_derived()
    state = w.snapshot_with_index()
encoded = kernel_state.encode(state)
payload["omitted_on_encode"] = scene_state.BY_ROOM not in encoded["data"]
encoded["data"][scene_state.BY_ROOM] = {"脏房间": [999]}
decoded = kernel_state.decode(encoded, tagged=True)
payload["decoded_is_map"] = kernel_state_mod.is_persistent_map(
    decoded.index.get(scene_state.BY_ROOM)
)
payload["decoded_room_is_map"] = kernel_state_mod.is_persistent_map(
    decoded.index[scene_state.BY_ROOM][path_a]
)
payload["decoded_occ_a"] = list(scene_state.occupants(path_a, decoded))
payload["decoded_occ_b"] = list(scene_state.occupants(path_b, decoded))
core.reset_state(decoded)
with core.world().speculate() as w:
    activity.set_position(1, room_b)
    roster.remove(2)
    core.sync_world_derived()
    after = w.snapshot_with_index()
payload["after_is_map"] = kernel_state_mod.is_persistent_map(
    after.index.get(scene_state.BY_ROOM)
)
payload["after_occ_a"] = list(scene_state.occupants(path_a, after))
payload["after_occ_b"] = list(scene_state.occupants(path_b, after))
"""
""" 无界面子进程脚本：以 BACKEND_LOAD_ORDER 验证 scene.by_room 编解码往返与后续增量维护 """


class SceneByRoomKernelRegressionTest(KernelTestCase):
    """内核触发器细粒度隔离与直接内核效果同步回归测试"""

    def test_per_room_read_tracking_and_target_left_isolation(self) -> None:
        """无关房间 A/B 移动绝不唤醒监听 C 的触发器与无关干员的 TargetLeft，进出 C 精准唤醒"""
        toy = Toy()
        room_c_evals: list[tuple[int, ...]] = []
        target_left_evals: list[str] = []
        fired: list[str] = []

        def watch_room_c(v: core.ReadOnlyWorldView) -> str | None:
            occ = scene_state.occupants(ROOM_C_PATH, v)
            room_c_evals.append(occ)
            if 1 in occ and not v.get_table(None, "ack_c"):
                return "entered_c"
            return None

        @toy.event("WatchRoomC", watch_room_c)
        def on_room_c(_tag: str) -> core.Effects:
            fired.append("room_c")
            return (core.StateChange(None, "ack_c", None, True),)

        def watch_target_left(
            v: core.ReadOnlyWorldView, who: str
        ) -> str | None:
            target_left_evals.append(who)
            cid = int(who)
            if cid == 0 or v.get_table(None, f"ack_left_{who}"):
                return None
            return who if character_behavior.target_left(cid, v) else None

        @core.event(
            toy.name("WatchTargetLeft"),
            watch_target_left,
            scope="per-protagonist",
            order_key=int,
        )
        @toy.own
        def on_target_left(who: str) -> core.Effects:
            fired.append(f"left_{who}")
            return (core.StateChange(None, f"ack_left_{who}", None, True),)

        moves = [
            (core.StateChange("1", activity.POSITION, ROOM_A, ROOM_B),),
            (core.StateChange("1", activity.POSITION, ROOM_B, ROOM_C),),
            (core.StateChange("1", activity.POSITION, ROOM_C, ROOM_A),),
        ]
        step_no = [0]

        @toy.action("Mover")
        def mover(_act: core.Action) -> core.Effects:
            idx = step_no[0]
            step_no[0] += 1
            return moves[idx] if idx < len(moves) else ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(mover, who, 1))

        base = game(
            0,
            {"0": 0, "1": 10, "2": 10, "3": 10, "4": 10},
            {
                "0": {activity.POSITION: ROOM_C},
                "1": {activity.POSITION: ROOM_A},
                "2": {activity.POSITION: ROOM_A, activity.TARGET: 1},
                "3": {activity.POSITION: ROOM_C},
                "4": {activity.POSITION: ROOM_C, activity.TARGET: 3},
            },
        )
        core.load((scene_state, toy.module))
        core.reset_state(scene_state.rebuild_state(base))

        with mock.patch.object(
            triggers.TriggerTracker,
            "rebuild",
            autospec=True,
            side_effect=triggers.TriggerTracker.rebuild,
        ) as rebuild_spy:
            core.step()
            self.assertEqual(scene_state.occupants(ROOM_A_PATH), (2,))
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1,))
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), (0, 3, 4))
            room_c_evals.clear()
            target_left_evals.clear()
            core.step()
            self.assertEqual(room_c_evals, [])
            self.assertEqual(fired, ["left_2"])
            self.assertIn("2", target_left_evals)
            self.assertNotIn("4", target_left_evals)
            core.step()
            room_c_evals.clear()
            target_left_evals.clear()
            core.step()
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), (0, 1, 3, 4))
            self.assertNotIn(
                ROOM_B_PATH, _by_room(core.world().snapshot_with_index())
            )
            core.step()
            self.assertEqual(fired, ["left_2", "room_c"])
            self.assertEqual(room_c_evals, [(0, 1, 3, 4), (0, 1, 3, 4)])
            self.assertNotIn("4", target_left_evals)
            core.step()
            room_c_evals.clear()
            core.step()
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), (0, 3, 4))
            core.step()
            self.assertEqual(room_c_evals, [(0, 3, 4)])
        self.assertEqual(rebuild_spy.call_count, 1)

    def test_direct_kernel_effects_and_preview_sync_by_room(self) -> None:
        """直接提交 AddCharacter / RemoveCharacter / StateChange 在 preview 与 apply_effects 中均维护 scene.by_room"""
        toy = Toy()
        seq = [
            (core.AddCharacter("5", {activity.POSITION: ROOM_B}),),
            (core.StateChange("5", activity.POSITION, ROOM_B, ROOM_C),),
            (core.RemoveCharacter("5"),),
        ]
        stage = [0]

        @toy.action("DirectEffects")
        def direct(_act: core.Action) -> core.Effects:
            idx = stage[0]
            stage[0] += 1
            return seq[idx] if idx < len(seq) else ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(direct, who, 1))

        base = scene_state.rebuild_state(
            game(0, {"0": 0}, {"0": {activity.POSITION: ROOM_A}})
        )
        core.load((scene_state, toy.module))

        added = core.preview(base, seq[0])
        self.assertEqual(scene_state.occupants(ROOM_B_PATH, added), (5,))
        self.assertEqual(scene_state.occupants(ROOM_B_PATH, base), ())
        moved = core.preview(added, seq[1])
        self.assertNotIn(ROOM_B_PATH, _by_room(moved))
        self.assertEqual(scene_state.occupants(ROOM_C_PATH, moved), (5,))
        removed = core.preview(moved, seq[2])
        self.assertNotIn(ROOM_C_PATH, _by_room(removed))
        self.assertEqual(scene_state.occupants(ROOM_A_PATH, removed), (0,))

        core.reset_state(base)
        core.step()
        self.assertEqual(scene_state.occupants(ROOM_B_PATH), (5,))
        core.step()
        core.step()
        self.assertNotIn(
            ROOM_B_PATH, _by_room(core.world().snapshot_with_index())
        )
        self.assertEqual(scene_state.occupants(ROOM_C_PATH), (5,))
        core.step()
        core.step()
        self.assertNotIn(
            ROOM_C_PATH, _by_room(core.world().snapshot_with_index())
        )
        self.assertIsNone(scene_state.room_of(5))


class SceneByRoomWorldRegressionTest(FastTestCase):
    """无界面编解码、读档对齐后重建、缓冲区写后即读/单次 Reset 与 PLACE-27 回归测试"""

    def setUp(self) -> None:
        """初始化博士与三名干员"""
        super().setUp()
        self.world.chara(0, "博士", position=list(ROOM_A))
        self.world.chara(1, "干员甲", position=list(ROOM_B))
        self.world.chara(2, "干员乙", position=list(ROOM_A))
        self.world.chara(3, "干员丙", position=list(ROOM_B))

    def test_headless_backend_load_order_save_load_round_trip(self) -> None:
        """无界面子进程载入 BACKEND_LOAD_ORDER 后可完成 save/load 往返与后续移动，零 Tk 导入"""
        child = run_ui_free(HEADLESS_SCENE_ROUND_TRIP)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload,
            {
                "omitted_on_encode": True,
                "decoded_is_map": True,
                "decoded_room_is_map": True,
                "decoded_occ_a": [0, 1],
                "decoded_occ_b": [2],
                "after_is_map": True,
                "after_occ_a": [0],
                "after_occ_b": [1],
            },
        )

    def test_load_rebuilds_by_room_after_reconciling_offstage(self) -> None:
        """读档 Reset 先把 roster.offstage 位置归位再重建 scene.by_room，settle_player_target 看到真实房间"""
        seen_at_settle: list[tuple[int, ...]] = []
        for mod, attr, fn in (
            (save_handle, "install_save", lambda *_a: None),
            (save_handle, "exact_stats", lambda *_a: None),
            (actions, "project", lambda g: g),
            (
                character_behavior,
                "settle_player_target",
                lambda: seen_at_settle.append(
                    scene_state.occupants(ROOM_C_PATH)
                ),
            ),
        ):
            self.enterContext(mock.patch.object(mod, attr, fn))
        core.load(load_order.LOAD_ORDER)

        id_table = core.world().global_data().get(identity.KEY)
        assert isinstance(id_table, Mapping)
        act0 = core.Action("0", core.idle.name, None, 100, 1)
        act1 = core.Action("1", core.idle.name, None, 100, 1)
        incoming = core.GameState(
            100,
            Map(
                {
                    "0": core.Character(
                        act0, core.frozen_data({activity.POSITION: ROOM_C})
                    ),
                    "1": core.Character(act1, core.EMPTY_DATA),
                }
            ),
            core.frozen_data(
                {
                    identity.KEY: {"0": id_table["0"], "1": id_table["1"]},
                    _store.OFFSTAGE: {"1": {activity.POSITION: ROOM_C}},
                }
            ),
        )
        core.reset_state(incoming, {"cause": "load", "save": "1"})
        self.assertEqual(seen_at_settle, [(0, 1)])
        self.assertEqual(scene_state.occupants(ROOM_C_PATH), (0, 1))
        self.assertEqual(scene_state.occupants(os.sep.join(("0", "0"))), ())

    def test_intra_buffer_read_your_writes_and_single_reset_outside_step(
        self,
    ) -> None:
        """缓冲区内写后即读复用缓存且零 scene.by_room 效果；单步外每次写入仅触发一次提交"""
        self.assertNotIn(scene_state.BY_ROOM, outside_step_keys())
        with (
            mock.patch.object(
                scene_state,
                "_apply_room_delta",
                wraps=scene_state._apply_room_delta,
            ) as delta_spy,
            kernel_data.scratch() as w,
        ):
            activity.set_position(2, ROOM_B)
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1, 2, 3))
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1, 2, 3))
            self.assertEqual(scene_state.occupants(ROOM_A_PATH), (0,))
            self.assertEqual(delta_spy.call_count, 1)
            roster.remove(3)
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1, 2))
            self.assertFalse(scene_state.same_room(1, 3))
            self.assertEqual(delta_spy.call_count, 2)
            self.assertNotIn(scene_state.BY_ROOM, w.snapshot_with_index().data)

        for attr in (
            "put",
            "set_field",
            "delete_field",
            "set_family_entry",
            "delete_family_entry",
            "delete_table",
        ):
            self.enterContext(
                mock.patch.object(_store, attr, getattr(_store, attr))
            )
        for attr in ("add_character", "remove_character", "forget"):
            self.enterContext(
                mock.patch.object(roster, attr, getattr(roster, attr))
            )
        kernel_project.auto_commit_outside_step(outside_step_keys())
        with mock.patch.object(
            core.World,
            "transaction",
            autospec=True,
            side_effect=core.World.transaction,
        ) as txn_spy:
            activity.set_position(1, ROOM_C)
            self.assertEqual(txn_spy.call_count, 1)
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), (1,))
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (3,))
            roster.remove(1)
            self.assertEqual(txn_spy.call_count, 2)
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), ())
            self.assertIsNone(scene_state.room_of(1))
            roster.add(1)
            self.assertEqual(txn_spy.call_count, 3)
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), (1,))

    def test_place_27_detects_reverse_index_residue(self) -> None:
        """PLACE-27 在正向位置已离线但 scene.by_room 残留角色时检出不一致（含未知场景键）"""
        with kernel_data.writing():
            flags.set(0, bagging_chara_id=1)
            flags.set(1, be_bagged=True)
            roster.remove(1)
            activity.set_position(1, ("0", "0"))
        self.assertEqual(check_place.check_bagging_consistency(), [])

        corrupted = core.with_index_updates(
            core.world().snapshot_with_index(),
            scene_state.BY_ROOM,
            {ROOM_B_PATH: {"1": 1, "3": 3}},
        )
        core.reset_state(corrupted)
        self.assertIsNone(scene_state.room_of(1))
        hits = check_place.check_bagging_consistency()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].check_id, "PLACE-27")
        self.assertIn(ROOM_B_PATH, hits[0].message)

        ghost = "残余区" + os.sep + "残余房"
        corrupted_ghost = core.with_index_updates(
            core.world().snapshot_with_index(),
            scene_state.BY_ROOM,
            {ROOM_B_PATH: {"3": 3}, ghost: {"1": 1}},
        )
        core.reset_state(corrupted_ghost)
        hits_ghost = check_place.check_bagging_consistency()
        self.assertEqual(len(hits_ghost), 1)
        self.assertEqual(hits_ghost[0].check_id, "PLACE-27")
        self.assertIn(ghost, hits_ghost[0].message)
