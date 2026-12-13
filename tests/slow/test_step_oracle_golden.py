# -*- coding: UTF-8 -*-
"""
多角色与饥饿进食场景的每步黄金轨迹一致性慢速测试
================================================
基于 FullWorld 自包含构建确定性测试局，校验常规 60 分钟 REST（normal_rest_n12）、
强制 1 分钟高频步进（forced_1min_n12）、24 小时 NPC 饥饿增长与食堂进食
（npc_hunger_24h_n6）及玩家食物背包进食（player_eat_n6）与已提交黄金轨迹在每一步
时钟、子步、原因、语义状态摘要、RNG 摘要及通知上零分歧。
"""

from __future__ import annotations

from pathlib import Path

from tests.slow.base import SlowTestCase
from tests.step_oracle import (
    SCENARIO_SPECS,
    compare_traces,
    read_trace,
    run_scenario,
)
from tests.world import ROOT, SEED

SNAPSHOT_DIR = Path(ROOT) / "tests" / "snapshots"
""" 黄金轨迹快照目录 """

NORMAL_GOLDEN = SNAPSHOT_DIR / SCENARIO_SPECS["normal_rest_n12"].snapshot_name
""" 常规 12 干员 60 分钟 REST 黄金轨迹 """

FORCED_1M_GOLDEN = (
    SNAPSHOT_DIR / SCENARIO_SPECS["forced_1min_n12"].snapshot_name
)
""" 强制 1 分钟步进 12 干员 60 分钟 REST 黄金轨迹 """

NPC_HUNGER_24H_GOLDEN = (
    SNAPSHOT_DIR / SCENARIO_SPECS["npc_hunger_24h_n6"].snapshot_name
)
""" 6 干员 24 小时饥饿增长与食堂进食黄金轨迹 """

PLAYER_EAT_GOLDEN = SNAPSHOT_DIR / SCENARIO_SPECS["player_eat_n6"].snapshot_name
""" 6 干员玩家经由食物背包面板进食与后续饥饿增长黄金轨迹 """


class StepOracleGoldenParityTest(SlowTestCase):
    """验证 FullWorld 全部内置黄金场景与已提交轨迹的逐提交严格一致"""

    def test_normal_rest_n12_matches_golden(self) -> None:
        """normal_rest_n12 推进 +60 分钟且与黄金轨迹零分歧"""
        golden = read_trace(NORMAL_GOLDEN)
        self.assertGreater(len(golden), 0)
        actual = run_scenario(self.world, "normal_rest_n12", seed=SEED)
        self.assertGreater(len(actual), 0)
        mismatch = compare_traces(golden, actual)
        self.assertIsNone(
            mismatch,
            None if mismatch is None else mismatch.detail,
        )

    def test_forced_1min_n12_matches_golden(self) -> None:
        """forced_1min_n12 产生更多步骤、推进 +60 分钟且与黄金轨迹零分歧"""
        normal_golden = read_trace(NORMAL_GOLDEN)
        golden = read_trace(FORCED_1M_GOLDEN)
        self.assertGreater(len(golden), len(normal_golden))
        actual = run_scenario(self.world, "forced_1min_n12", seed=SEED)
        self.assertGreater(len(actual), len(normal_golden))
        mismatch = compare_traces(golden, actual)
        self.assertIsNone(
            mismatch,
            None if mismatch is None else mismatch.detail,
        )

    def test_npc_hunger_24h_n6_matches_golden(self) -> None:
        """npc_hunger_24h_n6 跨越午夜、触发 NPC 买饭与进食且与黄金轨迹零分歧"""
        golden = read_trace(NPC_HUNGER_24H_GOLDEN)
        self.assertGreater(len(golden), 0)
        actual = run_scenario(self.world, "npc_hunger_24h_n6", seed=SEED)
        self.assertGreater(len(actual), 0)
        self.assertLess(actual[0].clock // 1440, actual[-1].clock // 1440)
        self.assertTrue(
            any(
                rec.cause.startswith("action_start:")
                and rec.cause.endswith(":gameplay_resolution.buy_food")
                for rec in actual
            )
        )
        self.assertTrue(
            any(
                rec.cause.startswith("action_start:")
                and rec.cause.endswith(":gameplay_resolution.eat_bag_food")
                for rec in actual
            )
        )
        mismatch = compare_traces(golden, actual)
        self.assertIsNone(
            mismatch,
            None if mismatch is None else mismatch.detail,
        )

    def test_player_eat_n6_matches_golden(self) -> None:
        """player_eat_n6 走真实食物背包进食路径与后续饥饿增长且与黄金轨迹零分歧"""
        golden = read_trace(PLAYER_EAT_GOLDEN)
        self.assertGreater(len(golden), 0)
        actual = run_scenario(self.world, "player_eat_n6", seed=SEED)
        self.assertGreater(len(actual), 0)
        self.assertTrue(
            any(
                rec.cause == "action_start:0:gameplay_resolution.eat_food"
                for rec in actual
            )
        )
        self.assertTrue(
            any(
                rec.cause == "action_end:0:gameplay_resolution.eat_food"
                for rec in actual
            )
        )
        mismatch = compare_traces(golden, actual)
        self.assertIsNone(
            mismatch,
            None if mismatch is None else mismatch.detail,
        )
