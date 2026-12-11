# -*- coding: UTF-8 -*-
"""
列式世界三条 Python 防呆护栏与内核零领域纯度单元测试
====================================================
验证 ReadOnlyWorldView 零写方法与 read_only_guard 写拦截、freeze_cold 深不可变读取、
StaleViewError 代际失效与 snapshot 隔离，以及全部内核世界与日志模块的 AST 零领域纯度。
"""

import ast
import math
from collections.abc import Mapping
from enum import IntEnum, StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Any

from Script.Kernel import (
    effects,
    journal,
    schema,
    state as kstate,
    world as kworld,
    world_views,
)
from Script.Modules.gameplay_resolution import actions
from tests.fast.base import FastTestCase
from tests.world import ROOT


def _try_setitem(target: Any, key: Any, value: Any) -> None:
    target[key] = value


def _try_setattr(target: Any, name: str, value: Any) -> None:
    setattr(target, name, value)


def _build_guardrail_schema() -> schema.Schema:
    reg = schema.Schema()
    reg.declare_scalar("c.int", "character", schema.Int(7))
    vec = schema.Vec(schema.ColumnKind.INT, 4, (1, 2))
    reg.declare_scalar("c.vec", "character", vec)
    sf = {"a": schema.Int(1), "b": schema.Bool(True)}
    reg.declare_struct("c.sparse", "character", sf, sparse=True)
    reg.declare_family("c.fam", "character", schema.Int(0))
    reg.declare_bag("c.bag", "character", default=None)
    reg.declare_scalar("g.int", "global", schema.Int(0))
    return reg


