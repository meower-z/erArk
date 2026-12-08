# -*- coding: UTF-8 -*-
"""
玩家 0 排除出在编名册后的同场景前提与核心调用方回归测试
======================================================
验证 roster.active 不含玩家 0 时：
- 场景在场计算与 place_10/place_11/place_12/place_13（含邀请群交前提 place_11）仍计入玩家 0，
  且任一同场干员离开后 place_11 立即失效；
- 内核行动名单、食堂备餐、时停开关、A3 指定角色前提与并发召集等调用方口径一致。
"""

import datetime

from Script.Config import game_config
from Script.Core import constant, constant_promise, game_type
from Script.Design import handle_premise, map_handle
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    flags,
    kitchen,
    roster,
    scene_state,
)
from Script.Modules.gameplay_resolution import actions, follow_service
from plugins import working_buffer as working
from Script.Settle import default as settle_default
from Script.System.Cooking_System import cooking
from tests.fast.base import FastTestCase


class RosterPlayerExclusionCallersTest(FastTestCase):
    """玩家 0 不在 roster.active 时同场景前提与核心调用方的行为回归"""

    def setUp(self) -> None:
        """建立玩家 0 与两名在编干员并打开基于当前状态的缓冲区"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        self.world.chara(2, "凯尔希")
        self.enterContext(working.based_on(core.state()))
        self.assertFalse(roster.has(0))
        self.assertEqual(roster.active_sorted(), (1, 2))

    def test_place_11_and_scene_occupants_count_player_0(self) -> None:
        """玩家 0 排除出名册后，同场景人数与 place_10~place_13 仍计入玩家 0，任一干员离开即令 place_11 失效"""
        office = ["中枢", "博士办公室"]
        other = ["医疗", "门诊室"]
        office_path = map_handle.get_map_system_path_str_for_list(office)

        activity.set_position(0, office)
        activity.set_position(1, other)
        activity.set_position(2, other)
        self.assertEqual(scene_state.occupants(office_path), (0,))
        self.assertTrue(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_ONLY_ONE, 0
            )
        )
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_ONE, 0
            )
        )
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_ONLY_TWO, 0
            )
        )
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_TWO, 0
            )
        )

        activity.set_position(1, office)
        self.assertEqual(scene_state.occupants(office_path), (0, 1))
        self.assertTrue(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_ONLY_TWO, 0
            )
        )
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_TWO, 0
            )
        )

        activity.set_position(2, office)
        self.assertEqual(scene_state.occupants(office_path), (0, 1, 2))
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_ONLY_TWO, 0
            )
        )
        self.assertTrue(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_TWO, 0
            )
        )

        activity.set_position(2, other)
        self.assertEqual(scene_state.occupants(office_path), (0, 1))
        self.assertFalse(
            handle_premise.handle_premise(
                constant_promise.Premise.SCENE_OVER_TWO, 0
            )
        )

    def test_audited_callers_with_player_excluded_from_roster(self) -> None:
        """内核名单、食堂备餐、时停状态、A3 缺失角色前提与多人召集在 0 不入册下保持语义正确"""
        projected = actions.state_from_cache()
        self.assertEqual(sorted(projected.characters), ["0", "1", "2"])
        self.assertEqual(roster.active_sorted(projected), (1, 2))

        cooking.init_food_shop_data(new_day_flag=True)
        total_dishes = sum(len(foods) for foods in kitchen.shelves().values())
        self.assertEqual(total_dishes, roster.count() * 3)

        now = datetime.datetime(2020, 12, 22, 10, 0)
        change = game_type.CharacterStatusChange()
        settle_default.handle_time_stop_on(0, 5, change, now)
        for cid in (0, 1, 2):
            self.assertEqual(flags.get(cid, "unconscious_h"), 3)
        settle_default.handle_time_stop_off(0, 5, change, now)
        for cid in (0, 1, 2):
            self.assertEqual(flags.get(cid, "unconscious_h"), 0)

        self.assertEqual(
            handle_premise.handle_comprehensive_value_premise(
                0, ["A3|99999", "A|0", "GE", "0"]
            ),
            0,
        )

        self.assertTrue(follow_service.summon(1, 1))
        self.assertTrue(follow_service.summon(2, 1))
        self.assertEqual(flags.get(1, "is_follow"), 4)
        self.assertEqual(flags.get(2, "is_follow"), 4)
        self.assertFalse(roster.has(0))
        ask_group_sex_cfg = next(
            cfg
            for cfg in game_config.config_instruct.values()
            if cfg.instruct_id == constant.Instruct.ASK_GROUP_SEX
        )
        self.assertIn(
            "SCENE_OVER_TWO", ask_group_sex_cfg.premise_set.split("|")
        )
