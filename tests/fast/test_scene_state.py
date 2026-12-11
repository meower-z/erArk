# -*- coding: UTF-8 -*-
"""
场景运行态在内核状态里（scene.closed 与 scene.by_room）与单层持久化反向房间索引
============================================================================
- 门锁表只存已关门场景，解锁后移除条目，未在表内的场景读出 0，编解码往返不变。
- 反向索引 scene.by_room 存放单层持久化 Map[str, tuple[int, ...]]，不落盘，读档确定性重建。
- occupants 按 id 升序返回不可变元组；same_room/in_room/room_of 常数复杂度直接读规范位置。
- 移动、入离岛与批量替换在缓冲区内写后即读、提交期原子增量维护，旧快照与未改动房间保持共享。
"""

import os
import statistics
import time
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import cast
from unittest import mock

from immutables import Map

from Script.Core import constant, game_type
from Script.Design import character_behavior
from Script.Kernel import core, state as kernel_state_mod
from Script.Kernel.state import same_map
from Script.Modules.domains import (
    _store,
    activity,
    identity,
    roster,
    scene_state,
)
from Script.Modules.save_load import kernel_state, upgrade
from plugins.game_state_invariant_check import snapshot
from tests import kernel_data, kernel_project
from tests.education._outside_step import outside_step_keys
from tests.fast.base import FastTestCase

ROOM = ["中枢", "博士房间"]
ROOM_PATH = os.sep.join(ROOM)
CORRIDOR = ["中枢", "走廊"]
CORRIDOR_PATH = os.sep.join(CORRIDOR)
CLINIC = ["医疗", "门诊室"]
CLINIC_PATH = os.sep.join(CLINIC)


