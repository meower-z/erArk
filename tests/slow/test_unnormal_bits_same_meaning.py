# -*- coding: UTF-8 -*-
"""
异常位3~6的短路求值与完整定义一致的测试
=======================================
异常位1~7每次读取时现算。为了现算便宜，handle_normal_3~6 先查便宜的条件：
位3先看助理和跟随，只有排了体检或在等待名单上时才判体检行动链；
位4只查5/6/8/9类衣物（全裸必然大致全裸）；
位5、6先看unconscious_h与时停，只有睡觉或睡眠无意识时才算睡眠等级，只有醉酒值大于0时才算醉酒等级。
这些只改变求值顺序，判定结果必须等于各位的完整定义（各叶子前提的「或」，写在 tests/unnormal_bits.py 里）。
本测试随机生成角色状态，逐个对照完整定义与 handle_normal_3~6，两者必须处处相同；
快速层的同名测试逐项对照每个异常条件，本测试补上条件之间的随机组合；
再对照组合判定 normal_all 与 unnormal 是否等于逐位判定的「全部正常」与「任一异常」。
慢速层不许测试模块在顶部导入游戏模块，所以游戏模块在函数里导入。
"""

import datetime
import random

from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.slow.base import SmallWorldTestCase
from tests.unnormal_bits import FULL

SAMPLES = 4000
""" 随机状态的组数 """
SLEEP_POINTS = [0, 1, 29, 30, 31, 59, 60, 61, 80, 81, 100]
""" 睡眠值的取值，覆盖各睡眠等级的边界 """
DRUNK_POINTS = [
    -10,
    0,
    1,
    2,
    4,
    5,
    13,
    15,
    19,
    20,
    21,
    40,
    50,
    51,
    66,
    80,
    81,
    100,
    120,
    200,
    800,
]
""" 醉酒值的取值，覆盖各醉酒等级的边界 """


