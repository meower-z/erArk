# -*- coding: UTF-8 -*-
"""
多角色 REST 场景的每步黄金轨迹一致性慢速测试
============================================
基于 FullWorld 自包含构建 12 名在编 NPC 分布于多房间的确定性测试局，
分别校验常规 60 分钟 REST（normal_rest_n12）与强制 NPC 1 分钟高频步进
（forced_1min_n12）与已提交黄金轨迹在每一步时钟、子步、原因、语义状态摘要、
RNG 摘要及通知上零分歧。
"""

from __future__ import annotations

from pathlib import Path

from tests.slow.base import SlowTestCase
from tests.step_oracle import (
    build_oracle_world,
    compare_traces,
    read_trace,
    run_rest_scenario,
)
from tests.world import ROOT, SEED

SNAPSHOT_DIR = Path(ROOT) / "tests" / "snapshots"
""" 黄金轨迹快照目录 """

NORMAL_GOLDEN = SNAPSHOT_DIR / "step_oracle_normal_n12.jsonl.gz"
""" 常规 12 干员 60 分钟 REST 黄金轨迹 """

FORCED_1M_GOLDEN = SNAPSHOT_DIR / "step_oracle_forced1m_n12.jsonl.gz"
""" 强制 1 分钟步进 12 干员 60 分钟 REST 黄金轨迹 """


class StepOracleGoldenParityTest(SlowTestCase):
    """验证 FullWorld 多角色 REST 场景与黄金轨迹的逐提交严格一致"""

    time_limit = 300
    first_bonus: tuple[str, ...] = ()

    def test_normal_rest_n12_matches_golden(self) -> None:
        """normal_rest_n12 推进 +60 分钟且与黄金轨迹零分歧"""
        golden = read_trace(NORMAL_GOLDEN)
        self.assertGreater(len(golden), 0)
        build_oracle_world(self.world, npc_count=12)
        actual = run_rest_scenario(
            self.world, minutes=60, forced_1min=False, seed=SEED
        )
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
        build_oracle_world(self.world, npc_count=12)
        actual = run_rest_scenario(
            self.world, minutes=60, forced_1min=True, seed=SEED
        )
        self.assertGreater(len(actual), len(normal_golden))
        mismatch = compare_traces(golden, actual)
        self.assertIsNone(
            mismatch,
            None if mismatch is None else mismatch.detail,
        )