def _synthetic_indexed_state(
    n_npcs: int, rooms: Sequence[tuple[str, ...]]
) -> tuple[core.GameState, list[str]]:
    """构造含玩家 0 与 n_npcs 名活跃干员并已建立 scene.by_room 的合成 GameState"""
    base = core.GameState(0, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
    prev = core.world().snapshot_with_index()
    try:
        core.reset_state(base)
        with kernel_data.writing():
            roster.add_character("0")
            activity.set_position(0, rooms[0])
            for cid in range(1, n_npcs + 1):
                activity.set_position(cid, rooms[cid % len(rooms)])
            roster.set_active(range(1, n_npcs + 1), characters={})
        state = core.world().snapshot_with_index()
    finally:
        core.reset_state(prev)
    return state, [os.sep.join(room) for room in rooms]


class SceneStateTest(FastTestCase):
    """场景门锁读写、双向房间索引原子同步、存档重建、同房查询与规模不变性测试"""

    def setUp(self) -> None:
        """放入博士与三名干员，分别置于走廊与博士房间"""
        super().setUp()
        self.world.chara(0, "博士", position=CORRIDOR)
        self.world.chara(3, "干员丙", position=ROOM)
        self.world.chara(1, "干员甲", position=ROOM)
        self.world.chara(2, "干员乙", position=CORRIDOR)

    def test_close_flag_keeps_only_locked_rooms(self) -> None:
        """门锁表只保留已关门场景，未关门场景读出 0，写入 0 后移除条目"""
        self.assertIs(scene_state.closed(), core.EMPTY_DATA)
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 1)
        self.assertEqual(scene_state.closed(), Map({ROOM_PATH: 1}))
        self.assertEqual(scene_state.close_flag(CORRIDOR_PATH), 0)
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 0)
        self.assertEqual(scene_state.closed(), Map())

    def test_closed_map_is_zero_copy_on_read_write_and_adopt(self) -> None:
        """scene.closed 默认与写入均保持持久化 Map，读取直接返回不复制，无变化写入与清理不触发重放"""
        self.assertIs(scene_state.closed(), core.EMPTY_DATA)
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 1)
        first = core.world().snapshot_with_index()
        raw_first = first.data[scene_state.CLOSED]
        self.assertTrue(kernel_state_mod.is_persistent_map(raw_first))
        self.assertTrue(same_map(scene_state.closed(first), raw_first))
        self.assertTrue(same_map(scene_state.closed(), raw_first))

        with (
            kernel_data.writing(),
            mock.patch.object(
                _store,
                "put",
                side_effect=AssertionError("unexpected put on unchanged flag"),
            ),
        ):
            scene_state.set_close_flag(ROOM_PATH, 1)
            scene_state.set_close_flag(CORRIDOR_PATH, 0)
            scene_state.adopt_old_save({})

        kernel_data.put(scene_state.set_close_flag, CORRIDOR_PATH, 2)
        second = core.world().snapshot_with_index()
        raw_second = second.data[scene_state.CLOSED]
        self.assertTrue(kernel_state_mod.is_persistent_map(raw_second))
        self.assertEqual(
            scene_state.closed(second), Map({ROOM_PATH: 1, CORRIDOR_PATH: 2})
        )
        self.assertEqual(scene_state.closed(first), Map({ROOM_PATH: 1}))

        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 0)
        third = core.world().snapshot_with_index()
        self.assertTrue(
            kernel_state_mod.is_persistent_map(third.data[scene_state.CLOSED])
        )
        self.assertEqual(scene_state.closed(third), Map({CORRIDOR_PATH: 2}))
        self.assertEqual(
            scene_state.closed(second), Map({ROOM_PATH: 1, CORRIDOR_PATH: 2})
        )

    def test_close_flag_and_reverse_index_codec_contract(self) -> None:
        """存档只保存门锁与正向位置，不写出 scene.by_room；读档忽略磁盘脏索引并确定性重建 GameState.index"""
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 2)
        self.assertNotIn(scene_state.BY_ROOM, core.world().global_data())
        self.assertIn(scene_state.BY_ROOM, core.world().index_keys())
        encoded = kernel_state.encode(core.world())
        self.assertEqual(encoded["version"], upgrade.CURRENT)
        self.assertNotIn(scene_state.BY_ROOM, encoded["data"])

        encoded["data"][scene_state.BY_ROOM] = {"脏路径": [999]}
        decoded = kernel_state.decode(encoded, tagged=True)
        self.assertTrue(
            kernel_state_mod.is_persistent_map(decoded.data[scene_state.CLOSED])
        )
        self.assertEqual(scene_state.close_flag(ROOM_PATH, decoded), 2)
        legacy_with_map_paths = {**encoded, "map_paths": []}
        legacy_decoded = kernel_state.decode(legacy_with_map_paths, tagged=True)
        self.assertTrue(
            kernel_state_mod.is_persistent_map(
                legacy_decoded.data[scene_state.CLOSED]
            )
        )
        self.assertEqual(
            scene_state.closed(legacy_decoded), Map({ROOM_PATH: 2})
        )
        self.assertNotIn(scene_state.BY_ROOM, decoded.data)
        self.assertIn(scene_state.BY_ROOM, decoded.index)
        self.assertEqual(
            decoded.index[scene_state.BY_ROOM],
            core.world().get_index(scene_state.BY_ROOM),
        )
        self.assertEqual(scene_state.occupants(ROOM_PATH, decoded), (1, 3))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH, decoded), (0, 2))
        self.assertTrue(scene_state.same_room(1, 3, decoded))
        self.assertFalse(scene_state.same_room(0, 1, decoded))
        self.assertEqual(
            scene_state.rebuild_state(decoded).index[scene_state.BY_ROOM],
            decoded.index[scene_state.BY_ROOM],
        )

    def test_occupants_ascending_and_immutable_tuple(self) -> None:
        """occupants 按角色 id 升序返回不可变元组，重复读取复用同一元组对象"""
        occ = scene_state.occupants(ROOM_PATH)
        self.assertIsInstance(occ, tuple)
        self.assertEqual(occ, (1, 3))
        self.assertIs(scene_state.occupants(ROOM_PATH), occ)
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 2))
        self.assertEqual(scene_state.occupants(CLINIC_PATH), ())

    def test_atomic_bidirectional_updates_and_snapshot_isolation(self) -> None:
        """同一缓冲区内移动、入离岛与离场改位置原子同步双向索引，旧快照保持不变"""
        before = core.world().snapshot_with_index()
        with kernel_data.writing():
            self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 3))
            activity.set_position(2, ROOM)
            self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 2, 3))
            self.assertEqual(scene_state.room_of(2), ROOM_PATH)
            self.assertTrue(scene_state.same_room(1, 2))

            roster.remove(3)
            self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 2))
            self.assertIsNone(scene_state.room_of(3))
            self.assertFalse(scene_state.same_room(1, 3))

            activity.set_position(3, CLINIC)
            self.assertEqual(scene_state.occupants(CLINIC_PATH), ())
            self.assertIsNone(scene_state.room_of(3))

            roster.add(3)
            self.assertEqual(scene_state.occupants(CLINIC_PATH), (3,))
            self.assertEqual(scene_state.room_of(3), CLINIC_PATH)

            self.assertEqual(scene_state.occupants(ROOM_PATH, before), (1, 3))
            self.assertEqual(scene_state.room_of(2, before), CORRIDOR_PATH)
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 2))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0,))
        self.assertEqual(scene_state.occupants(CLINIC_PATH), (3,))

    def test_bulk_roster_mutations_and_player_zero_preserved(self) -> None:
        """drop_active、clear_active、set_active 与 discard(0) 均保持索引同步且永不移出玩家 0"""
        with kernel_data.writing():
            roster.discard(0)
            self.assertEqual(scene_state.room_of(0), CORRIDOR_PATH)
            self.assertTrue(scene_state.in_room(0, CORRIDOR_PATH))

            removed = roster.drop_active({1, 2})
            self.assertEqual(removed, 2)
            self.assertEqual(scene_state.occupants(ROOM_PATH), (3,))
            self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0,))

            roster.clear_active()
            self.assertEqual(scene_state.occupants(ROOM_PATH), ())
            self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0,))

            roster.set_active((1, 2), characters={})
            self.assertEqual(scene_state.occupants(ROOM_PATH), (1,))
            self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 2))

    def test_colocation_and_target_left_skip_occupant_list(self) -> None:
        """same_room 与 target_left 走正向位置常数比对，不调用 occupants"""
        kernel_data.put(activity.set_target, 1, 3)
        kernel_data.put(activity.set_target, 2, 3)
        state = core.world().snapshot_with_index()
        with mock.patch.object(
            scene_state,
            "occupants",
            side_effect=AssertionError("should not run"),
        ):
            self.assertTrue(scene_state.same_room(1, 3, state))
            self.assertFalse(scene_state.same_room(2, 3, state))
            self.assertFalse(character_behavior.target_left(1, state))
            self.assertTrue(character_behavior.target_left(2, state))

        kernel_data.put(roster.remove, 3)
        after_leave = core.world().snapshot_with_index()
        self.assertFalse(scene_state.same_room(1, 3, after_leave))
        self.assertTrue(character_behavior.target_left(1, after_leave))

    def test_scaling_20_vs_200_stays_sublinear_with_zero_full_scans(
        self,
    ) -> None:
        """20 人与 200 人规模下查询不扫描名册，单层反向表持久化存储且未改动房间共享原元组引用"""
        rooms = [(f"区{i // 10}", f"房{i}") for i in range(40)]
        for n_npcs in (20, 200):
            state, paths = _synthetic_indexed_state(n_npcs, rooms)
            before_idx = cast(
                Mapping[str, core.JSON], state.index[scene_state.BY_ROOM]
            )
            self.assertTrue(kernel_state_mod.is_persistent_map(before_idx))
            self.assertTrue(
                kernel_state_mod.is_persistent_map(before_idx[paths[0]])
            )
            untouched_occ = scene_state.occupants(paths[0], state)
            with (
                mock.patch.object(
                    roster,
                    "active_sorted",
                    side_effect=AssertionError("unexpected roster scan"),
                ),
                mock.patch.object(
                    activity,
                    "position_tuple",
                    side_effect=AssertionError("unexpected position scan"),
                ),
            ):
                occ = scene_state.occupants(paths[0], state)
                self.assertIs(occ, untouched_occ)
                self.assertIn(0, occ)
            with mock.patch.object(
                roster,
                "active_sorted",
                side_effect=AssertionError("unexpected roster scan"),
            ):
                self.assertTrue(scene_state.same_room(0, 0, state))
                self.assertFalse(scene_state.same_room(0, 1, state))
                self.assertTrue(scene_state.in_room(1, paths[1], state))

            core.reset_state(state)
            with kernel_data.writing():
                activity.set_position(1, rooms[2])
            moved = core.world().snapshot_with_index()
            after_idx = cast(
                Mapping[str, core.JSON], moved.index[scene_state.BY_ROOM]
            )
            self.assertTrue(kernel_state_mod.is_persistent_map(after_idx))
            self.assertTrue(same_map(after_idx[paths[0]], before_idx[paths[0]]))
            self.assertNotIn(1, scene_state.occupants(paths[1], moved))
            self.assertIn(1, scene_state.occupants(paths[2], moved))
            self.assertEqual(scene_state.room_of(1, moved), paths[2])
            self.assertIs(scene_state.occupants(paths[0], moved), untouched_occ)
            self.assertIn(1, scene_state.occupants(paths[1], state))

    def test_single_move_commit_cpu_scales_sublinearly_20_vs_359(self) -> None:
        """20 人与 359 人规模下单角色移动提交双向房间索引，CPU 耗时保持 O(1) 不随 N 线性增长"""
        rooms = [(f"区{i // 10}", f"房{i}") for i in range(40)]
        small, paths_s = _synthetic_indexed_state(20, rooms)
        large, paths_l = _synthetic_indexed_state(359, rooms)

        def _measure_moves(
            state: core.GameState, paths: list[str], rounds: int
        ) -> float:
            core.reset_state(state)
            t0 = time.process_time()
            for i in range(rounds):
                dest = rooms[2] if (i & 1) == 0 else rooms[3]
                dest_path = paths[2] if (i & 1) == 0 else paths[3]
                with kernel_data.writing():
                    activity.set_position(1, dest)
                self.assertEqual(
                    scene_state.room_of(1, core.world()), dest_path
                )
            return time.process_time() - t0

        _measure_moves(small, paths_s, 4)
        _measure_moves(large, paths_l, 4)
        cpu_s_runs: list[float] = []
        cpu_l_runs: list[float] = []
        for _ in range(5):
            cpu_s_runs.append(_measure_moves(small, paths_s, 60))
            cpu_l_runs.append(_measure_moves(large, paths_l, 60))
        cpu_s = statistics.median(cpu_s_runs)
        cpu_l = statistics.median(cpu_l_runs)
        self.assertLess(
            cpu_l / max(cpu_s, 1e-6),
            2.0,
            f"room-index move cpu ratio too high: small={cpu_s:.6f}s, large={cpu_l:.6f}s",
        )

    def test_player_leaving_unlocks(self) -> None:
        """玩家在已锁房间内时干员离开保持锁门，玩家离开后房间解锁"""
        self.world.move(0, ROOM)
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 1)
        self.world.move(1, CORRIDOR)
        self.assertEqual(scene_state.close_flag(ROOM_PATH), 1)
        self.world.move(0, CORRIDOR)
        self.assertEqual(scene_state.closed(), Map())
        self.assertEqual(scene_state.occupants(ROOM_PATH), (3,))

    def test_adopt_old_save_imports_flags_and_rebuilds_index(self) -> None:
        """adopt_old_save 移除 scene_data，导入有效非 0 门锁并确定性重建双向房间索引"""
        room, corridor, gone = (
            game_type.Scene(),
            game_type.Scene(),
            game_type.Scene(),
        )
        vars(room)["close_flag"] = 1
        vars(corridor)["close_flag"] = 0
        vars(gone)["close_flag"] = 2
        loaded = {
            "scene_data": {
                ROOM_PATH: room,
                CORRIDOR_PATH: corridor,
                "旧区块\\旧房间": gone,
            }
        }
        self.assertNotIn("旧区块\\旧房间", constant.scene_data)
        with kernel_data.writing():
            scene_state.adopt_old_save(loaded)
        self.assertNotIn("scene_data", loaded)
        self.assertEqual(scene_state.closed(), Map({ROOM_PATH: 1}))
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 3))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 2))

    def test_adopt_old_save_tidies_stored_flags(self) -> None:
        """adopt_old_save 在属性表不含 scene_data 时仍规范化已存门锁的异系统分隔符并剔除无效场景"""
        foreign = "\\" if os.sep == "/" else "/"
        kernel_data.put(scene_state.set_close_flag, foreign.join(ROOM), 1)
        kernel_data.put(
            scene_state.set_close_flag, "旧区块" + os.sep + "旧房间", 2
        )
        with kernel_data.writing():
            scene_state.adopt_old_save({})
        self.assertTrue(
            kernel_state_mod.is_persistent_map(
                core.world().global_data()[scene_state.CLOSED]
            )
        )
        self.assertEqual(scene_state.closed(), Map({ROOM_PATH: 1}))

    def test_adopt_old_save_keeps_local_flag_over_foreign_duplicate(
        self,
    ) -> None:
        """adopt_old_save 清理异系统分隔符重复键时优先保留已存在的本地路径门锁值"""
        foreign = "\\" if os.sep == "/" else "/"
        kernel_data.put(scene_state.set_close_flag, foreign.join(ROOM), 1)
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 2)
        with kernel_data.writing():
            scene_state.adopt_old_save({})
        self.assertEqual(scene_state.closed(), Map({ROOM_PATH: 2}))

    def test_store_put_freezes_proxy_closed_to_map(
        self,
    ) -> None:
        """全树统一持久化冻结会将传入 scene.closed 的 MappingProxyType 直接冻成持久化 Map"""
        for entries in ({}, {ROOM_PATH: 1}):
            with self.subTest(entries=entries):
                raw: Mapping[str, core.JSON] = MappingProxyType(entries)
                with kernel_data.writing():
                    _store.put(None, scene_state.CLOSED, raw)
                stored = scene_state.closed()
                self.assertTrue(kernel_state_mod.is_persistent_map(stored))
                self.assertEqual(stored, Map(entries))
                encoded = kernel_state.encode(core.world())
                self.assertNotIn("map_paths", encoded)

    def test_snapshot_lists_occupied_and_locked_scenes(self) -> None:
        """build_snapshot 的 scene_data 只列出有角色或已关门的场景，并附升序 character_list 与 close_flag"""
        kernel_data.put(scene_state.set_close_flag, ROOM_PATH, 1)
        self.assertEqual(
            snapshot.build_snapshot()["scene_data"],
            {
                ROOM_PATH: {"character_list": [1, 3], "close_flag": 1},
                CORRIDOR_PATH: {"character_list": [0, 2], "close_flag": 0},
            },
        )

    def test_education_outside_step_roster_and_position_sync(self) -> None:
        """教育引导开启单步外自动提交后，单步外入离名册、移动位置与空索引重建均原子同步房间索引且不削弱单步内护栏"""
        with self.assertRaises(RuntimeError):
            roster.add(10)

        saved_store = {
            attr: getattr(_store, attr)
            for attr in (
                "put",
                "set_field",
                "delete_field",
                "set_family_entry",
                "delete_family_entry",
                "delete_table",
            )
        }
        saved_roster = {
            attr: getattr(roster, attr)
            for attr in ("add_character", "remove_character", "forget")
        }

        def restore_store() -> None:
            for attr, fn in saved_store.items():
                setattr(_store, attr, fn)
            for attr, fn in saved_roster.items():
                setattr(roster, attr, fn)

        self.addCleanup(restore_store)
        kernel_project.auto_commit_outside_step(outside_step_keys())

        kernel_data.put(
            identity.put, identity.Identity(10, name="新干员", sex=1)
        )
        kernel_data.put(activity.set_position, 10, ROOM)
        roster.add(10)
        self.assertEqual(scene_state.room_of(10), ROOM_PATH)
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 3, 10))
        self.assertTrue(scene_state.same_room(1, 10))

        kernel_data.put(activity.set_position, 10, CLINIC)
        self.assertEqual(scene_state.room_of(10), CLINIC_PATH)
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1, 3))
        self.assertEqual(scene_state.occupants(CLINIC_PATH), (10,))

        activity.set_position(10, CORRIDOR)
        self.assertEqual(scene_state.room_of(10), CORRIDOR_PATH)
        self.assertEqual(scene_state.occupants(CLINIC_PATH), ())
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 2, 10))
        self.assertTrue(scene_state.same_room(0, 10))

        roster.discard(10)
        self.assertIsNone(scene_state.room_of(10))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 2))

        roster.set_active((1, 10), characters={})
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1,))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 10))

        with kernel_project.stepping():
            with self.assertRaises(RuntimeError):
                roster.add(11)
            with self.assertRaises(RuntimeError):
                activity.set_position(1, CLINIC)

        no_index_state = core.GameState(
            core.world().clock,
            core.world().snapshot().characters,
            core.world().global_data(),
            core.EMPTY_DATA,
        )
        core.reset_state(no_index_state)
        self.assertNotIn(scene_state.BY_ROOM, core.world().index_keys())
        kernel_data.put(activity.set_position, 12, CLINIC)
        roster.add(12)
        self.assertIn(scene_state.BY_ROOM, core.world().index_keys())
        self.assertIn(roster.ACTIVE_INDEX, core.world().index_keys())
        self.assertEqual(scene_state.occupants(CLINIC_PATH), (12,))
        self.assertEqual(scene_state.occupants(ROOM_PATH), (1,))
        self.assertEqual(scene_state.occupants(CORRIDOR_PATH), (0, 10))
