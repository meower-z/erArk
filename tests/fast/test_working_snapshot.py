"""
工作集统一增量暂态快照（working.snapshot）与内核 sync_snapshot 契约测试
======================================================================
- 洁净缓冲区 O(1) 原样返回底层 GameState，完整保留 TrackedGameState 细粒度读槽。
- 脏缓冲区缓存快照在未继续写入时 O(1) 复用同一对象，每批变更仅触发一次派生索引增量更新。
- roster.active_sorted、scene_state.occupants/rooms_with 与 materialize_live_game
  统一读取 working.snapshot() 并经 core.sync_snapshot 同步所有已载入 @core.on_commit 维护器。
- 覆盖离场再入、先写后离、离场后遗忘、replay 遗忘及自定义 @core.on_commit 维护器。
"""

import os
from collections.abc import Mapping
from typing import cast
from unittest import mock

from Script.Kernel import core, read_views, triggers
from Script.Modules.domains import activity, roster, scene_state
from Script.Modules.gameplay_resolution import working
from plugins.game_state_invariant_check.context_views import (
    materialize_live_game,
)
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game

ROOM_A = ("中枢", "走廊")
ROOM_A_PATH = os.sep.join(ROOM_A)
ROOM_B = ("中枢", "博士房间")
ROOM_B_PATH = os.sep.join(ROOM_B)
ROOM_C = ("医疗", "门诊室")
ROOM_C_PATH = os.sep.join(ROOM_C)


def _noop_fold(old: core.JSON, _op: str, _operand: core.JSON) -> core.JSON:
    return old