class UnnormalBitsSameMeaningTest(SmallWorldTestCase):
    """handle_normal_3~6 与完整定义处处相同，normal_all 与 unnormal 与逐位判定一致"""

    def setUp(self) -> None:
        """
        造博士与一名干员，准备每类衣物可选的衣服id
        Keyword arguments:
        无
        Return arguments:
        无
        """
        super().setUp()
        from Script.Config import game_config

        self.player = self.small_world.chara(0, "博士")
        self.operator = self.small_world.chara(1, "干员")
        self.rng = random.Random(20261021)
        self.cloth_by_type: dict[int, list[int]] = {}
        for cloth_id, cloth in game_config.config_clothing_tem.items():
            self.cloth_by_type.setdefault(cloth.clothing_type, []).append(
                cloth_id
            )

    def randomize(self) -> None:
        """
        随机生成一组会影响位1~7的状态；另有两个「仍算全裸」的特例：只戴项圈（3类352）、只戴戒指（7类751）
        Keyword arguments:
        无
        Return arguments:
        无
        """
        from Script.Config import game_config
        from Script.Core import constant, num
        from Script.Modules.domains import action_info, flags, modes
        from Script.Modules.domains import physical_exam as exam
        from Script.Modules.domains import relations, wardrobe

        rng, operator = self.rng, self.operator
        hour = rng.randrange(24)
        behave(
            operator.cid,
            rng.choice(
                [
                    constant.Behavior.SLEEP,
                    constant.Behavior.SHARE_BLANKLY,
                    constant.Behavior.WAIT,
                ]
            ),
            start_time=datetime.datetime(
                2020, 12, 22, hour, rng.choice([0, 30])
            ),
        )
        kernel_data.put(flags.set, operator.cid, unconscious_h=rng.randrange(8))
        kernel_data.put(
            flags.set,
            operator.cid,
            is_follow=rng.choice([1, 2, 3, 4]) if rng.random() < 0.15 else 0,
        )
        kernel_data.put(
            relations.assistant_character_id.set,
            self.player.cid,
            1 if rng.random() < 0.15 else 0,
        )
        kernel_data.put(
            action_info.set,
            operator.cid,
            "health_check_today",
            rng.randrange(4),
        )
        waiting = exam.add if rng.random() < 0.3 else exam.discard
        kernel_data.put(waiting, exam.WAITING, 1)
        kernel_data.set_needs(
            operator.cid, sleep=num.from_int(rng.choice(SLEEP_POINTS))
        )
        kernel_data.set_needs(
            operator.cid, drunk=num.from_int(rng.choice(DRUNK_POINTS))
        )
        for talent_id in range(350, 360):
            if talent_id in ca.talent(operator):
                ca.talent(operator)[talent_id] = 1 if rng.random() < 0.15 else 0
        kernel_data.set_world(modes.set_time_stop, rng.random() < 0.2)
        worn = wardrobe.clone_mutable_snapshot(operator.cid).cloth_wear
        for clothing_type in game_config.config_clothing_type:
            roll = rng.random()
            if roll < 0.45:
                worn[clothing_type] = []
            elif clothing_type == 3 and roll < 0.6:
                worn[clothing_type] = [352]
            elif clothing_type == 7 and roll < 0.6:
                worn[clothing_type] = [751]
            else:
                worn[clothing_type] = [
                    rng.choice(self.cloth_by_type[clothing_type])
                ]
        kernel_data.put(wardrobe.set, operator.cid, "cloth_wear", worn)

    def test_short_circuit_matches_full_definition(self) -> None:
        """随机状态下位3~6与完整定义相同，normal_all 与 unnormal 与逐位判定一致"""
        from Script.Design import handle_premise as HP
        from Script.Modules.domains import activity, flags

        all_bits = [
            HP.handle_normal_1,
            HP.handle_normal_2,
            HP.handle_normal_3,
            HP.handle_normal_4,
            HP.handle_normal_5,
            HP.handle_normal_6,
            HP.handle_normal_7,
        ]
        short_bits = {
            3: HP.handle_normal_3,
            4: HP.handle_normal_4,
            5: HP.handle_normal_5,
            6: HP.handle_normal_6,
        }
        mismatch: dict[int | str, list[tuple[object, ...]]] = {
            3: [],
            4: [],
            5: [],
            6: [],
            "normal_all": [],
            "unnormal": [],
        }
        abnormal_count = {3: 0, 4: 0, 5: 0, 6: 0}
        for n in range(SAMPLES):
            self.randomize()
            for bit in (3, 4, 5, 6):
                full = FULL[bit](1)
                short = not short_bits[bit](1)
                abnormal_count[bit] += full
                if full != short and len(mismatch[bit]) < 5:
                    op = self.operator
                    mismatch[bit].append(
                        (
                            n,
                            full,
                            short,
                            flags.get(op.cid, "unconscious_h"),
                            activity.behavior(op.cid).behavior_id,
                            kernel_data.needs_of(op.cid)["sleep"],
                            kernel_data.needs_of(op.cid)["drunk"],
                        )
                    )
            per_bit_normal = [bool(f(1)) for f in all_bits]
            if (
                bool(HP.handle_normal_all(1)) != all(per_bit_normal)
                and len(mismatch["normal_all"]) < 5
            ):
                mismatch["normal_all"].append((n, per_bit_normal))
            if (
                bool(HP.handle_unnormal(1)) != (not all(per_bit_normal))
                and len(mismatch["unnormal"]) < 5
            ):
                mismatch["unnormal"].append((n, per_bit_normal))
        for bit in (3, 4, 5, 6):
            self.assertEqual(mismatch[bit], [], f"位{bit}")
            self.assertTrue(
                0 < abnormal_count[bit] < SAMPLES,
                f"位{bit}异常 {abnormal_count[bit]} 组，随机状态没有同时覆盖正常与异常",
            )
        self.assertEqual(mismatch["normal_all"], [])
        self.assertEqual(mismatch["unnormal"], [])