class KernelWorldGuardrailsTest(FastTestCase):
    """验证三条 Python 防呆护栏及内核世界与日志模块的零领域纯度"""

    def test_guardrail_1_read_only_view_and_lock(self) -> None:
        """防呆护栏 1：ReadOnlyWorldView 零写方法，read_only_guard 拦截所有可变 World 写入"""
        reg = _build_guardrail_schema()
        w = kworld.World(reg, clock=5)
        r0 = w.add_character("0")
        c_slot = w.layout.character.column_index[("c.int", None)]
        g_slot = w.layout.global_.column_index[("g.int", None)]
        port: effects.HookOnly[int, None] = effects.HookOnly("ro.notice")
        act = kstate.Action(
            "0", "act.idle", None, 5, 1, kstate.ActionStatus.IN_PROGRESS
        )
        write_prefixes = "set_ delete_ add_ remove_ emit_ drain_".split()
        self.assertFalse(
            any(
                attr.startswith(p)
                for attr in dir(world_views.ReadOnlyWorldView)
                for p in write_prefixes
            )
        )

        eq, ar = self.assertEqual, self.assertRaises
        rov = world_views.ReadOnlyViolationError
        with w.read_only_guard() as view:
            eq((w.read_only_depth, view.clock), (1, 5))
            eq((view.character_keys(), view.get_col(r0, c_slot)), (("0",), 7))
            with ar(AttributeError):
                _try_setattr(view, "clock", 99)
            mutations = (
                lambda: w.set_clock(6),
                lambda: w.set_sub(1),
                lambda: w.set_col(r0, c_slot, 1),
                lambda: w.delete_col(r0, c_slot),
                lambda: w.set_global_col(g_slot, 1),
                lambda: w.delete_global_col(g_slot),
                lambda: w.set_struct_field("0", "c.sparse", "a", 2),
                lambda: w.set_family("0", "c.fam", {"k": 1}),
                lambda: w.set_family_entry("0", "c.fam", "k", 1),
                lambda: w.set_bag("0", "c.bag", {"k": 1}),
                lambda: w.set_table("0", "c.int", 9),
                lambda: w.delete_table("0", "c.int"),
                lambda: w.set_action("0", act),
                lambda: w.add_character("1"),
                lambda: w.remove_character("0"),
                lambda: w.emit_notice(effects.Notice(port, (1,))),
                lambda: w.reserve(64),
                lambda: w.buffer_views(),
                lambda: w.vm_buffer_export(writable=True),
                lambda: w.apply_scalar_undo(journal.LANE_CLOCK, 0, 99, 0),
                lambda: w.apply_object_undo(journal.OBJ_CLOCK_BIG, 0, 0, 99),
            )
            for fn in mutations:
                with ar(rov):
                    fn()
            eq(w.clock, 5)
            for mv in (w.rank, w.row_int_keys):
                try:
                    self.assertTrue(mv.readonly)
                    with ar(TypeError):
                        _try_setitem(mv, r0, 99)
                finally:
                    mv.release()
            for ctx in (w.speculate, w.transaction):
                with ar(rov):
                    with ctx():
                        pass

        eq(w.read_only_depth, 0)
        mark_ro = w.journal.mark()
        w.set_col(r0, c_slot, 55)
        with w.read_only_guard():
            with ar(rov):
                w.journal.rollback_to(mark_ro, w)
            eq((w.get_col(r0, c_slot), w.journal.mark_depth), (55, 1))
            self.assertGreater(w.journal.scalar_record_count, 0)
        w.journal.rollback_to(mark_ro, w)
        eq((w.get_col(r0, c_slot), w.journal.mark_depth), (7, 0))
        c_cells, g_cells, _ = w.buffer_views()
        try:
            self.assertTrue(c_cells.readonly and g_cells.readonly)
            with ar(TypeError):
                _try_setitem(c_cells, 0, 999)
        finally:
            c_cells.release()
            g_cells.release()
        for ctx in (w.speculate, w.transaction):
            with ctx(), ar(RuntimeError):
                w.buffer_views()
        w.set_col(r0, c_slot, 123)
        eq(w.get_col(r0, c_slot), 123)

    def test_guardrail_2_deep_immutable_cold_reads(self) -> None:
        """防呆护栏 2：freeze_cold 与冷区读取返回深层不可变包装、保留标量类型并拒绝非 JSON 类型"""
        reg = _build_guardrail_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")

        class _Mode(StrEnum):
            ON = "on"

        class _Code(IntEnum):
            ONE = 1

        raw = {
            "list": [1, {"inner": [2, 3]}],
            "neg_zero": -0.0,
            "pos_zero": 0.0,
            "flag": True,
            "one": 1,
            "frac": Fraction(3, 7),
            "none": None,
            _Mode.ON: _Code.ONE,
        }
        fv = world_views.freeze_cold(raw)
        assert isinstance(fv, Mapping)
        self.assertTrue(kstate.is_persistent_map(fv))
        seq = fv["list"]
        assert isinstance(seq, tuple) and isinstance(seq[1], Mapping)
        self.assertTrue(kstate.is_persistent_map(seq[1]))
        got_t = (type(fv["flag"]), type(fv["one"]), type(fv["frac"]))
        self.assertEqual(got_t, (bool, int, Fraction))
        self.assertEqual((type(fv["on"]), fv["on"]), (int, 1))
        nz = fv["neg_zero"]
        assert isinstance(nz, float)
        self.assertEqual(math.copysign(1.0, nz), -1.0)
        with self.assertRaises(TypeError):
            _try_setitem(fv, "new", 1)
        for bad in ({1, 2}, frozenset({1}), {1: "a"}, {"nested": {3}}):
            with self.assertRaises(TypeError):
                world_views.freeze_cold(bad)
        for bad_op in (
            lambda: w.set_bag("0", "c.bag", {1, 2}),
            lambda: w.set_family("0", "c.fam", {1: 5}),
        ):
            with self.assertRaises(TypeError):
                bad_op()
        w.set_bag("0", "c.bag", {"items": [1, 2], "meta": {"a": 1}})
        w.set_family("0", "c.fam", {"k": 10})
        vec_slot = w.layout.character.column_index[("c.vec", None)]
        w.set_col(r0, vec_slot, [4, 5, 6])
        bag, fam = w.get_bag("0", "c.bag"), w.get_family("0", "c.fam")
        assert isinstance(bag, Mapping) and isinstance(fam, Mapping)
        pm = kstate.is_persistent_map
        self.assertTrue(pm(bag) and pm(fam) and pm(bag["meta"]))
        self.assertIsInstance(w.get_col(r0, vec_slot), tuple)
        self.assertIsInstance(bag["items"], tuple)
        for m, k in ((bag, "x"), (fam, "k")):
            with self.assertRaises(TypeError):
                _try_setitem(m, k, 1)

    def test_guardrail_3_stale_view_epoch_and_snapshot_isolation(self) -> None:
        """防呆护栏 3：transaction/speculate/bump_epoch 使旧视图失效，snapshot 保持隔离"""
        reg = _build_guardrail_schema()
        w = kworld.World(reg, clock=1)
        r0 = w.add_character("0")
        c_slot = w.layout.character.column_index[("c.int", None)]
        w.set_col(r0, c_slot, 50)

        sve = world_views.StaleViewError
        with w.read_only_guard() as v1:
            snap = v1.snapshot()
            self.assertEqual(v1.get_col(r0, c_slot), 50)
        with w.transaction():
            w.set_col(r0, c_slot, 60)
        self.assertEqual(snap.characters["0"].data["c.int"], 50)
        for attr in ("clock", "sub", "epoch"):
            with self.assertRaises(sve):
                getattr(v1, attr)
        for reader in (
            v1.character_keys,
            lambda: v1.has_character("0"),
            lambda: v1.row_of("0"),
            lambda: v1.key_of(r0),
            lambda: v1.action("0"),
            lambda: v1.get_col(r0, c_slot),
            lambda: v1.get_global_col(0),
            lambda: v1.get_struct_field("0", "c.sparse", "a"),
            lambda: v1.get_table("0", "c.int"),
            lambda: v1.get_family("0", "c.fam"),
            lambda: v1.get_bag("0", "c.bag"),
            v1.snapshot,
        ):
            with self.assertRaises(sve):
                reader()
        v2 = w.read_only_view()
        self.assertEqual(v2.get_col(r0, c_slot), 60)
        with w.speculate():
            w.set_col(r0, c_slot, 999)
        with self.assertRaises(sve):
            v2.get_col(r0, c_slot)
        v3 = w.read_only_view()
        self.assertEqual(v3.get_col(r0, c_slot), 60)
        self.assertEqual(w.bump_epoch(), w.epoch)
        with self.assertRaises(sve):
            _ = v3.clock

    def test_validation_before_mutation_in_struct_and_extra_setters(
        self,
    ) -> None:
        """验证结构体表、未声明结构体字段与扩展表写入校验失败时不污染 World/Journal/epoch"""
        reg = _build_guardrail_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")
        w.set_table("0", "c.sparse", "keep_raw")
        w.journal.clear()
        snap_before = w.to_game_state()
        epoch_before = w.epoch

        with w.transaction():
            for bad_write in (
                lambda: w.set_table("0", "c.sparse", {"a": 5, "u": {1, 2}}),
                lambda: w.set_table("0", "c.sparse", {"a": {1, 2}}),
                lambda: w.set_table("0", "c.sparse", {1: 2}),
                lambda: w.set_table("0", "c.sparse", {1, 2}),
                lambda: w.set_struct_field("0", "c.sparse", "extra_k", {1}),
                lambda: w.set_table("0", "extra.tbl", {1, 2}),
                lambda: w.set_bag("0", "c.bag", {1, 2}),
                lambda: w.set_family("0", "c.fam", {1: 5}),
            ):
                with self.assertRaises(TypeError):
                    bad_write()
            j, eq = w.journal, self.assertEqual
            eq((j.scalar_record_count, j.object_record_count), (0, 0))
            eq((j.pending_feed_count, w._char_store.extras[r0]), (0, None))
            eq(w._char_store.struct_extras, {})
            eq(w.get_table("0", "c.sparse"), "keep_raw")
        self.assertEqual(w.epoch, epoch_before + 1)
        self.assertEqual(w.to_game_state(), snap_before)

    def test_int_enum_and_str_enum_encode_inline_and_intern(self) -> None:
        """验证 IntEnum/StrEnum 内联编码（COL_INLINE）、EnumInterner.version 与 code_of"""

        class _Rank(IntEnum):
            GOLD = 7

        class _State(StrEnum):
            IDLE = "idle"
            RUN = "run"

        i, eq = kworld.EnumInterner(), self.assertEqual
        c_int, c_str, c_run = i.intern(7), i.intern("7"), i.intern("run")
        self.assertNotEqual(c_int, c_str)
        eq((i.version, i.intern(_Rank.GOLD)), (3, c_int))
        eq((i.code_of(_Rank.GOLD), i.code_of(True)), (c_int, None))
        eq((i.code_of(_State.RUN), type(i.decode(c_int))), (c_run, int))
        eq(type(i.decode(c_run)), str)
        with self.assertRaises(TypeError):
            i.intern(True)
        reg = schema.Schema()
        for key, spec in (
            ("c.int", schema.Int(0)),
            ("c.time", schema.Time(None)),
            ("c.num", schema.Num(0)),
            ("c.enum_s", schema.Enum("idle", table=("idle", "run"))),
            ("c.enum_i", schema.Enum(0)),
        ):
            reg.declare_scalar(key, "character", spec)
        w = kworld.World(reg)
        r0, idx = w.add_character("0"), w.layout.character.column_index
        writes = (
            ("c.int", _Rank.GOLD),
            ("c.time", _Rank.GOLD),
            ("c.num", _Rank.GOLD),
            ("c.enum_s", _State.RUN),
            ("c.enum_i", _Rank.GOLD),
        )
        for key, val in writes:
            w.set_col(r0, idx[(key, None)], val)
        cells, _, meta = w.buffer_views()
        try:
            cp = w._char_store.col_present
            for key, _ in writes:
                flat = r0 * meta.char_stride + idx[(key, None)]
                eq(cp[flat], kworld.COL_INLINE)
                self.assertNotIn(flat, w._char_store.spill)
            v_i = w.get_col(r0, idx[("c.int", None)])
            v_es = w.get_col(r0, idx[("c.enum_s", None)])
            v_ei = w.get_col(r0, idx[("c.enum_i", None)])
            eq((type(v_i), type(v_es), v_es, v_ei), (int, str, "run", 7))
            snap_cells, snap_present = tuple(cells), bytes(cp)
        finally:
            cells.release()
        rt = kworld.World.from_game_state(w.to_game_state(), reg)
        rt_cells, _, _ = rt.buffer_views()
        try:
            eq(tuple(rt_cells), snap_cells)
            eq(bytes(rt._char_store.col_present), snap_present)
        finally:
            rt_cells.release()

    def test_delete_absent_struct_table_skips_journal_feed(self) -> None:
        """验证删除本就缺失的结构体表不会向 Journal 变更流派发伪事件"""
        w, eq = kworld.World(_build_guardrail_schema()), self.assertEqual
        r0 = w.add_character("0")
        w.journal.clear()
        w.delete_table("0", "c.sparse")
        eq(w.journal.drain_feed(), ())
        w.set_table("0", "c.sparse", {})
        w.journal.drain_feed()
        w.delete_table("0", "c.sparse")
        eq(w.journal.drain_feed(), ((journal.SCOPE_CHARACTER, r0, -1),))
        w.delete_table("0", "c.sparse")
        eq(w.journal.drain_feed(), ())

    def test_vm_buffer_export_and_raw_feed_guardrails(self) -> None:
        """验证 vm_buffer_export 默认全只读、writable=True 护栏及 journal.raw_feed 只读性"""
        reg, ar = _build_guardrail_schema(), self.assertRaises
        reg.declare_struct("g.st", "global", {"x": schema.Int(0)}, sparse=True)
        w = kworld.World(reg)
        r0 = w.add_character("0")
        w.set_col(r0, w.layout.character.column_index[("c.int", None)], 12)
        w.set_struct_field("0", "c.sparse", "a", 3)
        rf = w.journal.raw_feed
        try:
            self.assertTrue(isinstance(rf, memoryview) and rf.readonly)
            with ar(TypeError):
                _try_setitem(rf, 0, 99)
        finally:
            rf.release()
        mut_names = (
            "char_cells char_col_present char_struct_present "
            "global_cells global_col_present global_struct_present"
        ).split()
        ro_names = ("rank", "row_int_keys", "journal_feed")
        with w.read_only_guard(), w.vm_buffer_export() as ro:
            for name in (*mut_names, *ro_names):
                b = getattr(ro, name)
                self.assertTrue(isinstance(b, memoryview) and b.readonly)
                self.assertGreater(len(b), 0)
                with ar(TypeError):
                    _try_setitem(b, 0, 1)
        with ar(RuntimeError):
            w.vm_buffer_export(writable=True)
        with w.lock_buffers(), w.read_only_guard():
            with ar(world_views.ReadOnlyViolationError):
                w.vm_buffer_export(writable=True)
        with w.lock_buffers(), w.vm_buffer_export(writable=True) as rw:
            for name in mut_names:
                b = getattr(rw, name)
                self.assertTrue(isinstance(b, memoryview) and not b.readonly)
            for name in ro_names:
                b = getattr(rw, name)
                self.assertTrue(isinstance(b, memoryview) and b.readonly)
                with ar(TypeError):
                    _try_setitem(b, 0, 1)

    def test_strenum_delete_and_remove_rollback_preserves_exact_str_keys(
        self,
    ) -> None:
        """验证用 StrEnum 删除结构体扩展字段、未声明扩展表或移除角色后回滚仍保持精确 str 键"""

        class _Key(StrEnum):
            CHAR = "0"
            EXTRA_FIELD = "extra_k"
            EXTRA_TABLE = "extra.tbl"

        reg = _build_guardrail_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")
        w.set_struct_field("0", "c.sparse", "extra_k", 11)
        w.set_table("0", "extra.tbl", {"v": 2})

        with w.speculate():
            w.delete_struct_field("0", "c.sparse", _Key.EXTRA_FIELD)
            w.delete_table("0", _Key.EXTRA_TABLE)
            w.remove_character(_Key.CHAR)
            self.assertFalse(w.has_character("0"))

        self.assertTrue(
            all(type(k) is str for k in w._key_to_row)
            and type(w._row_to_key[r0]) is str
            and all(type(k) is str for k in w.character_keys())
        )
        extras = w._char_store.extras[r0]
        assert extras is not None
        cs = w._char_store
        s_extras = cs.struct_extras[
            r0 * cs.struct_count + cs.struct_index["c.sparse"]
        ]
        self.assertTrue(all(type(k) is str for k in (*extras, *s_extras)))
        rt, fd = w.to_game_state().characters["0"].data, kstate.frozen_data
        eq = self.assertEqual
        eq(w.get_struct_field("0", "c.sparse", "extra_k"), 11)
        eq(
            (w.get_table("0", "extra.tbl"), rt["extra.tbl"]),
            (fd({"v": 2}),) * 2,
        )
        eq(rt["c.sparse"], fd({"extra_k": 11}))

    def test_kernel_world_modules_have_zero_domain_knowledge(self) -> None:
        """验证全部 Script/Kernel/*world*.py 与 journal.py 不含任何领域键名或玩法前缀字面量"""
        domain_keys = set(schema.default_schema().tables())
        forbidden_prefixes = (
            "chara. body. activity. base. abilities. mode. "
            "world. h. player. npc. npc_ai. roster."
        ).split()
        kernel_dir = Path(ROOT) / "Script" / "Kernel"
        targets = sorted(
            {kernel_dir / "journal.py", *kernel_dir.glob("*world*.py")}
        )
        expected = set(
            (
                "journal.py world.py world_views.py _world_encoding.py "
                "_world_structs.py _world_store.py _world_codec.py "
                "_world_undo.py _world_base.py _world_commit.py "
                "_world_legacy.py _world_runtime.py"
            ).split()
        )
        self.assertTrue(expected.issubset({p.name for p in targets}))
        for path in targets:
            rel = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            lits = {
                n.value
                for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
            self.assertEqual(lits & domain_keys, set(), f"{rel}: domain keys")
            for lit in lits:
                for p in forbidden_prefixes:
                    self.assertFalse(lit.startswith(p), f"{rel}: {lit!r}")
            for sym in (actions.TICKED, actions.SETTLED_DAY, actions.OPEN):
                self.assertNotIn(sym, lits)
