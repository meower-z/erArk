"""测试 interacting_character_end_info 修复、只读视角快照缓存与配置前提预排序。"""

import datetime
import random
import unittest

from Script.Core import constant
from Script.Design import handle_npc_ai
from Script.Modules.domains import action_info, flags
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase

ROOM = ["中枢", "博士房间"]


class InteractingEndInfoFixTest(FastTestCase):
    """验证 interacting_character_end_info 时间比较修回原意后的空闲角色筛选语义。"""

    def setUp(self) -> None:
        """在同房间建立博士与四名干员，并将博士设为 H 中以隔离干员间筛选。"""
        super().setUp()
        from Script.Design import game_time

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


if __name__ == "__main__":
    unittest.main()
