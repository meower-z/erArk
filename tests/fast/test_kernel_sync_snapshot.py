"""
内核统一快照同步入口（core.sync_snapshot）单元测试
==================================================
验证 core.sync_snapshot 解包追踪视图、仅运行已载入模块命中的 @core.on_commit 维护钩子、
同步更新 GameState.index，并在维护钩子篡改时钟时报错。
"""

from dataclasses import replace
from typing import cast

from Script.Kernel import core, read_track
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelSyncSnapshotTest(KernelTestCase):
    """验证 core.sync_snapshot 对已载入与未载入派生维护钩子的行为"""

    def test_sync_snapshot_runs_loaded_maintainers_and_unwraps_tracked_views(
        self,
    ) -> None:
        """已载入维护钩子按改动槽与名册增量运行，未载入模块不运行，追踪视图自动解包"""
        loaded_toy = Toy()
        unloaded_toy = Toy()
        score_key = loaded_toy.name("score")
        index_key = loaded_toy.name("score_sum")
        unloaded_hits: list[str] = []

        @loaded_toy.on_commit(char_keys=(score_key,), roster=True)
        def maintain_sum(
            _before: core.GameState,
            after: core.GameState,
            _delta: core.CommitDelta,
        ) -> core.GameState:
            total = sum(
                val
                for ch in after.characters.values()
                if isinstance((val := ch.data.get(score_key)), int)
            )
            return core.with_index(after, index_key, total)

        @unloaded_toy.on_commit(char_keys=(score_key,), roster=True)
        def never_run(
            _before: core.GameState,
            after: core.GameState,
            _delta: core.CommitDelta,
        ) -> core.GameState:
            unloaded_hits.append("hit")
            return after

        core.load((loaded_toy.module,))
        before = game(10, {"1": 20}, {"1": {score_key: 3}})
        after = core.with_value(before, "1", score_key, 8)
        reads: set[read_track.Slot] = set()
        tracked_before = cast(
            core.GameState, read_track.TrackedGameState(before, reads)
        )
        tracked_after = cast(
            core.GameState, read_track.TrackedGameState(after, reads)
        )

        synced = core.sync_snapshot(
            tracked_before, tracked_after, {("c", "1", score_key)}, set()
        )
        self.assertIs(type(synced), core.GameState)
        self.assertEqual(core.index_value(synced, index_key), 8)
        self.assertEqual(unloaded_hits, [])

        unrelated = core.with_value(synced, None, "other", 1)
        unchanged = core.sync_snapshot(
            synced, unrelated, {("g", "other")}, set()
        )
        self.assertIs(unchanged, unrelated)

    def test_sync_snapshot_rejects_clock_mutation_by_maintainer(self) -> None:
        """派生维护钩子在 sync_snapshot 中改动时钟时抛出 RuntimeError"""
        toy = Toy()
        flag_key = toy.name("flag")

        @toy.on_commit(global_keys=(flag_key,))
        def bad_maintainer(
            _before: core.GameState,
            after: core.GameState,
            _delta: core.CommitDelta,
        ) -> core.GameState:
            return replace(after, clock=after.clock + 1)

        core.load((toy.module,))
        before = game(5, {"1": 10})
        after = core.with_value(before, None, flag_key, True)
        with self.assertRaises(RuntimeError):
            core.sync_snapshot(before, after, {("g", flag_key)}, set())
