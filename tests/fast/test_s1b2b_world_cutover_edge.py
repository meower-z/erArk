"""
Slice S1b-2b 架构切换边界与审查回归测试
=======================================
覆盖 ReadOnlyWorldView、_PreviewWorld、索引与回滚边界、sync_derived_live 等审查回归场景。
"""

from Script.Kernel import (
    _world_preview,
    _world_undo,
    core,
    read_track,
    schema as kschema,
    state as kstate,
)
from Script.Modules.domains import activity, scene_state
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class KernelWorldPreviewAndUndoEdgeTest(KernelTestCase):
    """覆盖 I03、I04、I18、I19、I20、I21、I23、I25 等内核与索引边界"""

    def test_readonly_snapshot_marks_untracked(self) -> None:
        """ReadOnlyWorldView.snapshot() 必须向读追踪集合写入 UNTRACKED（I03）"""
        w = core.World(kschema.Schema())
        w.add_character("0")
        reads: set[read_track.Slot] = set()
        snap = w.read_only_view(reads=reads).snapshot()
        self.assertIn(read_track.UNTRACKED, reads)
        self.assertIn("0", snap.characters)

    def test_preview_world_contract_struct_slots_and_derived_filter(
        self,
    ) -> None:
        """_PreviewWorld 满足完整 World 契约、精确结构体槽位并排除 derived 表（I04/I18）"""
        reg = kschema.Schema()
        reg.declare_struct(
            "c.st",
            "character",
            {"a": kschema.Int(0), "b": kschema.Int(5)},
            default={},
        )
        reg.declare_family("c.fam", "character", kschema.Int(0), default={})
        reg.declare_bag("g.bag", "global", default={})
        reg.declare_scalar("c.drv", "character", kschema.Int(0), derived=True)
        reg.declare_scalar("g.drv", "global", kschema.Int(0), derived=True)
        reg.declare_scalar("g.sc", "global", kschema.Int(0))

        before = game(0, {"0": 0}, {"0": {"c.st": {"a": 1, "b": 5}}})
        after = game(0, {"0": 0}, {"0": {"c.st": {"a": 2, "b": 5}}})
        pw = _world_preview._PreviewWorld(reg, after)
        self.assertEqual((pw.schema, pw.epoch, pw.sub), (reg, 0, 0))
        for bad in (
            lambda: pw.get_table("missing", "c.st"),
            lambda: pw.get_struct_field("missing", "c.st", "a"),
            lambda: pw.set_table("missing", "c.st", {}),
            lambda: pw.delete_table("missing", "c.st"),
        ):
            with self.assertRaises(KeyError):
                bad()

        pw.delete_table("0", "c.st")
        self.assertFalse(pw.has_table("0", "c.st"))
        pw.set_struct_field("0", "c.st", "a", 7)
        self.assertEqual(
            pw.get_table("0", "c.st"), kstate.frozen_data({"a": 7})
        )
        pw.delete_struct_field("0", "c.st", "a")
        self.assertEqual(pw.get_table("0", "c.st"), kstate.EMPTY_DATA)

        pw.set_family("0", "c.fam", {"k": 1})
        pw.set_family_entry("0", "c.fam", "m", 2)
        pw.delete_family_entry("0", "c.fam", "k")
        pw.set_bag(None, "g.bag", {"z": 9})
        self.assertEqual(
            (pw.get_family("0", "c.fam"), pw.get_bag(None, "g.bag")),
            (kstate.frozen_data({"m": 2}), kstate.frozen_data({"z": 9})),
        )

        row0 = pw.row_of("0")
        a_slot = pw.layout.character.column_index[("c.st", "a")]
        g_slot = pw.layout.global_.column_index[("g.sc", None)]
        pw.set_col(row0, a_slot, 11)
        pw.set_global_col(g_slot, 42)
        self.assertEqual(
            (
                pw.get_col(row0, a_slot),
                pw.get_global_col(g_slot),
                pw.read_only_view().get_col(row0, a_slot),
            ),
            (11, 42, 11),
        )
        self.assertIn("c.st", pw.character_data("0"))
        pw.set_table("0", "c.drv", 99)
        pw.set_table(None, "g.drv", 88)
        mat = pw.materialize(None)
        self.assertNotIn("c.drv", mat.characters["0"].data)
        self.assertNotIn("g.drv", mat.data)

        seen_feeds: list[tuple[tuple[int, int, int], ...]] = []
        tbl = core.WorldCommitTable()

        def listener(
            _w: core.World,
            feed: tuple[tuple[int, int, int], ...],
            _r: frozenset[str],
            _c: core.CommitCause,
        ) -> None:
            seen_feeds.append(feed)

        tbl.add(listener, tables=("c.st",))
        tbl.load((listener.__module__,))
        _world_preview.sync_preview_fast(
            reg, tbl, before, after, {("c", "0", "c.st")}, set(), "direct"
        )
        self.assertEqual(seen_feeds, [((1, 0, a_slot),)])

    def test_restore_dirty_and_ensure_world_preserve_index(self) -> None:
        """restore_dirty 回退分支恢复 _index_written 且 ensure_world 保留待回流索引（I19/I20）"""
        reg = kschema.Schema()
        reg.declare_scalar("c.a", "character", kschema.Int(0))
        w = core.World(reg)
        w.add_character("0")
        w._clear_dirty()
        prev_state = core.with_index(w.to_game_state(), "idx.k", 123)
        snap = _world_undo.snapshot_dirty(w)
        mark = w.journal.mark()
        w.set_index("idx.k", 999)
        ep = w.bump_epoch()
        w.journal.rollback_to(mark, w)
        _world_undo.restore_dirty(w, snap, feed_replayed=False)
        self.assertFalse(w._index_written)
        self.assertEqual(
            w.incremental_snapshot(prev_state, ep).index["idx.k"], 123
        )

        rt = core.WorldRuntime(reg, core.WorldCommitTable())
        s0 = game(0, {"0": 0}, {"0": {"c.a": 1}})
        w1 = rt.ensure_world(s0)
        w1.set_index("my.idx", {"x": 1})
        reg.declare_scalar("c.b", "character", kschema.Int(0))
        w2 = rt.ensure_world(s0)
        self.assertIsNot(w2, w1)
        self.assertEqual(w2.get_index("my.idx"), kstate.frozen_data({"x": 1}))
        self.assertTrue(w2._index_written)
        self.assertIn(("i", "my.idx"), w2._dirty_index_slots)

    def test_rule_and_on_commit_index_updates_sync_to_world(self) -> None:
        """@core.rule 与 @core.on_commit 对 GameState.index 的更新均同步进 World._index（I21）"""
        toy = Toy()
        key = toy.name("val")

        @toy.rule("val")
        def _apply(g: core.GameState, ch: core.Change) -> core.GameState:
            return core.with_index(
                core.with_value(g, ch.who, ch.key, ch.operand),
                "rule.idx",
                ch.operand,
            )

        @toy.on_commit(char_keys=(key,))
        def _maintain(
            _b: core.GameState, g: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            return core.with_index(g, "commit.idx", core.value(g, "1", key))

        @core.on_world_commit(tables=(key,))
        @toy.own
        def _world_obs(
            w: core.World,
            _f: tuple[tuple[int, int, int], ...],
            _r: frozenset[str],
            _c: core.CommitCause,
        ) -> None:
            w.set_index("world.saw", w.get_index("rule.idx"))

        @toy.action("SetVal")
        def set_val(_act: core.Action) -> core.Effects:
            return (core.Change("1", key, "set", 77),)

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(set_val, who, 1))
        )
        core.load((toy.module,))
        core.reset_state(game(0, {"1": 0}, {"1": {}}))
        core.step()
        self.assertEqual(
            (
                core.world().get_index("rule.idx"),
                core.world().get_index("commit.idx"),
                core.world().get_index("world.saw"),
                core.state().index.get("rule.idx"),
                core.state().index.get("commit.idx"),
            ),
            (77, 77, 77, 77, 77),
        )

        before = core.state()
        after = core.with_index(before, "scan.idx", 55)
        synced = core._world_rt.sync_world_preview(
            before, after, {("c", "1", key)}, set(), True, "direct"
        )
        self.assertEqual(synced.index.get("scan.idx"), 55)

    def test_scene_state_leading_zero_and_sync_derived_live(self) -> None:
        """拒绝前导零键（I23），sync_derived_live 回滚重置、异常保序、名册去重（I25）"""
        w0 = core.World(kschema.default_schema())
        for key in ("0", "1", "00", "01"):
            w0.add_character(key)
            w0.set_table(key, activity.POSITION, ("A", "B"))
        self.assertEqual(
            set(scene_state._build_room_indices(w0)[1].keys()),
            {"0", "1"},
        )

        reg = kschema.Schema()
        reg.declare_scalar("c.pos", "character", kschema.Int(0))
        tbl = core.WorldCommitTable()
        calls: list[tuple[int, frozenset[str]]] = []
        fail_next = [False]

        def listener(
            w: core.World,
            feed: tuple[tuple[int, int, int], ...],
            roster: frozenset[str],
            _c: core.CommitCause,
        ) -> None:
            if fail_next[0]:
                raise RuntimeError("listener boom")
            calls.append((len(feed), roster))
            w.set_index("pos.idx", w.get_table("0", "c.pos"))

        tbl.add(listener, tables=("c.pos",), roster=True)
        tbl.load((listener.__module__,))
        rt = core.WorldRuntime(reg, tbl)
        w = rt.ensure_world(game(0, {"0": 0}, {"0": {"c.pos": 1}}))

        with w.speculate():
            w.set_table("0", "c.pos", 2)
            rt.sync_derived_live()
            self.assertEqual(w.get_index("pos.idx"), 2)

        w.set_table("0", "c.pos", 3)
        fail_next[0] = True
        with self.assertRaisesRegex(RuntimeError, "listener boom"):
            rt.sync_derived_live()
        fail_next[0] = False
        rt.sync_derived_live()
        self.assertEqual(w.get_index("pos.idx"), 3)

        calls.clear()
        w.add_character("2")
        rt.sync_derived_live()
        rt.sync_derived_live()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], frozenset({"2"}))

        w.remove_character("2")
        rt.sync_derived_live()
        self.assertEqual(len(calls), 2)
        self.assertIn("2", calls[1][1])
