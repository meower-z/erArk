"""
Slice S1b-2b 架构切换边界与审查回归测试
=======================================
覆盖 ReadOnlyWorldView、_PreviewWorld、索引与回滚边界、sync_derived_live、
working_buffer 直写降级与离场遗忘等审查回归场景。
"""

from collections.abc import Mapping
from typing import cast
from unittest import mock

from Script.Kernel import (
    _world_preview,
    _world_undo,
    core,
    read_track,
    schema as kschema,
    state as kstate,
)
from Script.Modules.domains import activity, scene_state
from plugins import working_buffer as working
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _add_fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    assert op == "add" and isinstance(old, int) and isinstance(operand, int)
    return old + operand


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
            set(scene_state._build_room_indices_world(w0)[1].keys()),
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


class WorkingBufferLiveEdgeTest(KernelTestCase):
    """覆盖 I08、I12、I17、I22、I13 与单源触发器 monkeypatch 回归"""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        saved = (
            working._eligibility_guard,
            working._read_identity,
            working._has_identity,
        )
        self.addCleanup(
            lambda: (
                working.set_eligibility_guard(saved[0]),
                working.set_identity_hooks(
                    read_identity=saved[1], has_identity=saved[2]
                ),
            )
        )
        working.set_eligibility_guard(None)
        working.set_identity_hooks(read_identity=None, has_identity=None)

        self.toy = Toy()
        self.plain = self.toy.name("plain")
        working.register(self.plain, "init")
        for name in ("direct", "staged", "custom", "hooked"):
            k = self.toy.name(name)
            working.register(k, 0, _add_fold, direct_commit=name != "staged")
        self.direct = self.toy.name("direct")
        self.staged = self.toy.name("staged")
        self.custom = self.toy.name("custom")
        self.hooked = self.toy.name("hooked")
        self.toy.rule("direct")(working.apply_folded)
        self.toy.rule("staged")(working.apply_folded)
        self.hooked_handle = self.toy.rule("hooked")(working.apply_folded)

        @core.on_world_commit(tables=(self.plain,))
        @self.toy.own
        def _keep_world_step(*_args: object) -> None:
            return None

    def test_mixed_live_and_non_direct_change_keeps_consistency(self) -> None:
        """同一步先直写再降级为暂存后，_world_reader 隔离底层 World 且读写快照一致（I08）"""
        observed: list[tuple[object, ...]] = []

        @self.toy.action("MixStep")
        def mix(act: core.Action) -> core.Effects:
            working.put(act.who, self.plain, "live_a")
            working.add_character("3")
            working.change(act.who, self.staged, "add", 5)
            with core.world().speculate():
                w = core.world()
                w.set_table(None, self.plain, "drift")
                w.add_character("9")
                demoted = (
                    working._step._world_reader(),
                    working.get(None, self.plain),
                    working.has_character("9"),
                )
            snap = working.snapshot()
            observed.append(
                (
                    demoted,
                    working.get(act.who, self.plain),
                    working.get(act.who, self.staged),
                    working.has_character("3"),
                    core.value(snap, act.who, self.plain),
                    core.value(snap, act.who, self.staged),
                    "3" in snap.characters,
                )
            )
            return ()

        self.toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(mix, who, 1))
        )
        core.load((working, self.toy.module))
        core.reset_state(game(0, {"1": 0}, {"1": {self.plain: "old"}}))
        core.step()
        want = ((None, "init", False), "live_a", 5, True, "live_a", 5, True)
        self.assertEqual(observed, [want])
        self.assertEqual(
            (
                working.get("1", self.plain),
                working.get("1", self.staged),
                working.has_character("3"),
            ),
            ("live_a", 5, True),
        )

    def test_custom_rule_hooked_rule_and_given_effect_order(self) -> None:
        """自定义规则、挂钩规则不被直写绕过，显式 given 效果保持 (*rewritten, *out) 顺序（I12）"""
        custom_calls: list[core.Change] = []
        hook_calls: list[core.Change] = []

        @self.toy.rule("custom")
        def _custom_rule(g: core.GameState, ch: core.Change) -> core.GameState:
            custom_calls.append(ch)
            return working.apply_folded(g, ch)

        @self.toy.input_hook(self.hooked_handle)
        def _hook_in(
            g: core.GameState, ch: core.Change
        ) -> tuple[core.GameState, core.Change]:
            hook_calls.append(ch)
            return (g, ch)

        mode = ["rules"]

        @self.toy.action("CheckRules")
        def check(act: core.Action) -> core.Effects:
            if mode[0] == "rules":
                working.change(act.who, self.custom, "add", 3)
                working.change(act.who, self.hooked, "add", 4)
                return ()
            working.put(act.who, self.plain, "from_working")
            return (core.StateChange(act.who, self.plain, "old", "from_given"),)

        self.toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(check, who, 1))
        )
        core.load((working, self.toy.module))
        core.reset_state(game(0, {"1": 0}, {"1": {self.plain: "old"}}))
        core.step()
        self.assertEqual((len(custom_calls), len(hook_calls)), (1, 1))
        self.assertEqual(
            (working.get("1", self.custom), working.get("1", self.hooked)),
            (3, 4),
        )

        mode[0] = "conflict"
        core.reset_state(game(0, {"1": 0}, {"1": {self.plain: "old"}}))
        with self.assertRaises(RuntimeError):
            core.step()

    def test_notice_handler_snapshot_and_live_forget(self) -> None:
        """Notice 处理器内 working.snapshot() 与 get() 一致（I17），先 forget 再 remove 不停放（I22）"""
        port = core.hook_only(self.toy.name("Ping"))(self.toy.own(lambda: None))
        snapshots: list[tuple[object, ...]] = []
        seen_pending: list[tuple[object, ...]] = []

        @self.toy.input_hook(port)
        def _on_ping() -> tuple[()]:
            s1, g1 = working.snapshot(), working.get("1", self.plain)
            working.put("2", self.plain, "round2")
            s2 = working.snapshot()
            snapshots.append(
                (
                    g1,
                    core.value(s1, "1", self.plain),
                    core.value(s2, "1", self.plain),
                    core.value(s2, "2", self.plain),
                )
            )
            return ()

        mode = ["notice"]

        @self.toy.action("RunCase")
        def run_case(act: core.Action) -> core.Effects:
            if mode[0] == "notice":
                working.put(act.who, self.plain, "round1")
                return (core.Notice(port, ()),)
            working.put("4", self.plain, "off_write")
            working.forget(4)
            working.put("4", self.plain, "after_forget")
            working.change("4", self.direct, "add", 5)
            seen_pending.append(
                (
                    dict(working.pending_values(self.plain)),
                    dict(working.pending_values(self.direct)),
                    working.get("4", self.plain),
                    working.get("4", self.direct),
                )
            )
            working.forget(2)
            working.remove_character("2")
            return ()

        self.toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(run_case, who, 1))
        )
        core.load((working, self.toy.module))
        core.reset_state(
            game(0, {"1": 0, "2": 9}, {"1": {self.plain: "a"}, "2": {}})
        )
        core.step()
        self.assertEqual(snapshots, [("round1", "round1", "round1", "round2")])

        mode[0] = "forget"
        start = core.with_value(
            game(0, {"1": 0, "2": 9}, {"1": {}, "2": {self.plain: "secret"}}),
            None,
            working.OFFSTAGE,
            {"4": {self.plain: "old4"}},
        )
        core.reset_state(start)
        core.step()
        self.assertEqual(seen_pending, [({}, {}, "init", 0)])
        off = cast(
            Mapping[str, object],
            core.value(core.state(), None, working.OFFSTAGE),
        )
        self.assertFalse({"2", "4"} & set(off))
