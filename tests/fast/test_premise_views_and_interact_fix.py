"""测试 interacting_character_end_info 修复、只读视角快照缓存与配置前提预排序。"""

import datetime
import os
import random
import types
import unittest
from unittest import mock

from Script.Config import game_config
from Script.Core import constant, constant_promise, num
from Script.Design import game_time, handle_npc_ai, handle_premise
from Script.Design.handle_premise import (
    handle_premise_H,
    handle_premise_fall,
    handle_premise_place,
    state_views,
)
from Script.Kernel import core, read_views, state as kernel_state, triggers
from Script.Modules.domains import (
    _store,
    action_info,
    activity,
    chara_life,
    flags,
    h_state,
    needs,
    roster,
    scene_state,
)
from Script.Modules.gameplay_resolution import view_cache
from Script.System.Education_System import education_constant, schedule_handle
from tests import chara_abilities as ca
from tests import kernel_data
from tests.chara_activity import aim, behave
from tests.fast.base import FastTestCase

ROOM = ["中枢", "博士房间"]
ROOM_PATH = os.sep.join(ROOM)
OTHER_ROOM = ["中枢", "走廊"]
OTHER_ROOM_PATH = os.sep.join(OTHER_ROOM)


class InteractingEndInfoFixTest(FastTestCase):
    """验证 interacting_character_end_info 时间比较修回原意后的空闲角色筛选语义。"""

    def setUp(self) -> None:
        """在同房间建立博士与四名干员，并将博士设为 H 中以隔离干员间筛选。"""
        super().setUp()
        self.now = game_time.now()
        self.world.chara(0, "博士", position=ROOM)
        self.npc1 = self.world.chara(1, "干员甲", position=ROOM)
        self.npc2 = self.world.chara(2, "干员乙", position=ROOM)
        self.npc3 = self.world.chara(3, "干员丙", position=ROOM)
        self.npc4 = self.world.chara(4, "干员丁", position=ROOM)
        kernel_data.put(flags.set, 0, is_h=1)
        for cid in (1, 2, 3, 4):
            behave(cid, constant.Behavior.SHARE_BLANKLY, start_time=self.now)

    def test_third_party_busy_before_end_time_excluded(self) -> None:
        """对象正与第三方互动且尚未到 end_time 时，不计为空闲交互对象。"""
        end_future = self.now + datetime.timedelta(minutes=30)
        kernel_data.put(flags.set, 3, is_h=1)
        kernel_data.put(flags.set, 4, is_h=1)
        kernel_data.put(
            action_info.set,
            2,
            "interacting_character_end_info",
            [3, end_future],
        )
        self.assertFalse(handle_npc_ai.has_free_character(1))
        self.assertEqual(handle_npc_ai.select_random_free_character(1), -1)

    def test_same_partner_still_allowed_before_end_time(self) -> None:
        """end_info[0] 为发起者自己时，即使未到 end_time 仍视为可交互对象。"""
        end_future = self.now + datetime.timedelta(minutes=30)
        kernel_data.put(flags.set, 3, is_h=1)
        kernel_data.put(flags.set, 4, is_h=1)
        kernel_data.put(
            action_info.set,
            2,
            "interacting_character_end_info",
            [1, end_future],
        )
        self.assertTrue(handle_npc_ai.has_free_character(1))
        self.assertEqual(handle_npc_ai.select_random_free_character(1), 2)

    def test_exact_end_time_and_past_end_time_are_free(self) -> None:
        """发起者 start_time 等于或晚于 end_time 时，对方已结束互动恢复空闲。"""
        kernel_data.put(flags.set, 3, is_h=1)
        kernel_data.put(flags.set, 4, is_h=1)
        past = self.now - datetime.timedelta(minutes=5)
        for end_dt in (self.now, past):
            with self.subTest(end_dt=end_dt):
                kernel_data.put(
                    action_info.set,
                    2,
                    "interacting_character_end_info",
                    [99, end_dt],
                )
                self.assertTrue(handle_npc_ai.has_free_character(1))
                self.assertEqual(
                    handle_npc_ai.select_random_free_character(1), 2
                )

    def test_ordered_free_candidates_skip_busy_and_pick_deterministically(
        self,
    ) -> None:
        """同房多人时仅排除未结束的第三方互动对象，其余按升序确定性抽样。"""
        future = self.now + datetime.timedelta(minutes=15)
        kernel_data.put(
            action_info.set,
            2,
            "interacting_character_end_info",
            [9, future],
        )
        kernel_data.put(
            action_info.set,
            3,
            "interacting_character_end_info",
            [1, future],
        )
        ordered = list(handle_npc_ai._iter_free_characters(1, ordered=True))
        self.assertEqual(ordered, [3, 4])
        rng_state = random.getstate()
        try:
            random.seed(42)
            picked = handle_npc_ai.select_random_free_character(1)
            random.seed(42)
            expected = random.choice([3, 4])
            self.assertEqual(picked, expected)
        finally:
            random.setstate(rng_state)


