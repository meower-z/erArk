# -*- coding: UTF-8 -*-
"""
异常位的短路求值逐项对照完整定义的测试
======================================
异常位1~7只对干员成立：玩家全裸且时停时，位1~7仍全部正常，unnormal 不成立。
handle_normal_3~6 为了现算便宜先查便宜的条件，判定结果必须等于 tests/unnormal_bits.py 的完整定义。
干员从全部正常的状态出发，每次只加上一个异常条件（或一个看似异常、实际正常的条件），
位3~6的短路判定与完整定义都要等于这一项预期的异常位；normal_all 与 unnormal 也要与逐位判定一致。
条件之间的随机组合在慢速层的同名测试里。
"""

import datetime

from Script.Config import game_config
from Script.Core import constant, num
from Script.Design import handle_premise as HP
from Script.Modules.domains import (
    action_info,
    flags,
    modes,
    relations,
    wardrobe,
)
from Script.Modules.domains import physical_exam as exam
from tests.chara_activity import behave
from tests.fast.base import FastTestCase
from tests.unnormal_bits import FULL
from tests.world import STANDARD_OUTFIT
from tests import kernel_data

ALL_BITS = [
    HP.handle_normal_1,
    HP.handle_normal_2,
    HP.handle_normal_3,
    HP.handle_normal_4,
    HP.handle_normal_5,
    HP.handle_normal_6,
    HP.handle_normal_7,
]
""" 异常位1~7的判定 """

NORMAL = {
    "sleeping": False,
    "hour": 8,
    "unconscious_h": 0,
    "is_follow": 0,
    "assistant": False,
    "health_check_today": 0,
    "waiting": False,
    "sleep": 0,
    "drunk": 0,
    "time_stop": False,
    "outfit": STANDARD_OUTFIT,
}
""" 干员全部正常的状态：醒着、8点、没有无意识状态与特殊职务、没排体检、清醒、穿着默认服装 """

CASES = [
    ("全部正常", {}, set()),
    ("助理", {"assistant": True}, {3}),
    ("跟随", {"is_follow": 1}, {3}),
    ("立刻需要体检", {"health_check_today": 3}, {3}),
    ("等待体检", {"waiting": True}, {3}),
    ("上午体检且在上午", {"health_check_today": 1, "hour": 10}, {3}),
    ("上午体检但在下午", {"health_check_today": 1, "hour": 15}, set()),
    ("全裸", {"outfit": {}}, {4}),
    ("只戴项圈和戒指", {"outfit": {3: [352], 7: [751]}}, {4}),
    ("只穿鞋", {"outfit": {11: [1101]}}, {4}),
    ("只穿内裤", {"outfit": {9: [951]}}, set()),
    ("平然", {"unconscious_h": 4}, {5}),
    ("睡觉且半梦半醒", {"sleeping": True, "sleep": 30}, {5}),
    ("睡眠无意识且半梦半醒", {"unconscious_h": 1}, {5}),
    ("醉酒", {"drunk": 80}, {5}),
    ("微醺", {"drunk": 50}, set()),
    ("醉酒值为负", {"drunk": -10}, set()),
    ("时停", {"time_stop": True}, {6}),
    ("时停无意识", {"unconscious_h": 3}, {6}),
    ("空气", {"unconscious_h": 5}, {6}),
    ("睡觉且浅睡", {"sleeping": True, "sleep": 31}, {6}),
    ("睡眠无意识且熟睡", {"unconscious_h": 1, "sleep": 61}, {6}),
    ("醒着但睡眠值满", {"sleep": 100}, set()),
    ("烂醉", {"drunk": 81}, {6}),
]
""" 逐项对照的状态：名字、相对 NORMAL 改动的项、位3~6里预期异常的位 """


class UnnormalBitsSameMeaningTest(FastTestCase):
    """玩家的位1~7恒为正常；干员每个异常条件下位3~6的短路判定与完整定义相同"""

    def test_player_bits_always_normal(self) -> None:
        """玩家的位1~7恒为正常，unnormal 恒不成立"""
        player = self.world.chara(0, "博士")
        kernel_data.put(
            wardrobe.set,
            player.cid,
            "cloth_wear",
            {
                clothing_type: []
                for clothing_type in game_config.config_clothing_type
            },
        )
        kernel_data.set_world(modes.set_time_stop, True)
        self.assertEqual([f(0) for f in ALL_BITS], [1] * 7)
        self.assertEqual(HP.handle_unnormal(0), 0)

    def test_each_condition_matches_full_definition(self) -> None:
        """每个异常条件下位3~6的短路判定与完整定义都等于预期，normal_all 与 unnormal 与逐位判定一致"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        for name, changes, expected in CASES:
            self.put_state({**NORMAL, **changes})
            per_bit_normal = [bool(f(1)) for f in ALL_BITS]
            short = {bit for bit in FULL if not per_bit_normal[bit - 1]}
            full = {bit for bit, full_bit in FULL.items() if full_bit(1)}
            self.assertEqual(short, expected, f"{name}：短路判定")
            self.assertEqual(full, expected, f"{name}：完整定义")
            self.assertEqual(
                bool(HP.handle_normal_all(1)), all(per_bit_normal), name
            )
            self.assertEqual(
                bool(HP.handle_unnormal(1)), not all(per_bit_normal), name
            )

    def put_state(self, state: dict) -> None:
        """
        把干员（角色1）的异常位相关数据整组写成 state，写法同 NORMAL
        Keyword arguments:
        state -- 项名到值
        Return arguments:
        无
        """
        behavior = (
            constant.Behavior.SLEEP
            if state["sleeping"]
            else constant.Behavior.WAIT
        )
        worn = {
            clothing_type: list(state["outfit"].get(clothing_type, []))
            for clothing_type in game_config.config_clothing_type
        }
        with kernel_data.writing():
            behave(
                1,
                behavior,
                start_time=datetime.datetime(2020, 12, 22, state["hour"]),
            )
            flags.set(
                1,
                unconscious_h=state["unconscious_h"],
                is_follow=state["is_follow"],
            )
            relations.assistant_character_id.set(0, int(state["assistant"]))
            action_info.set(
                1, "health_check_today", state["health_check_today"]
            )
            (exam.add if state["waiting"] else exam.discard)(exam.WAITING, 1)
            kernel_data.set_needs(
                1,
                sleep=num.from_int(state["sleep"]),
                drunk=num.from_int(state["drunk"]),
            )
            modes.set_time_stop(state["time_stop"])
            wardrobe.set(1, "cloth_wear", worn)
