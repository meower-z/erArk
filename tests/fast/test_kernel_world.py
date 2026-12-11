# -*- coding: UTF-8 -*-
"""
列式可变世界与事务日志核心单元测试
==================================
覆盖 7 种列类型、单通道三态存在标记与溢出、EnumInterner、字典序 rank、
row_int_keys / roster_epoch、嵌套事务与单条标量回滚、drain_feed 同步、
零拷贝 buffer_views / vm_buffer_export / lock_buffers 与 GameState 无损往返。
"""

import math
from collections.abc import Mapping
from fractions import Fraction

from Script.Kernel import (
    effects,
    journal,
    schema,
    state as kstate,
    world as kworld,
)
from tests.fast.base import FastTestCase
from tests.step_oracle_digest import canonical_digest, diff_states


def _build_test_schema() -> schema.Schema:
    reg = schema.Schema()
    Si, Sb, St = schema.Int, schema.Bool, schema.Time
    Se, Sn = schema.Enum, schema.Num
    for key, spec in (
        ("c.int", Si(7)),
        ("c.bool", Sb(False)),
        ("c.time", St(None)),
        ("c.enum", Se("idle", table=("idle", "run"))),
        ("c.num", Sn(0)),
        ("c.vec", schema.Vec(schema.ColumnKind.INT, 4, (1, 2))),
    ):
        reg.declare_scalar(key, "character", spec)
    opt = Si(0)
    reg.declare_scalar("c.opt_int", "character", opt, default=None, sparse=True)
    sf = {"a": Si(1), "b": Sb(True), "r": Sn(Fraction(1, 2))}
    reg.declare_struct("c.sparse", "character", sf, sparse=True)
    reg.declare_struct(
        "c.dense", "character", {"x": Sn(0), "y": Se(0)}, sparse=False
    )
    reg.declare_family("c.fam", "character", Si(0))
    reg.declare_bag("c.bag", "character", default=None)
    reg.declare_scalar("c.derived", "character", Si(0), derived=True)
    reg.declare_scalar("g.int", "global", Si(0))
    reg.declare_scalar("g.num", "global", Sn(1))
    reg.declare_scalar("g.opt_int", "global", opt, default=None, sparse=True)
    gf = {"flag": Sb(False), "stamp": St(None)}
    reg.declare_struct("g.struct", "global", gf, sparse=True)
    reg.declare_family("g.fam", "global", Sn(0))
    reg.declare_bag("g.bag", "global", default=kstate.EMPTY_DATA)
    return reg


def _make_action(
    who: str,
    aid: str,
    status: kstate.ActionStatus = kstate.ActionStatus.IN_PROGRESS,
    args: kstate.Data | None = None,
    start: int = 0,
    dur: int = 1,
    elapsed: int | None = None,
) -> kstate.Action:
    return kstate.Action(who, aid, args, start, dur, status, elapsed, False)