class StateViewsCacheTest(FastTestCase):
    """验证房间级与全局级只读视角快照缓存的命中、失效与触发器读追踪旁路。"""

    def setUp(self) -> None:
        """建立同房博士与四名干员并清空视角缓存。"""
        super().setUp()
        state_views.clear_cache()
        self.now = game_time.now()
        self.world.chara(0, "博士", position=ROOM)
        self.npc1 = self.world.chara(1, "干员甲", position=ROOM)
        self.npc2 = self.world.chara(2, "干员乙", position=ROOM)
        self.npc3 = self.world.chara(3, "干员丙", position=ROOM)
        self.npc4 = self.world.chara(4, "干员丁", position=ROOM)
        for cid in (1, 2, 3, 4):
            behave(cid, constant.Behavior.SHARE_BLANKLY, start_time=self.now)

    def test_room_views_share_single_scan_across_characters(self) -> None:
        """同快照下多名角色询问同一房间视角时只扫描房间一次。"""
        state_views.clear_cache()
        real_occ = scene_state.occupants_view
        call_count = 0

        def counting_view(path: str):
            nonlocal call_count
            call_count += 1
            return real_occ(path)

        with mock.patch.object(
            scene_state, "occupants_view", side_effect=counting_view
        ):
            for cid in (1, 2, 3, 4):
                self.assertEqual(
                    handle_premise_place.handle_scene_others_conscious(cid), 1
                )
            self.assertEqual(call_count, 5)

        state_views.clear_cache()
        real_sorted = scene_state.occupants
        sorted_calls = 0

        def counting_sorted(path: str):
            nonlocal sorted_calls
            sorted_calls += 1
            return real_sorted(path)

        with mock.patch.object(
            scene_state, "occupants", side_effect=counting_sorted
        ):
            for cid in (1, 2, 3, 4):
                self.assertTrue(handle_npc_ai.has_free_character(cid))
                self.assertNotEqual(
                    handle_npc_ai.select_random_free_character(cid), -1
                )
            self.assertEqual(sorted_calls, 1)

    def test_global_lover_pet_view_shares_single_roster_scan(self) -> None:
        """全局恋人/宠物见证者在同快照下跨角色复用，且正确排除自身与目标。"""
        ca.talent(self.npc1)[203] = 1
        ca.talent(self.npc2)[214] = 1
        aim(0, 1)
        state_views.clear_cache()

        real_active = roster.active_sorted
        scan_count = 0

        def counting_active(game=None):
            nonlocal scan_count
            scan_count += 1
            return real_active(game)

        with mock.patch.object(
            roster, "active_sorted", side_effect=counting_active
        ):
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_lover(1), 0
            )
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_lover(2), 1
            )
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_lover_except_target(
                    2
                ),
                0,
            )
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_pet(2), 0
            )
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_pet(1), 1
            )
            self.assertEqual(
                handle_premise_fall.handle_player_have_other_pet_except_target(
                    1
                ),
                1,
            )
            self.assertEqual(scan_count, 1)

    def test_dirty_buffer_keeps_unrelated_cache_and_invalidates_dep(
        self,
    ) -> None:
        """缓冲区写无关键时命中缓存；写依赖键后立即刷新并反映未提交写入。"""
        aim(1, 0)
        kernel_data.put(flags.set, 3, unconscious_h=1)
        kernel_data.put(flags.set, 4, unconscious_h=1)
        self.assertEqual(
            handle_premise_place.handle_scene_others_conscious(1), 1
        )
        with kernel_data.scratch():
            needs.set(2, tired=num.from_int(50))
            self.assertEqual(
                set(state_views.room_conscious_awake_npcs(ROOM_PATH)), {1, 2}
            )
            flags.set(2, unconscious_h=1)
            self.assertEqual(
                state_views.room_conscious_awake_npcs(ROOM_PATH), (1,)
            )
            self.assertEqual(
                handle_premise_place.handle_scene_others_conscious(1), 0
            )
            self.assertEqual(
                handle_premise_place.handle_scene_all_others_unconscious_or_sleep(
                    1
                ),
                1,
            )
        self.assertEqual(
            handle_premise_place.handle_scene_others_conscious(1), 1
        )

    def test_trigger_tracked_state_bypasses_warm_cache(self) -> None:
        """即使干净缓存已预热，事件触发器读追踪视图下仍绕过缓存并完整记录细粒度槽位。"""
        aim(1, 0)
        self.assertEqual(
            handle_premise_place.handle_scene_others_conscious(1), 1
        )
        spec = triggers.EventSpec("test.others_conscious", "global")

        def send(_name: str, _args: tuple[object, ...]) -> object:
            return handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OTHERS_CONSCIOUS, 1
            )

        result, reads = triggers.eval_check(
            spec,
            None,
            core.world().snapshot_with_index(),
            send,
            core._swap_read_view,
        )
        self.assertEqual(result, 1)
        self.assertIn(("is", scene_state.BY_ROOM, ROOM_PATH), reads)
        self.assertNotIn(("is", scene_state.BY_ROOM, OTHER_ROOM_PATH), reads)
        self.assertNotIn(read_views.UNTRACKED, reads)
        self.assertNotIn(read_views.INDEX_ALL, reads)

    def test_live_world_in_epoch_dep_write_and_world_trigger_bypass(
        self,
    ) -> None:
        """实时 World 同代际写无关键命中缓存、写依赖键立即刷新，且 world_trigger 视图绕过缓存"""
        state_views.clear_cache()
        aim(1, 0)
        kernel_data.put(flags.set, 3, unconscious_h=1)
        kernel_data.put(flags.set, 4, unconscious_h=1)
        self.assertEqual(
            set(state_views.room_conscious_awake_npcs(ROOM_PATH)), {1, 2}
        )

        world = core.world()
        real_occ = scene_state.occupants_view
        scans = 0

        def count_occ(path: str):
            nonlocal scans
            scans += 1
            return real_occ(path)

        with mock.patch.object(
            scene_state, "occupants_view", side_effect=count_occ
        ):
            world.set_struct_field("2", needs.KEY, "tired", num.from_int(50))
            self.assertEqual(
                set(state_views.room_conscious_awake_npcs(ROOM_PATH)), {1, 2}
            )
            self.assertEqual(scans, 0)

            world.set_struct_field("2", flags.KEY, "unconscious_h", 1)
            self.assertEqual(
                state_views.room_conscious_awake_npcs(ROOM_PATH), (1,)
            )
            self.assertEqual(scans, 1)

            reads: set[tuple[str, ...]] = set()
            prev = core._world_rt._active_world_view
            core._world_rt._active_world_view = world.read_only_view(
                reads=reads
            )
            try:
                self.assertEqual(
                    state_views.room_conscious_awake_npcs(ROOM_PATH), (1,)
                )
            finally:
                core._world_rt._active_world_view = prev
            self.assertEqual(scans, 2)
            self.assertIn(("cf", "1", flags.KEY, "unconscious_h"), reads)
            self.assertIn(("cf", "1", activity.BEHAVIOR, "behavior_id"), reads)
            self.assertNotIn(("c", "1", activity.BEHAVIOR), reads)

    def test_intern_mentor_and_course_place_use_room_work_view(self) -> None:
        """实习带教与实习课程地点查询按工作类型视角返回最低 ID 导师并定位在岗房间。"""
        self.world.move(self.npc2.cid, OTHER_ROOM)
        kernel_data.put(chara_life.work_type.set, 1, 77)
        kernel_data.put(chara_life.work_type.set, 3, 77)
        kernel_data.put(chara_life.work_type.set, 4, 77)
        self.assertEqual(schedule_handle.get_intern_mentor(1, 77), 3)
        self.assertEqual(schedule_handle.get_intern_mentor(3, 77), 1)
        self.assertEqual(schedule_handle.get_intern_mentor(1, 88), -1)

        fake_work = types.SimpleNamespace(place_tag="Clinic", place="博士房间")
        with (
            mock.patch.dict(
                game_config.config_work_type, {77: fake_work}, clear=False
            ),
            mock.patch.dict(
                constant.place_data,
                {"Clinic": [OTHER_ROOM_PATH, ROOM_PATH]},
                clear=False,
            ),
        ):
            place = schedule_handle.get_course_place(
                {
                    "course_type": education_constant.COURSE_TYPE_INTERN,
                    "target": 77,
                }
            )
            self.assertEqual(place, ROOM)

    def test_sex_toy_summary_cached_across_all_six_premises(self) -> None:
        """六个情趣玩具房间前提共享一次房间汇总查询并返回准确结果。"""
        state_views.clear_cache()
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_two_chara_have_sex_toy(1), 0
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(1), 0
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_on(1), 0
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_not_weak(
                1
            ),
            0,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_weak_or_strong(
                1
            ),
            0,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_weak_or_middle(
                1
            ),
            0,
        )

    def test_sex_toy_summary_bypasses_open_editing_and_tracks_config_changes(
        self,
    ) -> None:
        """h_state.editing 未提交改动与配置表变更都不会污染或命中过期的情趣玩具摘要缓存。"""
        toy_id = next(
            bid
            for bid, item in game_config.config_body_item.items()
            if item.type == 2
        )
        state_views.clear_cache()
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(1), 0
        )
        with self.assertRaises(RuntimeError):
            with kernel_data.scratch():
                with h_state.editing(1) as editing_state:
                    editing_state.body_item[toy_id][1] = 1
                    self.assertEqual(
                        handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(
                            1
                        ),
                        1,
                    )
                    raise RuntimeError("abort edit")
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(1), 0
        )
        with kernel_data.writing():
            h_state.set_body_item(1, toy_id, active=True)
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(1), 1
        )
        other_id = next(
            bid
            for bid, item in game_config.config_body_item.items()
            if item.type != 2
        )
        with mock.patch.dict(
            game_config.config_body_item,
            {other_id: types.SimpleNamespace(type=2)},
            clear=True,
        ):
            self.assertEqual(
                handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(
                    1
                ),
                0,
            )

    def test_free_room_view_shared_across_distinct_start_times_and_off_roster_caller(
        self,
    ) -> None:
        """不同 start_time 复用同一房间空闲基础表；离编调用方同房仅 1 名在编成员时仍可见。"""
        for idx, cid in enumerate((1, 2, 3, 4)):
            behave(
                cid,
                constant.Behavior.SHARE_BLANKLY,
                start_time=self.now + datetime.timedelta(minutes=idx * 5),
            )
        state_views.clear_cache()
        real_sorted = scene_state.occupants
        scan_calls = 0

        def counting_sorted(path: str):
            nonlocal scan_calls
            scan_calls += 1
            return real_sorted(path)

        with mock.patch.object(
            scene_state, "occupants", side_effect=counting_sorted
        ):
            for cid in (1, 2, 3, 4):
                self.assertTrue(handle_npc_ai.has_free_character(cid))
            self.assertEqual(scan_calls, 1)

        self.world.move(self.npc2.cid, OTHER_ROOM)
        kernel_data.put(roster.remove, 3)
        kernel_data.put(activity.set_position, 3, OTHER_ROOM)
        self.assertTrue(handle_npc_ai.has_free_character(3))
        self.assertEqual(handle_npc_ai.select_random_free_character(3), 2)