class WorkingSnapshotFastTest(FastTestCase):
    """验证洁净快速路径、脏缓存复用、三处视图统一及离场/重放边界"""

    def setUp(self) -> None:
        """初始化博士与三名在编干员用于房间与名册快照测试"""
        super().setUp()
        self.world.chara(0, "博士", position=list(ROOM_A))
        self.world.chara(1, "干员甲", position=list(ROOM_B))
        self.world.chara(2, "干员乙", position=list(ROOM_A))
        self.world.chara(3, "干员丙", position=list(ROOM_B))

    def test_clean_fast_path_preserves_identity_and_tracked_read_slots(
        self,
    ) -> None:
        """洁净缓冲区原样返回底层状态对象，不破坏 TrackedGameState 细粒度读追踪"""
        base = core.state()
        self.assertIs(working.snapshot(), base)
        self.assertIs(materialize_live_game(), base)

        with working.based_on(base) as buf:
            self.assertIs(buf.snapshot(), base)
            self.assertIs(working.snapshot(), base)

        with mock.patch.dict(working._keys):
            noop_key = "test.working_snapshot.noop"
            working.register(noop_key, 0, _noop_fold)
            with working.based_on(base) as buf:
                working.change("1", noop_key, "noop", 0)
                self.assertIn(("1", noop_key), buf.pending)
                self.assertFalse(buf.pending[("1", noop_key)].written)
                self.assertIs(buf.snapshot(), base)

        roster_spec = triggers.EventSpec("test.snap.roster", "global")
        roster_val, roster_reads = triggers.eval_check(
            roster_spec,
            None,
            base,
            lambda _n, _a: roster.active_sorted(),
            core._swap_read_view,
        )
        self.assertEqual(roster_val, (1, 2, 3))
        self.assertIn(("i", roster.ACTIVE_INDEX), roster_reads)
        self.assertNotIn(read_views.UNTRACKED, roster_reads)

        room_spec = triggers.EventSpec("test.snap.room", "global")
        room_val, room_reads = triggers.eval_check(
            room_spec,
            None,
            base,
            lambda _n, _a: scene_state.occupants(ROOM_B_PATH),
            core._swap_read_view,
        )
        self.assertEqual(room_val, (1, 3))
        self.assertIn(("is", scene_state.BY_ROOM, ROOM_B_PATH), room_reads)
        self.assertNotIn(read_views.UNTRACKED, room_reads)

    def test_cached_dirty_fast_path_and_unified_views(self) -> None:
        """脏快照在未继续写入时 O(1) 复用，每批变更仅触发一次房间索引增量同步"""
        base = core.state()
        with (
            mock.patch.object(
                scene_state,
                "_apply_room_delta",
                wraps=scene_state._apply_room_delta,
            ) as delta_spy,
            working.based_on(base) as buf,
        ):
            activity.set_position(2, ROOM_B)
            snap1 = working.snapshot()
            self.assertIsNot(snap1, base)
            self.assertIs(working.snapshot(), snap1)
            self.assertIs(buf.snapshot(), snap1)
            self.assertIs(materialize_live_game(), snap1)
            self.assertEqual(roster.active_sorted(), (1, 2, 3))
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1, 2, 3))
            self.assertEqual(scene_state.occupants(ROOM_A_PATH), (0,))
            self.assertEqual(scene_state.rooms_with(2), (ROOM_B_PATH,))
            self.assertEqual(delta_spy.call_count, 1)

            roster.remove(3)
            snap2 = working.snapshot()
            self.assertIsNot(snap2, snap1)
            self.assertIs(working.snapshot(), snap2)
            self.assertIs(materialize_live_game(), snap2)
            self.assertEqual(roster.active_sorted(), (1, 2))
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1, 2))
            self.assertEqual(scene_state.rooms_with(3), ())
            self.assertEqual(delta_spy.call_count, 2)

    def test_remove_edit_offstage_then_readd_with_and_without_intermediate_snap(
        self,
    ) -> None:
        """同缓冲区内先移出、再改离场数据、再重新加入（有无中间快照）均正确搬回并同步索引"""
        base = core.state()
        for take_intermediate in (True, False):
            with (
                self.subTest(take_intermediate=take_intermediate),
                working.based_on(base),
            ):
                roster.remove(3)
                if take_intermediate:
                    self.assertEqual(roster.active_sorted(), (1, 2))
                    self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1,))
                activity.set_position(3, ROOM_C)
                if take_intermediate:
                    self.assertEqual(scene_state.occupants(ROOM_C_PATH), ())
                roster.add(3)
                snap = working.snapshot()
                self.assertIn("3", snap.characters)
                self.assertEqual(roster.active_sorted(), (1, 2, 3))
                self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1,))
                self.assertEqual(scene_state.occupants(ROOM_C_PATH), (3,))
                self.assertEqual(scene_state.rooms_with(3), (ROOM_C_PATH,))
                off = snap.data.get(working.OFFSTAGE)
                if isinstance(off, Mapping):
                    self.assertNotIn("3", off)

    def test_write_then_remove_parks_data_and_forget_evicts_it(self) -> None:
        """先写再离场将写入停放至 offstage；离场快照后再 forget 将停放数据从快照剔除"""
        base = core.state()
        with working.based_on(base):
            activity.set_position(3, ROOM_C)
            roster.remove(3)
            snap1 = working.snapshot()
            self.assertNotIn("3", snap1.characters)
            self.assertEqual(scene_state.occupants(ROOM_B_PATH), (1,))
            self.assertEqual(scene_state.occupants(ROOM_C_PATH), ())
            off1 = cast(
                Mapping[str, Mapping[str, core.JSON]],
                snap1.data[working.OFFSTAGE],
            )
            self.assertEqual(off1["3"][activity.POSITION], ROOM_C)

            working.forget(3)
            snap2 = working.snapshot()
            self.assertIsNot(snap2, snap1)
            off2 = cast(Mapping[str, core.JSON], snap2.data[working.OFFSTAGE])
            self.assertNotIn("3", off2)
            self.assertIs(working.snapshot(), snap2)

    def test_replay_with_forget_advances_cached_snapshot(self) -> None:
        """working.replay 追加 forgotten 后下一次 snapshot 立即感知并驱逐对应离场条目"""
        base = core.state()
        with working.based_on(base):
            roster.remove(3)
            snap1 = working.snapshot()
            off1 = cast(Mapping[str, core.JSON], snap1.data[working.OFFSTAGE])
            self.assertIn("3", off1)

            working.replay(({"forget": "3"},))
            snap2 = working.snapshot()
            self.assertIsNot(snap2, snap1)
            off2 = cast(Mapping[str, core.JSON], snap2.data[working.OFFSTAGE])
            self.assertNotIn("3", off2)

    def test_new_char_action_and_readd_preserves_base_action(self) -> None:
        """新增角色使用与内核 AddCharacter 一致的已结束闲置行动；移出后再加保留基准行动"""
        base = core.state()
        orig_action = base.characters["3"].action
        with working.based_on(base):
            working.add_character("99")
            snap_new = working.snapshot()
            new_act = snap_new.characters["99"].action
            self.assertEqual(new_act.action_id, core.idle.name)
            self.assertIs(new_act.status, core.ActionStatus.FINISHED)
            self.assertTrue(new_act.end_settled)

            roster.remove(3)
            self.assertNotIn("3", working.snapshot().characters)
            roster.add(3)
            snap_readded = working.snapshot()
            self.assertEqual(snap_readded.characters["3"].action, orig_action)

    def test_reverted_absent_put_matches_effects_and_forget_readd_preserves_data(
        self,
    ) -> None:
        """缺键写回默认值不残留于快照或离场表；遗忘与再加入交叉快照不丢失数据"""
        base = core.state()
        with mock.patch.dict(working._keys):
            tmp_key = "test.working_snapshot.reverted_put"
            working.register(tmp_key, "def")
            with working.based_on(base):
                working.put("1", tmp_key, "changed")
                self.assertEqual(
                    working.snapshot().characters["1"].data.get(tmp_key),
                    "changed",
                )
                working.put("1", tmp_key, "def")
                self.assertNotIn(
                    tmp_key, working.snapshot().characters["1"].data
                )

                working.put("99", tmp_key, "off_changed")
                _ = working.snapshot()
                working.put("99", tmp_key, "def")
                off_after = working.snapshot().data.get(working.OFFSTAGE)
                if isinstance(off_after, Mapping):
                    rec = off_after.get("99")
                    if isinstance(rec, Mapping):
                        self.assertNotIn(tmp_key, rec)

        with working.based_on(base):
            activity.set_position(3, ROOM_C)
            working.forget(3)
            roster.remove(3)
            _ = working.snapshot()
            roster.add(3)
            snap_active = working.snapshot()
            self.assertEqual(
                snap_active.characters["3"].data.get(activity.POSITION), ROOM_C
            )

        with working.based_on(base) as prep:
            roster.remove(3)
            offstage_base = core.preview(base, prep.effects())
        with working.based_on(offstage_base):
            working.forget(3)
            _ = working.snapshot()
            roster.add(3)
            snap_unparked = working.snapshot()
            self.assertEqual(
                snap_unparked.characters["3"].data.get(activity.POSITION),
                ROOM_B,
            )


