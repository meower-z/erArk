# -*- coding: UTF-8 -*-
"""
GameState.index 独立索引字段、房间持久化集合与在编名册索引测试
==============================================================
- GameState.index 作为独立不可变字段参与版本绑定与冻结，但不干扰逻辑判等与哈希，
  且经 StateBatch 批量提交保留、存档编码天然省略。
- TrackedGameState.index 对索引子键提供细粒度 ("is", key, sub) 读追踪，
  与全局数据槽 ("g"/"gs"/GLOBAL_ALL) 严格隔离。
- scene.by_room 单房间内部采用持久化无序 immutables.Map，人群顺序进出不触发全屋排序或切片拷贝，
  room_occupants / occupants_view 提供零拷贝无序视图，旧列表拷贝函数已退役。
- roster.active 存放在 GameState.index，active_sorted / count 常态 O(1) 命中，
  缓冲区暂存进出写后即读，名册变更精准唤醒订阅触发器。
"""

import os
from collections.abc import Mapping
from typing import cast
from unittest import mock

from Script.Design import map_handle
from Script.Kernel import (
    core,
    read_views,
    state as kernel_state_mod,
    triggers,
)
from Script.Modules.domains import activity, roster, scene_state
from plugins import working_buffer as working
from Script.Modules.save_load import kernel_state
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game

ROOM_A = ("中枢", "走廊")
ROOM_A_PATH = os.sep.join(ROOM_A)
ROOM_B = ("中枢", "博士房间")
ROOM_B_PATH = os.sep.join(ROOM_B)
ROOM_C = ("医疗", "门诊室")
ROOM_C_PATH = os.sep.join(ROOM_C)


class GameStateIndexKernelTest(KernelTestCase):
    """验证 GameState.index 语义、持久化冻结、批量提交保留与细粒度索引读追踪"""

    def test_index_is_excluded_from_equality_preserved_in_batch_and_omitted_on_encode(
        self,
    ) -> None:
        """GameState.index 不影响逻辑判等与哈希，经 frozen_game 与 StateBatch 保留且不写入存档"""
        base = game(10, {"0": 10}, {"0": {"k": 1}})
        with_idx = core.with_index(base, "demo.idx", {"a": 1})
        self.assertEqual(with_idx, base)
        self.assertEqual(hash(with_idx), hash(base))
        self.assertEqual(
            dict(cast(Mapping[str, core.JSON], with_idx.index["demo.idx"])),
            {"a": 1},
        )
        self.assertTrue(
            kernel_state_mod.is_persistent_map(with_idx.index["demo.idx"])
        )

        batch = core.StateBatch(with_idx)
        batch.set_value("0", "k", 2)
        committed = batch.finish()
        self.assertTrue(
            kernel_state_mod.same_map(committed.index, with_idx.index)
        )
        self.assertEqual(core.value(committed, "0", "k"), 2)

        encoded = kernel_state.encode(committed)
        self.assertNotIn("demo.idx", encoded["data"])
        self.assertNotIn("index", encoded)

    def test_tracked_index_isolates_subkeys_and_global_data(self) -> None:
        """TrackedGameState.index 按细粒度索引子键唤醒触发器，与全局数据及无关子键完全隔离"""
        toy = Toy()
        evals: list[object] = []
        fired: list[str] = []

        def watch_sub_b(g: core.GameState) -> str | None:
            idx = core.index_value(g, "demo.map")
            val = (
                cast(Mapping[str, core.JSON], idx).get("b")
                if idx is not None
                else None
            )
            evals.append(val)
            return "hit" if val == 2 and not g.data.get("done") else None

        @toy.event("WatchIndexSubB", watch_sub_b)
        def on_sub_b(_tag: str) -> core.Effects:
            fired.append("b")
            return (core.StateChange(None, "done", None, True),)

        @core.on_commit(global_keys=("bump_a", "bump_b"))
        def maintain_demo(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            updates: dict[str, core.JSON] = {}
            if "bump_a" in delta.global_keys:
                updates["a"] = after.data["bump_a"]
            if "bump_b" in delta.global_keys:
                updates["b"] = after.data["bump_b"]
            return (
                core.with_index_updates(after, "demo.map", updates)
                if updates
                else after
            )

        steps = [
            (core.StateChange(None, "other", None, 1),),
            (core.StateChange(None, "bump_a", None, 1),),
            (core.StateChange(None, "bump_b", None, 2),),
        ]
        cursor = [0]

        @toy.action("Step")
        def step_act(_act: core.Action) -> core.Effects:
            idx = cursor[0]
            cursor[0] += 1
            return steps[idx] if idx < len(steps) else ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(step_act, who, 1))

        base = core.with_index(
            game(0, {"0": 0}), "demo.map", core.frozen_data({"a": 0, "b": 0})
        )
        core.load((__import__(__name__, fromlist=["*"]), toy.module))
        core.reset_state(base)

        core.step()
        evals.clear()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        core.step()
        self.assertEqual(fired, ["b"])
        self.assertEqual(evals, [2, 2])

    def test_roster_index_trigger_wakes_only_on_roster_change(self) -> None:
        """订阅 roster.active_sorted 的触发器仅在名册变动时唤醒，无关角色数据写入绝不误唤醒"""
        toy = Toy()
        evals: list[tuple[int, ...]] = []
        fired: list[str] = []

        def watch_roster(g: core.GameState) -> str | None:
            active = roster.active_sorted(g)
            evals.append(active)
            return "joined" if 2 in active and not g.data.get("ack") else None

        @toy.event("WatchRosterIndex", watch_roster)
        def on_roster(_tag: str) -> core.Effects:
            fired.append("joined")
            return (core.StateChange(None, "ack", None, True),)

        seq = [
            (core.StateChange("1", "unrelated", None, 99),),
            (core.AddCharacter("2", {}),),
        ]
        step_no = [0]

        @toy.action("Mut")
        def mut(_act: core.Action) -> core.Effects:
            idx = step_no[0]
            step_no[0] += 1
            return seq[idx] if idx < len(seq) else ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(mut, who, 1))

        base = roster.rebuild_state(game(0, {"0": 0, "1": 10}))
        core.load((roster, toy.module))
        core.reset_state(base)

        core.step()
        evals.clear()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        core.step()
        self.assertEqual(fired, ["joined"])
        self.assertEqual(evals, [(1, 2), (1, 2)])