class ConfigPremisePresortTest(FastTestCase):
    """验证配置前提载入预排序、动态替换回退与 presorted 路径一致性。"""

    def test_sorted_target_premises_reuses_tuple_and_falls_back_on_patch(
        self,
    ) -> None:
        """未替换的配置集合复用预排序元组；patch.dict 替换为新集合时回退现排。"""
        sample_set = {"z_prem", "a_prem", "m_prem"}
        with (
            mock.patch.dict(
                game_config.config_target_premise_data,
                {"test_target": sample_set},
                clear=False,
            ),
            mock.patch.dict(
                game_config._config_target_premise_sorted, {}, clear=True
            ),
        ):
            game_config._rebuild_sorted_premises(
                game_config.config_target_premise_data,
                game_config._config_target_premise_sorted,
            )
            first = game_config.sorted_target_premises("test_target")
            second = game_config.sorted_target_premises("test_target")
            self.assertIsInstance(first, tuple)
            self.assertIs(first, second)
            self.assertEqual(first, ("a_prem", "m_prem", "z_prem"))

            with mock.patch.dict(
                game_config.config_target_premise_data,
                {"test_target": {"b_prem", "a_prem"}},
            ):
                fallback = game_config.sorted_target_premises("test_target")
                self.assertEqual(list(fallback), ["a_prem", "b_prem"])

            sample_set.remove("z_prem")
            sample_set.add("b_prem")
            mutated = game_config.sorted_target_premises("test_target")
            self.assertEqual(list(mutated), ["a_prem", "b_prem", "m_prem"])

    def test_get_weight_presorted_matches_unsorted_without_resorting(
        self,
    ) -> None:
        """presorted=True 与默认路径权重完全一致，且不再调用内置 sorted()。"""
        self.world.chara(0, "博士", position=ROOM)
        self.world.chara(1, "干员甲", position=ROOM)
        premises = tuple(
            sorted(("high_1", constant_promise.Premise.SCENE_ONLY_TWO))
        )
        w_default, _ = handle_premise.get_weight_from_premise_dict(
            set(premises), 1, {}
        )
        with mock.patch(
            "Script.Design.handle_premise.sorted",
            side_effect=AssertionError("should not sort when presorted=True"),
            create=True,
        ):
            w_presorted, _ = handle_premise.get_weight_from_premise_dict(
                premises, 1, {}, presorted=True
            )
        self.assertEqual(w_presorted, w_default)
        self.assertGreater(w_presorted, 0)

    def test_view_cache_invalidates_offstage_writes_and_distinct_snapshots(
        self,
    ) -> None:
        """离场角色写入会令 view_cache 失效，且不同 GameState 快照按对象身份隔离不复用。"""
        view_cache.clear_cache()
        calls = 0

        def read_offstage() -> object:
            nonlocal calls
            calls += 1
            return _store.get("0", activity.POSITION)

        self.assertIsNotNone(
            view_cache.cached_query(
                (activity.POSITION,), ("offstage_pos",), read_offstage
            )
        )
        self.assertEqual(calls, 1)
        core.world().set_table(
            None,
            _store.OFFSTAGE,
            {"0": {activity.POSITION: ("中枢", "走廊")}},
        )
        got = view_cache.cached_query(
            (activity.POSITION,), ("offstage_pos",), read_offstage
        )
        self.assertEqual(got, ("中枢", "走廊"))
        self.assertEqual(calls, 2)

        snap_a = core.GameState(
            0, index=kernel_state.EMPTY_DATA.set("scene.by_room", "a")
        )
        snap_b = core.GameState(
            0, index=kernel_state.EMPTY_DATA.set("scene.by_room", "b")
        )
        with kernel_data.scratch(snap_a):
            res_a = view_cache.cached_query(
                (activity.POSITION,), ("idx_key",), lambda: dict(snap_a.index)
            )
        with kernel_data.scratch(snap_b):
            res_b = view_cache.cached_query(
                (activity.POSITION,), ("idx_key",), lambda: dict(snap_b.index)
            )
        self.assertNotEqual(res_a, res_b)


if __name__ == "__main__":
    unittest.main()