class CustomOnCommitSnapshotSyncTest(KernelTestCase):
    """验证自定义 @core.on_commit 维护器自动在暂态 working.snapshot() 中保持同步"""

    def test_custom_on_commit_maintainer_runs_inside_working_snapshot(
        self,
    ) -> None:
        """任意已载入 @core.on_commit 派生索引维护器在 working.snapshot() 与 commit 下行为一致"""
        self.enterContext(mock.patch.dict(working._keys))
        toy = Toy()
        score_key = toy.name("score")
        index_key = toy.name("score_sum")
        working.register(score_key, 0)
        calls: list[frozenset[str]] = []

        @toy.on_commit(char_keys=(score_key,), roster=True)
        def maintain_score_sum(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            calls.append(
                delta.char_keys.get(score_key, frozenset())
                | delta.roster_touched
            )
            total = sum(
                val
                for ch in after.characters.values()
                if isinstance((val := ch.data.get(score_key)), int)
            )
            return core.with_index(after, index_key, total)

        core.load((working, toy.module))
        base = game(0, {"1": 10, "2": 10}, {"1": {score_key: 3}})
        base = core.with_index(base, index_key, 3)
        core.reset_state(base)

        with working.based_on(base) as buf:
            working.put("1", score_key, 10)
            working.put("2", score_key, 5)
            snap1 = working.snapshot()
            self.assertEqual(core.index_value(snap1, index_key), 15)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0], frozenset({"1", "2"}))
            self.assertIs(working.snapshot(), snap1)
            self.assertEqual(len(calls), 1)

            working.remove_character("2")
            snap2 = working.snapshot()
            self.assertEqual(core.index_value(snap2, index_key), 10)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], frozenset({"2"}))

            committed = core.preview(base, buf.effects())
            self.assertEqual(core.index_value(committed, index_key), 10)