class KernelWorldTest(FastTestCase):
    """验证单通道列式 World、三态存在标记、Journal 与核心读写/回滚不变量"""

    def test_all_seven_column_kinds_single_lane_and_lossless_roundtrip(
        self,
    ) -> None:
        """覆盖 7 种列类型、三态 col_present、Fraction/大整数/-0.0 溢出与无损往返"""
        reg, fd = _build_test_schema(), kstate.frozen_data
        big_den = 18_226_196_000
        huge_int = (1 << 80) + 12345
        huge_frac = Fraction(1, (1 << 80) + 7)
        a_args = fd({"step": 2})
        act_a = _make_action("10", "act.walk", args=a_args, start=5, dur=15)
        act_b = _make_action(
            "2", "act.rest", kstate.ActionStatus.INTERRUPTED, dur=10, elapsed=4
        )
        chars = kstate.EMPTY_CHARACTERS.mutate()
        d10 = {
            "c.int": 42,
            "c.bool": True,
            "c.time": None,
            "c.enum": "run",
            "c.num": Fraction(7, big_den),
            "c.vec": (10, 20, 30),
            "c.sparse": {"a": huge_int, "r": Fraction(3, 1)},
            "c.dense": {"x": -0.0, "y": 99},
            "c.fam": {"k1": 5, "k2": 8},
            "c.bag": {"nested": (1, {"z": False})},
            "c.unknown_extra": {"keep": (True, 1, 1.0, -0.0)},
        }
        d2 = {
            "c.int": huge_int,
            "c.bool": False,
            "c.time": 1440,
            "c.enum": 0,
            "c.num": huge_frac,
            "c.sparse": kstate.EMPTY_DATA,
            "c.bag": None,
        }
        chars["10"] = kstate.Character(act_a, fd(d10))
        chars["2"] = kstate.Character(act_b, fd(d2))
        gd = {
            "g.int": -999,
            "g.num": Fraction(5, 6),
            "g.struct": {"flag": True},
            "g.fam": {"p": Fraction(11, 13)},
            "g.bag": {"tag": ("a", "b")},
            "g.extra_offstage": {"99": {"raw": 1}},
        }
        game = kstate.GameState(
            120, chars.finish(), fd(gd), fd({"derived_only": 123})
        )
        w, eq = kworld.World.from_game_state(game, reg), self.assertEqual
        self.assertFalse(
            hasattr(w, "set_col_rat")
            or hasattr(w, "set_global_col_rat")
            or hasattr(w._char_store, "dens")
        )
        r10, r2 = w.row_of("10"), w.row_of("2")
        eq((w.character_keys(), w.rank[r10], w.rank[r2]), (("10", "2"), 0, 1))
        eq((w.row_int_keys[r10], w.row_int_keys[r2]), (10, 2))
        idx = w.layout.character.column_index
        i_s, n_s = idx[("c.int", None)], idx[("c.num", None)]
        e_s, o_s = idx[("c.enum", None)], idx[("c.opt_int", None)]
        cp = w._char_store.col_present
        cells, _, meta = w.buffer_views()
        try:
            b10 = r10 * meta.char_stride
            f_i, f_n = b10 + i_s, b10 + n_s
            got_p = (cp[b10 + o_s], cp[f_i], cells[f_i], cp[f_n])
            eq(got_p, (kworld.COL_ABSENT, 1, 42, kworld.COL_SPILLED))
            got_v = (
                w.get_col(r10, n_s),
                w.get_col(r2, n_s),
                w.get_col(r10, e_s),
            )
            eq(got_v, (Fraction(7, big_den), huge_frac, "run"))
            eq((type(w.get_col(r2, e_s)), w.get_col(r2, e_s)), (int, 0))
            nz = w.get_struct_field("10", "c.dense", "x")
            assert isinstance(nz, float)
            fi = w.get_struct_field("10", "c.sparse", "r")
            eq((math.copysign(1.0, nz), type(fi)), (-1.0, Fraction))
            eq(fi, Fraction(3))
            w.set_col(r10, idx[("c.derived", None)], 777)
            rt = w.to_game_state()
            eq((rt.index, diff_states(game, rt)), (kstate.EMPTY_DATA, []))
            eq(canonical_digest(rt), canonical_digest(game))
            w.set_col(r10, n_s, 25_000)
            eq((w.get_col(r10, n_s), cells[f_n], cp[f_n]), (25_000, 25_000, 1))
        finally:
            cells.release()

    def test_character_add_remove_rank_keys_and_roster_epoch(self) -> None:
        """验证角色增删、空闲行复用、字典序 rank、row_int_keys 与 roster_epoch 同步"""
        w = kworld.World(_build_test_schema(), clock=10, initial_capacity=2)
        eq, im = self.assertEqual, kworld.I64_MIN
        eq(w.roster_epoch, 0)
        rb = w.add_character("b")
        ra = w.add_character("-5")
        rc = w.add_character("01")
        eq((w.roster_epoch, w.character_keys()), (3, ("-5", "01", "b")))
        eq((w.rank[ra], w.rank[rc], w.rank[rb]), (0, 1, 2))
        eq(
            (w._row_int_keys[ra], w._row_int_keys[rb], w._row_int_keys[rc]),
            (-5, im, im),
        )
        w.remove_character("b")
        eq(
            (w.roster_epoch, w.has_character("b"), w._row_int_keys[rb]),
            (4, False, im),
        )
        with self.assertRaises(KeyError):
            w.key_of(rb)
        rz = w.add_character("0")
        eq((rz, w._row_int_keys[rz], w.roster_epoch), (rb, 0, 5))
        huge_key = "1" + "0" * 4999
        with w.speculate():
            w.remove_character("0")
            rmax = w.add_character(str(kworld.I64_MAX))
            rmin = w.add_character(str(im))
            rhuge = w.add_character(huge_key)
            rk = w._row_int_keys
            eq((rk[rmax], rk[rmin], rk[rhuge]), (kworld.I64_MAX, im, im))
        eq((w.row_int_keys[rz], w.has_character(huge_key)), (0, False))
        self.assertGreater(w.roster_epoch, 8)
        with w.transaction():
            rh = w.add_character(huge_key)
            eq((w.key_of(rh), w._row_int_keys[rh]), (huge_key, im))
        eq((w.has_character(huge_key), w._row_int_keys[rh]), (True, im))

    def test_journal_nested_marks_transactions_speculate_and_feed(self) -> None:
        """验证嵌套标记严格 LIFO、transaction 提交/异常回滚、speculate 强制回滚与变更流截断"""
        w = kworld.World(_build_test_schema(), clock=50)
        r0, r1 = w.add_character("0"), w.add_character("1")
        slot = w.layout.character.column_index[("c.int", None)]
        w.set_col(r0, slot, 10)
        w.set_bag("0", "c.bag", {"v": 1})
        w.journal.clear()
        base = w.snapshot()
        base_digest = canonical_digest(base)

        eq, j = self.assertEqual, w.journal
        m1, m2 = j.mark(), j.mark()
        for bad in (lambda: j.commit_mark(m1), lambda: j.rollback_to(m1, w)):
            with self.assertRaises(ValueError):
                bad()
        j.commit_mark(m2)
        j.commit_mark(m1)
        port: effects.HookOnly[int, None] = effects.HookOnly("test.notice")
        with w.speculate():
            w.clock, w.sub = 999, 7
            w.set_col(r0, slot, 20)
            w.remove_character("0")
            r_new = w.add_character("9")
            w.set_col(r_new, slot, 888)
            w.set_family_entry("1", "c.fam", "score", 55)
            w.set_bag("1", "c.bag", {"mut": [1, 2, 3]})
            w.emit_notice(effects.Notice(port, (1,)))
            eq((len(w.outbox), w.get_col(r_new, slot)), (1, 888))
        snap = w.snapshot()
        eq((w.clock, w.sub, w.outbox, j.drain_feed()), (50, 0, [], ()))
        eq((diff_states(base, snap), canonical_digest(snap)), ([], base_digest))
        with self.assertRaises(RuntimeError):
            with w.speculate():
                w.set_col(r0, slot, 333)
                raise RuntimeError("boom in speculate")
        with self.assertRaises(RuntimeError):
            with w.transaction():
                w.set_col(r0, slot, 444)
                w.set_struct_field("0", "c.sparse", "a", 99)
                raise RuntimeError("boom in transaction")
        eq((w.get_col(r0, slot), j.drain_feed()), (10, ()))
        eq(canonical_digest(w.snapshot()), base_digest)
        with w.transaction():
            w.set_col(r0, slot, 77)
            w.set_col(r0, slot, 88)
            w.set_col(r1, slot, 12)
        sc = journal.SCOPE_CHARACTER
        eq((w.get_col(r0, slot), w.get_col(r1, slot)), (88, 12))
        eq(j.drain_feed(), ((sc, r0, slot), (sc, r1, slot)))
        eq(j.drain_feed(), ())

    def test_journal_outer_commit_truncates_undo_and_preserves_feed(
        self,
    ) -> None:
        """验证最外层 commit_mark 释放全部撤销缓冲，同时保留未排空变更流"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        slot = w.layout.character.column_index[("c.int", None)]
        j = w.journal
        j.clear()
        for step in range(5):
            with w.transaction():
                w.set_col(r0, slot, step)
                self.assertEqual(j.scalar_record_count, 1)
                with w.transaction():
                    w.set_bag("0", "c.bag", {"step": step})
                self.assertEqual((j.mark_depth, j.scalar_record_count), (1, 1))
                self.assertGreater(j.object_record_count, 0)
            sc = (j.mark_depth, j.scalar_record_count, j.object_record_count)
            self.assertEqual((*sc, len(j._obj_scalar_pos)), (0, 0, 0, 0))
            self.assertGreater(j.pending_feed_count, 0)
        self.assertIn((journal.SCOPE_CHARACTER, r0, slot), j.drain_feed())
        self.assertEqual(j.pending_feed_count, 0)

    def test_journal_drain_feed_resets_active_mark_offsets(self) -> None:
        """验证活跃标记内排空变更流后回滚会补发已排空槽位的回退事件，而未排空写入不泄露"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        slot = w.layout.character.column_index[("c.int", None)]
        g_slot = w.layout.global_.column_index[("g.int", None)]
        w.journal.clear()

        w.set_col(r0, slot, 1)
        m = w.journal.mark()
        w.set_global_col(g_slot, 2)
        ev_g = (journal.SCOPE_GLOBAL, 0, g_slot)
        self.assertEqual(
            w.journal.drain_feed(), ((journal.SCOPE_CHARACTER, r0, slot), ev_g)
        )
        w.set_col(r0, slot, 99)
        w.journal.rollback_to(m, w)
        eq = self.assertEqual
        eq((w.get_col(r0, slot), w.get_global_col(g_slot)), (1, 0))
        eq(w.journal.drain_feed(), (ev_g,))

        m2 = w.journal.mark()
        w.set_col(r0, slot, 55)
        w.set_family_entry("0", "c.fam", "k", 3)
        w.set_bag("0", "c.bag", {"x": 1})
        w.set_struct_field("0", "c.sparse", "u", 7)
        w.set_table("0", "extra.k", 9)
        r_tmp = w.add_character("tmp")
        w.set_action("0", _make_action("0", "act.x"))
        w.clock, w.sub = 42, 3
        mid = w.journal.drain_feed()
        for ev in (
            (journal.SCOPE_CHARACTER, r0, slot),
            (journal.SCOPE_ROSTER, r_tmp, 0),
            (journal.SCOPE_ACTION, r0, 0),
            (journal.SCOPE_CLOCK, 0, 0),
            (journal.SCOPE_CLOCK, 0, 1),
        ):
            self.assertIn(ev, mid)
        w.journal.rollback_to(m2, w)
        eq((w.journal.drain_feed(), w.get_col(r0, slot)), (mid, 1))
        eq((w.clock, w.sub, w.has_character("tmp")), (0, 0, False))
        with w.speculate():
            w.set_col(r0, slot, 123)
            w.set_global_col(g_slot, 456)
        eq(w.journal.drain_feed(), ())

    def test_scalar_table_default_override_respected(self) -> None:
        """验证 declare_scalar 覆写 default=None 在写入前、删除后与回滚后均生效"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        cs = w.layout.character.column_index[("c.opt_int", None)]
        gs = w.layout.global_.column_index[("g.opt_int", None)]

        eq = self.assertEqual
        none4 = (None, None, None, None)

        def read_all() -> tuple[object, ...]:
            return (
                w.get_col(r0, cs),
                w.get_table("0", "c.opt_int"),
                w.get_global_col(gs),
                w.get_table(None, "g.opt_int"),
            )

        eq(read_all(), none4)
        w.set_col(r0, cs, 42)
        w.set_global_col(gs, 7)
        eq((w.get_col(r0, cs), w.get_global_col(gs)), (42, 7))
        w.delete_col(r0, cs)
        w.delete_global_col(gs)
        eq(read_all(), none4)
        with w.speculate():
            w.set_col(r0, cs, 123)
            w.set_global_col(gs, 456)
            eq((w.get_col(r0, cs), w.get_global_col(gs)), (123, 456))
        eq(read_all(), none4)

    def test_struct_undeclared_field_clears_raw_and_rolls_back(self) -> None:
        """验证 set_struct_field 写入未声明字段会清除旧 struct_raw 并支持完整回滚"""
        w, eq = kworld.World(_build_test_schema()), self.assertEqual
        w.add_character("0")
        w.set_table("0", "c.sparse", "raw_sentinel")
        eq(w.get_table("0", "c.sparse"), "raw_sentinel")
        with w.speculate():
            w.set_struct_field("0", "c.sparse", "extra_k", 99)
            view = w.get_table("0", "c.sparse")
            assert isinstance(view, Mapping)
            self.assertTrue(kstate.is_persistent_map(view))
            sp = w.to_game_state().characters["0"].data["c.sparse"]
            eq(w.get_struct_field("0", "c.sparse", "extra_k"), 99)
            eq(dict(view), {"extra_k": 99})
            eq(sp, kstate.frozen_data({"extra_k": 99}))
        sp_after = w.to_game_state().characters["0"].data["c.sparse"]
        eq((w.get_table("0", "c.sparse"), sp_after), ("raw_sentinel",) * 2)
        with self.assertRaises(KeyError):
            w.get_struct_field("0", "c.sparse", "extra_k")

    def test_set_struct_table_emits_feed_for_present_raw_and_extras(
        self,
    ) -> None:
        """验证 set_table 在结构体缺失->空映射、原始值->空映射及扩展字段增改删时均派发变更流"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        expected = ((journal.SCOPE_CHARACTER, r0, -1),)
        w.journal.clear()
        for payload in ({}, {"u": 1}, {"u": 2}, {}):
            w.set_table("0", "c.sparse", payload)
            self.assertEqual(w.journal.drain_feed(), expected)
        w.set_table("0", "c.sparse", "raw_val")
        w.journal.drain_feed()
        w.set_table("0", "c.sparse", {})
        self.assertEqual(w.journal.drain_feed(), expected)

    def test_zero_copy_buffer_views_vm_export_and_lock_buffers(self) -> None:
        """验证 2 视图 buffer_views、vm_buffer_export 契约以及 lock_buffers 禁止扩容"""
        reg = _build_test_schema()
        w = kworld.World(reg, initial_capacity=2)
        eq = self.assertEqual
        r0 = w.add_character("0")
        w.add_character("1")
        ns = w.layout.character.column_index[("c.num", None)]
        gns = w.layout.global_.column_index[("g.num", None)]
        c_cells, g_cells, meta = w.buffer_views()
        try:
            eq((meta.itemsize, meta.row_count, meta.capacity), (8, 2, 2))
            w.set_col(r0, ns, 240_000)
            w.set_global_col(gns, 123456)
            eq(c_cells[r0 * meta.char_stride + ns], 240_000)
            eq(g_cells[gns], 123456)
        finally:
            c_cells.release()
            g_cells.release()
        with w.transaction(), w.vm_buffer_export() as e:
            eq(
                (e.abi_version, e.num_scale, kworld.NUM_SCALE),
                (1, 10_000, 10_000),
            )
            eq((e.row_count, e.capacity), (2, 2))
            eq(e.layout_hash, kworld.World(reg)._layout_hash)
            eq(e.roster_epoch, w.roster_epoch)
            eq(e.feed_generation, w.journal.feed_generation)
            flat = r0 * e.char_stride + ns
            eq((e.char_cells[flat], e.char_col_present[flat]), (240_000, 1))
            eq(e.global_cells[gns], 123456)
            eq(tuple(e.row_int_keys[:2]), (0, 1))
            rf = w.journal.raw_feed
            try:
                eq(tuple(e.journal_feed), tuple(rf))
            finally:
                rf.release()
        with w.lock_buffers():
            with self.assertRaises(RuntimeError):
                w.add_character("2")
        w.reserve(4)
        with w.lock_buffers():
            eq(w.key_of(w.add_character("2")), "2")

    def test_layout_hash_separates_colon_delimited_struct_and_field_names(
        self,
    ) -> None:
        """验证 _compute_layout_hash 按长度前缀编码表名与字段名，避免冒号分隔碰撞"""
        s1, s2 = schema.Schema(), schema.Schema()
        s1.declare_struct("a", "character", {"b:c": schema.Int(0)}, sparse=True)
        s2.declare_struct("a:b", "character", {"c": schema.Int(0)}, sparse=True)
        with (
            kworld.World(s1).vm_buffer_export() as e1,
            kworld.World(s2).vm_buffer_export() as e2,
        ):
            self.assertNotEqual(e1.layout_hash, e2.layout_hash)
        sc1, sc2 = schema.Schema(), schema.Schema()
        sc1.declare_scalar("v", "character", schema.Num(0, scale=1))
        sc2.declare_scalar("v", "character", schema.Num(0, scale=10_000))
        with (
            kworld.World(sc1).vm_buffer_export() as e1,
            kworld.World(sc2).vm_buffer_export() as e2,
        ):
            self.assertNotEqual(e1.layout_hash, e2.layout_hash)

    def test_grow_capacity_atomic_on_buffer_error(self) -> None:
        """验证持有 c_cells 或 row_int_keys 触发扩容抛 BufferError 时全部缓冲原子回滚"""
        w = kworld.World(_build_test_schema(), initial_capacity=2)
        eq = self.assertEqual
        w.add_character("0")
        w.add_character("1")
        cs = w._char_store
        c_cells, g_cells, _ = w.buffer_views()
        g_cells.release()
        try:
            with self.assertRaises(BufferError):
                w.add_character("2")
            n2 = 2 * cs.stride
            eq((len(cs.cells), len(cs.col_present)), (n2, n2))
            eq(len(cs.struct_present), 2 * cs.struct_count)
            eq((len(w._rank), len(w._row_int_keys), w.capacity), (2, 2, 2))
            self.assertFalse(w.has_character("2"))
        finally:
            c_cells.release()
        eq((w.key_of(w.add_character("2")), w.capacity), ("2", 4))
        w.add_character("3")
        key_mv = w.row_int_keys
        try:
            with self.assertRaises(BufferError):
                w.add_character("4")
            eq((len(w._rank), len(w._row_int_keys), w.capacity), (4, 4, 4))
            eq((len(cs.cells), w.has_character("4")), (4 * cs.stride, False))
        finally:
            key_mv.release()
        eq((w.key_of(w.add_character("4")), w.capacity), ("4", 8))
        eq(len(w._row_int_keys), 8)

    def test_table_revisions_track_writes_deletes_and_rollbacks(self) -> None:
        """验证 _ScopeStore 表级单调写计数覆盖标量、结构体、族、兜底、扩展键与日志回滚"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        eq = self.assertEqual
        gt = self.assertGreater
        tables = ("c.int", "c.sparse", "c.fam", "c.bag", "c.extra", "g.int")
        eq(w.table_revisions(tables), (0, 0, 0, 0, 0, 0))

        c_int = w.layout.character.column_index[("c.int", None)]
        g_int = w.layout.global_.column_index[("g.int", None)]
        w.set_col(r0, c_int, 42)
        r_ci = w.table_rev("c.int")
        gt(r_ci, 0)
        w.delete_col(r0, c_int)
        gt(w.table_rev("c.int"), r_ci)

        w.set_struct_field("0", "c.sparse", "a", 7)
        r_st = w.table_rev("c.sparse")
        gt(r_st, 0)
        w.set_struct_field("0", "c.sparse", "extra_k", "v")
        r_st2 = w.table_rev("c.sparse")
        gt(r_st2, r_st)
        w.delete_struct_field("0", "c.sparse", "extra_k")
        gt(w.table_rev("c.sparse"), r_st2)

        w.set_family("0", "c.fam", {"k": 1})
        r_fam = w.table_rev("c.fam")
        gt(r_fam, 0)
        w.delete_table("0", "c.fam")
        gt(w.table_rev("c.fam"), r_fam)

        w.set_bag("0", "c.bag", {"k": [1, 2]})
        r_bag = w.table_rev("c.bag")
        gt(r_bag, 0)
        w.delete_table("0", "c.bag")
        gt(w.table_rev("c.bag"), r_bag)

        w.set_table("0", "c.extra", {"a": 1})
        r_ext = w.table_rev("c.extra")
        gt(r_ext, 0)
        w.delete_table("0", "c.extra")
        gt(w.table_rev("c.extra"), r_ext)

        w.set_global_col(g_int, 9)
        r_gi = w.table_rev("g.int")
        gt(r_gi, 0)

        before_rollback = w.table_revisions(tables)
        mark = w.journal.mark()
        w.set_col(r0, c_int, 1 << 70)
        w.set_struct_field("0", "c.sparse", "a", 99)
        w.set_family("0", "c.fam", {"z": 2})
        w.set_bag("0", "c.bag", {"b": 3})
        w.set_table("0", "c.extra", 123)
        w.set_global_col(g_int, 10)
        mid = w.table_revisions(tables)
        for after_v, before_v in zip(mid, before_rollback, strict=True):
            gt(after_v, before_v)
        w.journal.rollback_to(mark, w)
        after_rb = w.table_revisions(tables)
        for rb_v, mid_v in zip(after_rb, mid, strict=True):
            gt(rb_v, mid_v)