class RoomPersistentSetAndRosterIndexTest(FastTestCase):
    """验证房间持久化无序集合、共享零拷贝查询接口、旧函数退役与在编名册 O(1) 索引"""

    def setUp(self) -> None:
        """建立博士与三名干员"""
        super().setUp()
        self.world.chara(0, "博士", position=list(ROOM_A))
        self.world.chara(1, "干员甲", position=list(ROOM_B))
        self.world.chara(2, "干员乙", position=list(ROOM_A))
        self.world.chara(3, "干员丙", position=list(ROOM_B))

    def test_legacy_room_list_copy_helper_is_retired(self) -> None:
        """旧的整屋列表拷贝函数 map_handle.get_chara_now_scene_all_chara_id_list 已退役"""
        self.assertFalse(
            hasattr(map_handle, "get_chara_now_scene_all_chara_id_list")
        )

    def test_crowded_room_sequential_entries_use_persistent_map_without_sorting(
        self,
    ) -> None:
        """100 人顺序进出同一房间全程使用持久化 Map 增量维护，写入与无序查询均不触发排序"""
        base = core.state()
        with working.based_on(base) as buf:
            for cid in range(10, 110):
                activity.set_position(cid, ROOM_A)
            roster.set_active((1, 2, 3, *range(10, 110)), characters={})
            state = core.preview(base, buf.effects())

        with mock.patch.object(
            scene_state,
            "_sorted_room_set",
            side_effect=AssertionError("unordered write/read must not sort"),
        ):
            for cid in range(10, 110):
                with working.based_on(state) as buf:
                    activity.set_position(cid, ROOM_C)
                    state = core.preview(state, buf.effects())
            by_room = cast(
                Mapping[str, core.JSON], state.index[scene_state.BY_ROOM]
            )
            self.assertTrue(kernel_state_mod.is_persistent_map(by_room))
            self.assertTrue(
                kernel_state_mod.is_persistent_map(by_room[ROOM_C_PATH])
            )
            view = scene_state.occupants_view(ROOM_C_PATH, state)
            self.assertEqual(len(view), 100)
            self.assertIn(10, view)
            self.assertIn(109, view)
            self.assertNotIn(0, view)
            self.assertEqual(set(view), set(range(10, 110)))
            self.assertEqual(
                set(scene_state.room_occupants(10, state)),
                set(range(10, 110)),
            )

        self.assertEqual(
            scene_state.room_occupants_sorted(10, state), tuple(range(10, 110))
        )

    def test_roster_active_index_o1_hit_and_buffer_overlay(self) -> None:
        """roster.active_sorted 与 count 常态 O(1) 命中索引不重排，缓冲区暂存进出写后即读"""
        state = core.state()
        self.assertEqual(state.index[roster.ACTIVE_INDEX], (1, 2, 3))
        with mock.patch.object(
            roster,
            "_build_active_sorted",
            side_effect=AssertionError("should hit GameState.index"),
        ):
            first = roster.active_sorted()
            self.assertEqual(first, (1, 2, 3))
            self.assertEqual(roster.active_sorted(), first)
            self.assertEqual(roster.count(), 3)

            with kernel_data.writing():
                roster.remove(2)
                self.assertEqual(roster.active_sorted(), (1, 3))
                self.assertEqual(roster.count(), 2)
                roster.add(2)
                self.assertEqual(roster.active_sorted(), (1, 2, 3))
                self.assertEqual(roster.count(), 3)

        self.assertEqual(core.state().index[roster.ACTIVE_INDEX], (1, 2, 3))
        reads: set[read_views.Slot] = set()
        spec = triggers.EventSpec("test.roster_index", "global")
        result, reads = triggers.eval_check(
            spec,
            None,
            core.state(),
            lambda _n, _a: roster.active_sorted(),
            core._swap_read_view,
        )
        self.assertEqual(result, (1, 2, 3))
        self.assertIn(("i", roster.ACTIVE_INDEX), reads)
        self.assertNotIn(read_views.UNTRACKED, reads)
        self.assertNotIn(read_views.GLOBAL_ALL, reads)
