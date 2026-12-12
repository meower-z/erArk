# -*- coding: UTF-8 -*-
"""
同场景角色查询与实时结算行为契约测试
==================================
验证实时持续结算、睡眠吵醒结算、房间人数与在场状态前提、
以及同场景空闲可交互角色筛选的边界行为与细粒度读追踪。
"""

import datetime
import os
import random
from unittest import mock

from Script.Core import constant, constant_promise, num
from Script.Design import game_time, handle_npc_ai, handle_premise
from Script.Design.npc_ai_target_filter import TargetSnapshot
from Script.Design.handle_premise import handle_premise_H, handle_premise_place
from Script.Kernel import core, read_views, triggers
from Script.Modules import load_order
from Script.Modules.domains import (
    action_info,
    activity,
    flags,
    h_state,
    needs,
    relations,
    room_interaction,
    room_set,
    roster,
    scene_state,
    status,
    wardrobe,
)
from Script.Modules.save_load import kernel_state
from Script.Settle import realtime_settle
from tests import chara_abilities as ca
from tests import kernel_data
from tests.chara_activity import aim, behave
from tests.fast.base import FastTestCase

ROOM = ["中枢", "博士房间"]
ROOM_PATH = os.sep.join(ROOM)
OTHER_ROOM = ["中枢", "走廊"]
OTHER_ROOM_PATH = os.sep.join(OTHER_ROOM)


class RoomQuerySemanticsTest(FastTestCase):
    """锁定实时结算、房间前提与空闲角色筛选的语义与读追踪边界"""

    def setUp(self) -> None:
        """建立博士与三名干员，默认位于不同场景便于逐项构造人数边界"""
        super().setUp()
        self.world.chara(0, "博士", position=ROOM)
        self.npc1 = self.world.chara(1, "干员甲", position=ROOM)
        self.npc2 = self.world.chara(2, "干员乙", position=OTHER_ROOM)
        self.npc3 = self.world.chara(3, "干员丙", position=OTHER_ROOM)

    def test_room_count_and_assistant_premises(self) -> None:
        """房间人数前提与助理前提在 1/2/3 人场景与有无玩家边界下返回准确结果"""
        self.assertTrue(handle_premise_place.handle_scene_only_two(1))
        self.assertFalse(handle_premise_place.handle_scene_over_two(1))
        self.assertFalse(handle_premise_place.handle_scene_only_one(1))
        self.assertTrue(handle_premise_place.handle_scene_over_one(1))
        self.assertEqual(handle_premise_place.handle_place_have_assistant(1), 0)

        self.world.move(self.npc3.cid, ROOM)
        self.assertFalse(handle_premise_place.handle_scene_only_two(1))
        self.assertTrue(handle_premise_place.handle_scene_over_two(1))
        self.assertTrue(handle_premise_place.handle_scene_only_one(2))
        self.assertFalse(handle_premise_place.handle_scene_over_one(2))

        kernel_data.put(relations.assistant_character_id.set, 0, self.npc3.cid)
        self.assertEqual(handle_premise_place.handle_place_have_assistant(1), 1)
        self.assertEqual(handle_premise_place.handle_place_have_assistant(2), 0)

    def test_conscious_and_h_room_premises(self) -> None:
        """在场清醒者、全员睡眠无意识、非隐奸H与多自慰逆推前提按边界返回"""
        self.world.move(self.npc2.cid, ROOM)
        self.world.move(self.npc3.cid, ROOM)
        aim(1, 0)

        self.assertEqual(
            handle_premise_place.handle_scene_others_conscious(1), 1
        )
        self.assertEqual(
            handle_premise_place.handle_scene_all_others_unconscious_or_sleep(
                1
            ),
            0,
        )

        behave(2, constant.Behavior.SLEEP)
        kernel_data.put(flags.set, 3, unconscious_h=1)
        self.assertEqual(
            handle_premise_place.handle_scene_others_conscious(1), 0
        )
        self.assertEqual(
            handle_premise_place.handle_scene_all_others_unconscious_or_sleep(
                1
            ),
            1,
        )

        kernel_data.put(flags.set, 2, is_h=True, hidden_sex_mode=1)
        self.assertEqual(handle_premise_place.handle_scene_someone_is_h(1), 999)
        self.assertEqual(
            handle_premise_place.handle_scene_someone_h_but_not_hidden_sex(1),
            0,
        )
        kernel_data.put(flags.set, 2, hidden_sex_mode=0)
        self.assertEqual(
            handle_premise_place.handle_scene_someone_h_but_not_hidden_sex(1),
            999,
        )

        kernel_data.put(flags.set, 1, npc_masturebate_for_player=True)
        self.assertEqual(
            handle_premise_place.handle_scene_have_multi_masturebate_to_pl_chara(
                0
            ),
            0,
        )
        kernel_data.put(flags.set, 2, npc_masturebate_for_player=True)
        self.assertEqual(
            handle_premise_place.handle_scene_have_multi_masturebate_to_pl_chara(
                0
            ),
            1,
        )

    def test_sex_toy_room_premises(self) -> None:
        """情趣玩具同房人数与档位前提按在场角色状态准确判定"""
        self.world.move(self.npc2.cid, ROOM)
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_two_chara_have_sex_toy(0),
            0,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(0),
            0,
        )
        with kernel_data.writing():
            h_state.set_body_item(1, 1, True)
            h_state.set_body_item(2, 1, True)
            flags.set(1, sex_toy_level=0)
            flags.set(2, sex_toy_level=2)
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_two_chara_have_sex_toy(0),
            1,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_off(0),
            1,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_on(0),
            1,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_weak_or_middle(
                0
            ),
            1,
        )
        self.assertEqual(
            handle_premise_H.handle_scene_have_over_one_chara_sex_toy_not_weak(
                0
            ),
            1,
        )

    def test_settle_conscious_continuous_room_rules(self) -> None:
        """有意识持续结算按人数与清醒在场者区分群交、未穿内衣、隐奸与露出羞耻"""
        with kernel_data.writing():
            wardrobe.set_part(1, "cloth_wear", 8, [])
            wardrobe.set_part(1, "cloth_wear", 9, [])
            flags.set(1, hidden_sex_mode=1)
        ca.ability(self.npc1)[34] = 0

        kernel_data.written(realtime_settle.settle_conscious_continuous, 1, 5)
        self.assertEqual(status.of(1)[16], 0)

        self.world.move(self.npc2.cid, ROOM)
        behave(2, constant.Behavior.SLEEP)
        kernel_data.written(realtime_settle.settle_conscious_continuous, 1, 5)
        self.assertEqual(status.of(1)[16], 0)

        behave(2, constant.Behavior.WAIT)
        kernel_data.written(realtime_settle.settle_conscious_continuous, 1, 5)
        shame_with_conscious = status.of(1)[16]
        self.assertGreater(shame_with_conscious, 0)

        kernel_data.put(status.set, 1, 16, num.from_int(0))
        with kernel_data.writing():
            flags.set(1, hidden_sex_mode=0, exhibitionism_sex_mode=1)
            wardrobe.set_part(1, "cloth_wear", 8, [1])
            wardrobe.set_part(1, "cloth_wear", 9, [1])
        kernel_data.written(realtime_settle.settle_conscious_continuous, 1, 5)
        self.assertGreater(status.of(1)[16], 0)
        self.assertIs(type(status.of(1)[16]), int)

    def test_settle_sleep_disturbance_updates_sleep_value(self) -> None:
        """睡眠吵醒结算直接遍历不可变房间元组并减少同房睡眠角色熟睡值"""
        behave(0, constant.Behavior.CHAT)
        behave(1, constant.Behavior.SLEEP)
        kernel_data.put(needs.set, 1, sleep=num.from_int(500))
        before = needs.of(1)["sleep"]
        kernel_data.written(realtime_settle.settle_sleep_h, 0, 5)
        self.assertLess(needs.of(1)["sleep"], before)

    def test_free_character_selection_and_interact_premise(self) -> None:
        """空闲角色筛选排除H、移动、睡眠与隐奸角色，并在可交互时保持随机挑选"""
        self.world.move(self.npc2.cid, ROOM)
        self.world.move(self.npc3.cid, ROOM)
        with kernel_data.writing():
            flags.set(0, hidden_sex_mode=3)
            flags.set(2, is_h=True)
            flags.set(3, hidden_sex_mode=2)

        self.assertEqual(handle_npc_ai.select_random_free_character(1), -1)
        self.assertEqual(
            handle_premise_place.handle_scene_someone_can_be_interact(1), 0
        )

        with kernel_data.writing():
            flags.set(3, hidden_sex_mode=0)
        behave(3, constant.Behavior.SLEEP)
        self.assertEqual(handle_npc_ai.select_random_free_character(1), -1)

        with kernel_data.writing():
            flags.set(0, hidden_sex_mode=0)
            flags.set(2, is_h=False)
        behave(3, constant.Behavior.WAIT)

        before_rng = random.getstate()
        self.assertEqual(
            handle_premise_place.handle_scene_someone_can_be_interact(1), 1
        )
        self.assertEqual(random.getstate(), before_rng)
        self.assertTrue(handle_npc_ai.has_free_character(1))
        picked = set()
        for seed in range(20):
            random.seed(seed)
            picked.add(handle_npc_ai.select_random_free_character(1))
        self.assertEqual(picked, {0, 2, 3})

    def test_room_premise_read_tracking_stays_per_room(self) -> None:
        """房间人数前提在真实内核触发读视图下仅订阅自身位置与所在房间细粒度索引子键，不订阅粗槽或时钟"""
        self.world.move(self.npc2.cid, ROOM)
        spec = triggers.EventSpec("test.room_over_two", "global")

        def send(_name: str, _args: tuple[object, ...]) -> object:
            return handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_TWO, 1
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
        self.assertNotIn(("i", scene_state.BY_ROOM), reads)
        self.assertNotIn(("g", scene_state.BY_ROOM), reads)
        self.assertNotIn(read_views.INDEX_ALL, reads)
        self.assertNotIn(read_views.GLOBAL_ALL, reads)
        self.assertNotIn(read_views.UNTRACKED, reads)
        self.assertNotIn(read_views.CLOCK, reads)
        self.assertNotIn(read_views.ROSTER, reads)

    def _check_draw(self, who: int, allowed: list[int]) -> None:
        rng = random.Random()
        rng.setstate(random.getstate())
        self.assertEqual(handle_npc_ai.has_free_character(who), bool(allowed))
        for _ in range(8):
            expected = rng.choice(allowed) if allowed else -1
            self.assertEqual(
                handle_npc_ai.select_random_free_character(who), expected
            )
        self.assertEqual(random.getstate(), rng.getstate())

    def test_interaction_deadlines_follow_initiator_and_rollback(self) -> None:
        self.world.chara(71, "丁", position=ROOM)
        now = game_time.now()
        later = now + datetime.timedelta(minutes=2)
        end = "interacting_character_end_info"
        with kernel_data.writing():
            for cid in (0, 1, 2, 3, 71):
                activity.set_position(cid, ROOM)
                action_info.set(cid, end, [99, later])
            activity.update_behavior(1, start_time=now)
            action_info.set(1, end, [1, later])
            self._check_draw(1, [])
            action_info.set(3, end, [1, later])
            self._check_draw(1, [3])
            action_info.set(71, end, [99, now])
            self._check_draw(1, [3, 71])
            activity.update_behavior(1, start_time=later)
            self._check_draw(1, [0, 2, 3, 71])
        with kernel_data.scratch():
            activity.update_behavior(1, start_time=now)
            activity.set_position(3, OTHER_ROOM)
            self._check_draw(1, [71])
            flags.set(71, is_h=True)
            self._check_draw(1, [])
        self._check_draw(1, [0, 2, 3, 71])
        encoded = kernel_state.encode(core.world())
        core.reset_state(kernel_state.decode(encoded, tagged=True))
        self._check_draw(1, [0, 2, 3, 71])
        kernel_data.put(activity.update_behavior, 1, start_time=now)
        self._check_draw(1, [3, 71])

    def test_visible_npcs_follow_roster_and_exclude_self(self) -> None:
        def check(who: int, expected: bool) -> None:
            self.assertEqual(
                TargetSnapshot(who, {}).scene_has_other_non_hidden_h, expected
            )
            self.assertEqual(
                handle_premise_place.handle_scene_someone_h_but_not_hidden_sex(
                    who
                ),
                999 if expected else 0,
            )

        with kernel_data.writing():
            flags.set(0, is_h=True)
            flags.set(1, is_h=True)
            check(0, False)
            activity.set_position(2, ROOM)
            check(1, False)
            check(2, True)
            flags.set(1, hidden_sex_mode=1)
            check(2, False)
            flags.set(2, is_h=True)
            check(1, True)
            roster.remove(2)
            check(1, False)
            roster.add(2)
            check(1, True)

    def test_unrelated_commits_do_not_rescan_room(self) -> None:
        self.world.move(2, ROOM)
        self.world.move(3, ROOM)
        with (
            mock.patch.object(
                room_set.RoomOccupants, "__iter__", side_effect=AssertionError
            ),
            mock.patch.object(
                scene_state, "occupants", side_effect=AssertionError
            ),
        ):
            for cid in (1, 2, 3):
                kernel_data.put(needs.set, 0, hunger=num.from_int(cid))
                self.assertFalse(
                    TargetSnapshot(cid, {}).scene_has_other_non_hidden_h
                )
                self._check_draw(cid, [i for i in range(4) if i != cid])

    def test_offstage_player_and_preview_keep_distinct_pools(self) -> None:
        with kernel_data.writing():
            if core.world().has_character("0"):
                roster.remove_character("0")
            flags.set(0, hidden_sex_mode=3)
            self._check_draw(1, [])
            flags.set(0, hidden_sex_mode=2)
            self._check_draw(1, [0])
            flags.set(3, is_h=True)

        base = core.world().snapshot_with_index()
        move = core.StateChange(
            "2", activity.POSITION, tuple(OTHER_ROOM), tuple(ROOM)
        )
        moved = core.preview(base, (move,))

        def send(_name: str, _args: tuple[object, ...]) -> object:
            return True if handle_npc_ai.has_free_character(2) else None

        spec = triggers.EventSpec("test.scene_interact", "global")
        for snapshot, expected in ((moved, True), (base, None)):
            result, reads = triggers.eval_check(
                spec, None, snapshot, send, core._swap_read_view
            )
            self.assertEqual(result, expected)
            self.assertNotIn(read_views.UNTRACKED, reads)
        self._check_draw(1, [0])

    def test_interaction_plugin_can_leave_and_rejoin(self) -> None:
        self.addCleanup(core.load, load_order.LOAD_ORDER)
        core.load((scene_state,))
        self.assertIsNone(core.world().get_index(room_interaction.INDEX))
        self.assertIsNone(core.world().get_index(room_interaction.LOCATIONS))
        saved = kernel_state.encode(core.world())
        core.reset_state(kernel_state.decode(saved, tagged=True))
        kernel_data.put(flags.set, 0, is_h=True)
        self._check_draw(1, [])
        self.world.move(2, ROOM)
        self._check_draw(1, [2])
        self.assertIsNone(core.world().get_index(room_interaction.INDEX))
        core.load((scene_state, room_interaction))
        self.assertIsNotNone(core.world().get_index(room_interaction.INDEX))
        self._check_draw(1, [2])
        self.world.move(2, OTHER_ROOM)
        self._check_draw(1, [])

    def test_interaction_plugin_tracks_moves_without_scene_plugin(self) -> None:
        self.addCleanup(core.load, load_order.LOAD_ORDER)
        core.load((room_interaction,))
        saved = kernel_state.encode(core.world())
        core.reset_state(kernel_state.decode(saved, tagged=True))
        self.assertIsNotNone(core.world().get_index(room_interaction.INDEX))
        self.assertIsNotNone(core.world().get_index(room_interaction.LOCATIONS))
        self.world.move(2, ROOM)
        self._check_draw(1, [0, 2])
        kernel_data.put(flags.set, 2, is_h=True)
        self.assertTrue(TargetSnapshot(1, {}).scene_has_other_non_hidden_h)
        self.world.move(2, OTHER_ROOM)
        self.assertFalse(TargetSnapshot(1, {}).scene_has_other_non_hidden_h)
        self._check_draw(1, [0])
        self._check_draw(2, [3])
        core.load((room_interaction, scene_state))
        self.world.move(3, ROOM)
        self._check_draw(2, [])
        self._check_draw(1, [0, 3])
