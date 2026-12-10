# -*- coding: UTF-8 -*-
"""
列式可变世界与事务日志核心单元测试
==================================
覆盖 7 种列类型、SmallRat 35-bit 分母与溢出、EnumInterner、字典序 rank、
嵌套事务与投机回滚、外层提交撤销缓冲回收、drain_feed 与活跃标记同步、
标量表默认值覆写、结构体未声明字段清除原始值、结构体表变更流事件，
以及零拷贝 buffer_views / lock_buffers 与 GameState 无损往返。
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
    for key, spec in (
        ("c.int", schema.Int(7)),
        ("c.bool", schema.Bool(False)),
        ("c.time", schema.Time(None)),
        ("c.enum", schema.Enum("idle", table=("idle", "run"))),
        ("c.num", schema.Num(0)),
        ("c.vec", schema.Vec(schema.ColumnKind.INT, 4, (1, 2))),
    ):
        reg.declare_scalar(key, "character", spec)
    reg.declare_scalar(
        "c.opt_int", "character", schema.Int(0), default=None, sparse=True
    )
    sparse_f = {
        "a": schema.Int(1),
        "b": schema.Bool(True),
        "r": schema.Num(Fraction(1, 2)),
    }
    reg.declare_struct("c.sparse", "character", sparse_f, sparse=True)
    dense_f = {"x": schema.Num(0), "y": schema.Enum(0)}
    reg.declare_struct("c.dense", "character", dense_f, sparse=False)
    reg.declare_family("c.fam", "character", schema.Int(0))
    reg.declare_bag("c.bag", "character", default=None)
    reg.declare_scalar("c.derived", "character", schema.Int(0), derived=True)
    reg.declare_scalar("g.int", "global", schema.Int(0))
    reg.declare_scalar("g.num", "global", schema.Num(1))
    reg.declare_scalar(
        "g.opt_int", "global", schema.Int(0), default=None, sparse=True
    )
    g_fields = {"flag": schema.Bool(False), "stamp": schema.Time(None)}
    reg.declare_struct("g.struct", "global", g_fields, sparse=True)
    reg.declare_family("g.fam", "global", schema.Num(0))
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
    """验证列式 World、SmallRat、Journal 与核心读写/回滚不变量"""

    def test_all_seven_column_kinds_smallrat_and_lossless_roundtrip(
        self,
    ) -> None:
        """覆盖 7 种列类型、35-bit 分母内联、80-bit 溢出、-0.0、稀疏/稠密结构体与扩展键往返"""
        reg = _build_test_schema()
        big_den = 18_226_196_000
        huge_int = (1 << 80) + 12345
        huge_frac = Fraction(1, (1 << 80) + 7)
        step_args = kstate.frozen_data({"step": 2})
        act_a = _make_action("10", "act.walk", args=step_args, start=5, dur=15)
        act_b = _make_action(
            "2", "act.rest", kstate.ActionStatus.INTERRUPTED, dur=10, elapsed=4
        )
        chars = kstate.EMPTY_CHARACTERS.mutate()
        chars["10"] = kstate.Character(
            act_a,
            kstate.frozen_data(
                {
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
            ),
        )
        chars["2"] = kstate.Character(
            act_b,
            kstate.frozen_data(
                {
                    "c.int": huge_int,
                    "c.bool": False,
                    "c.time": 1440,
                    "c.enum": 0,
                    "c.num": huge_frac,
                    "c.sparse": kstate.EMPTY_DATA,
                    "c.bag": None,
                }
            ),
        )
        game = kstate.GameState(
            clock=120,
            characters=chars.finish(),
            data=kstate.frozen_data(
                {
                    "g.int": -999,
                    "g.num": Fraction(5, 6),
                    "g.struct": {"flag": True},
                    "g.fam": {"p": Fraction(11, 13)},
                    "g.bag": {"tag": ("a", "b")},
                    "g.extra_offstage": {"99": {"raw": 1}},
                }
            ),
            index=kstate.frozen_data({"derived_only": 123}),
        )

        w = kworld.World.from_game_state(game, reg)
        row10, row2 = w.row_of("10"), w.row_of("2")
        self.assertEqual(
            (w.character_keys(), w.rank[row10], w.rank[row2]),
            (("10", "2"), 0, 1),
        )

        idx = w.layout.character.column_index
        num_slot, enum_slot = idx[("c.num", None)], idx[("c.enum", None)]
        cells, dens, _, _, meta = w.buffer_views()
        try:
            flat10 = row10 * meta.char_stride + num_slot
            flat2 = row2 * meta.char_stride + num_slot
            self.assertEqual(
                (cells[flat10], dens[flat10], dens[flat2]), (7, big_den, 0)
            )
            self.assertEqual(w.get_col(row2, num_slot), huge_frac)
            self.assertEqual(w.get_col(row10, enum_slot), "run")
            self.assertIs(type(w.get_col(row2, enum_slot)), int)
            self.assertEqual(w.get_col(row2, enum_slot), 0)

            neg_zero = w.get_struct_field("10", "c.dense", "x")
            self.assertIs(type(neg_zero), float)
            assert isinstance(neg_zero, float)
            self.assertEqual(math.copysign(1.0, neg_zero), -1.0)

            frac_int = w.get_struct_field("10", "c.sparse", "r")
            self.assertIs(type(frac_int), Fraction)
            self.assertEqual(frac_int, Fraction(3, 1))

            w.set_col(row10, idx[("c.derived", None)], 777)
            rt = w.to_game_state()
            self.assertEqual(
                (rt.index, diff_states(game, rt), canonical_digest(rt)),
                (kstate.EMPTY_DATA, [], canonical_digest(game)),
            )

            w.set_col_rat(row10, num_slot, 12, 18)
            self.assertEqual(
                (w.get_col(row10, num_slot), cells[flat10], dens[flat10]),
                (Fraction(2, 3), 2, 3),
            )
        finally:
            cells.release()
            dens.release()

    def test_character_add_remove_and_lexicographic_rank(self) -> None:
        """验证角色增删、空闲行复用与确定性字典序 rank"""
        w = kworld.World(_build_test_schema(), clock=10, initial_capacity=2)
        r_b = w.add_character("b")
        r_a = w.add_character("a")
        r_c = w.add_character("c")
        self.assertEqual(w.character_keys(), ("a", "b", "c"))
        self.assertEqual((w.rank[r_a], w.rank[r_b], w.rank[r_c]), (0, 1, 2))
        self.assertEqual((w.key_of(r_a), w.has_character("b")), ("a", True))
        w.remove_character("b")
        self.assertFalse(w.has_character("b"))
        self.assertEqual(w.character_keys(), ("a", "c"))
        self.assertEqual((w.rank[r_b], w.rank[r_a], w.rank[r_c]), (-1, 0, 1))
        with self.assertRaises(KeyError):
            w.key_of(r_b)
        r_aa = w.add_character("aa")
        self.assertEqual((r_aa, w.character_keys()), (r_b, ("a", "aa", "c")))
        self.assertEqual((w.rank[r_a], w.rank[r_aa], w.rank[r_c]), (0, 1, 2))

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

        m1, m2 = w.journal.mark(), w.journal.mark()
        with self.assertRaises(ValueError):
            w.journal.commit_mark(m1)
        with self.assertRaises(ValueError):
            w.journal.rollback_to(m1, w)
        w.journal.commit_mark(m2)
        w.journal.commit_mark(m1)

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
            self.assertEqual((len(w.outbox), w.get_col(r_new, slot)), (1, 888))

        self.assertEqual((w.clock, w.sub, w.outbox), (50, 0, []))
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(diff_states(base, w.snapshot()), [])
        self.assertEqual(canonical_digest(w.snapshot()), base_digest)

        with self.assertRaises(RuntimeError):
            with w.speculate():
                w.set_col(r0, slot, 333)
                raise RuntimeError("boom in speculate")
        self.assertEqual(w.get_col(r0, slot), 10)

        with self.assertRaises(RuntimeError):
            with w.transaction():
                w.set_col(r0, slot, 444)
                w.set_struct_field("0", "c.sparse", "a", 99)
                raise RuntimeError("boom in transaction")
        self.assertEqual(w.get_col(r0, slot), 10)
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(canonical_digest(w.snapshot()), base_digest)

        with w.transaction():
            w.set_col(r0, slot, 77)
            w.set_col(r0, slot, 88)
            w.set_col(r1, slot, 12)
        self.assertEqual((w.get_col(r0, slot), w.get_col(r1, slot)), (88, 12))
        ev_expect = (
            (journal.SCOPE_CHARACTER, r0, slot),
            (journal.SCOPE_CHARACTER, r1, slot),
        )
        self.assertEqual(w.journal.drain_feed(), ev_expect)
        self.assertEqual(w.journal.drain_feed(), ())

    def test_journal_outer_commit_truncates_undo_and_preserves_feed(
        self,
    ) -> None:
        """验证最外层 commit_mark 释放全部撤销缓冲，同时保留未排空变更流"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        int_slot = w.layout.character.column_index[("c.int", None)]
        w.journal.clear()
        for step in range(5):
            with w.transaction():
                w.set_col(r0, int_slot, step)
                with w.transaction():
                    w.set_bag("0", "c.bag", {"step": step})
                self.assertEqual(w.journal.mark_depth, 1)
                self.assertGreater(w.journal.scalar_record_count, 0)
                self.assertGreater(w.journal.object_record_count, 0)
            j = w.journal
            self.assertEqual(
                (j.mark_depth, j.scalar_record_count, j.object_record_count),
                (0, 0, 0),
            )
            self.assertEqual(len(j._obj_scalar_pos), 0)
            self.assertGreater(j.pending_feed_count, 0)
        self.assertIn(
            (journal.SCOPE_CHARACTER, r0, int_slot), w.journal.drain_feed()
        )
        self.assertEqual(w.journal.pending_feed_count, 0)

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
        self.assertEqual(w.get_col(r0, slot), 1)
        self.assertEqual(w.get_global_col(g_slot), 0)
        self.assertEqual(w.journal.drain_feed(), (ev_g,))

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
        self.assertEqual(w.journal.drain_feed(), mid)
        self.assertEqual((w.get_col(r0, slot), w.clock, w.sub), (1, 0, 0))
        self.assertFalse(w.has_character("tmp"))

        with w.speculate():
            w.set_col(r0, slot, 123)
            w.set_global_col(g_slot, 456)
        self.assertEqual(w.journal.drain_feed(), ())

    def test_scalar_table_default_override_respected(self) -> None:
        """验证 declare_scalar 覆写 default=None 在写入前、删除后与回滚后均生效"""
        w = kworld.World(_build_test_schema())
        r0 = w.add_character("0")
        cs = w.layout.character.column_index[("c.opt_int", None)]
        gs = w.layout.global_.column_index[("g.opt_int", None)]

        def read_all() -> tuple[object, object, object, object]:
            return (
                w.get_col(r0, cs),
                w.get_table("0", "c.opt_int"),
                w.get_global_col(gs),
                w.get_table(None, "g.opt_int"),
            )

        self.assertEqual(read_all(), (None, None, None, None))
        w.set_col(r0, cs, 42)
        w.set_global_col(gs, 7)
        self.assertEqual((w.get_col(r0, cs), w.get_global_col(gs)), (42, 7))
        w.delete_col(r0, cs)
        w.delete_global_col(gs)
        self.assertEqual(read_all(), (None, None, None, None))
        with w.speculate():
            w.set_col(r0, cs, 123)
            w.set_global_col(gs, 456)
            self.assertEqual(w.get_col(r0, cs), 123)
            self.assertEqual(w.get_global_col(gs), 456)
        self.assertEqual(read_all(), (None, None, None, None))

    def test_struct_undeclared_field_clears_raw_and_rolls_back(self) -> None:
        """验证 set_struct_field 写入未声明字段会清除旧 struct_raw 并支持完整回滚"""
        w = kworld.World(_build_test_schema())
        w.add_character("0")
        w.set_table("0", "c.sparse", "raw_sentinel")
        self.assertEqual(w.get_table("0", "c.sparse"), "raw_sentinel")
        with w.speculate():
            w.set_struct_field("0", "c.sparse", "extra_k", 99)
            self.assertEqual(w.get_struct_field("0", "c.sparse", "extra_k"), 99)
            view = w.get_table("0", "c.sparse")
            self.assertIsInstance(view, Mapping)
            self.assertTrue(kstate.is_persistent_map(view))
            assert isinstance(view, Mapping)
            self.assertEqual(dict(view), {"extra_k": 99})
            self.assertEqual(
                w.to_game_state().characters["0"].data["c.sparse"],
                kstate.frozen_data({"extra_k": 99}),
            )
        self.assertEqual(w.get_table("0", "c.sparse"), "raw_sentinel")
        self.assertEqual(
            w.to_game_state().characters["0"].data["c.sparse"], "raw_sentinel"
        )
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

    def test_zero_copy_buffer_views_and_lock_buffers(self) -> None:
        """验证 buffer_views 零拷贝透视原地写入，以及 lock_buffers 禁止扩容重分配"""
        w = kworld.World(_build_test_schema(), initial_capacity=2)
        r0 = w.add_character("0")
        w.add_character("1")
        ns = w.layout.character.column_index[("c.num", None)]
        gns = w.layout.global_.column_index[("g.num", None)]
        c_cells, c_dens, g_cells, g_dens, meta = w.buffer_views()
        try:
            self.assertEqual((meta.itemsize, meta.row_count), (8, 2))
            self.assertEqual(meta.capacity, 2)
            w.set_col(r0, ns, Fraction(7, 18_226_196_000))
            flat = r0 * meta.char_stride + ns
            self.assertEqual((c_cells[flat], c_dens[flat]), (7, 18_226_196_000))
            w.set_global_col(gns, 123456)
            self.assertEqual((g_cells[gns], g_dens[gns]), (123456, 1))
        finally:
            for mv in (c_cells, c_dens, g_cells, g_dens):
                mv.release()
        with w.lock_buffers():
            with self.assertRaises(RuntimeError):
                w.add_character("2")
        w.reserve(4)
        with w.lock_buffers():
            self.assertEqual(w.key_of(w.add_character("2")), "2")

    def test_grow_capacity_atomic_on_buffer_error(self) -> None:
        """验证仅持有 c_dens 或 w.rank 触发扩容抛出 BufferError 时所有缓冲长度保持原子同步"""
        w = kworld.World(_build_test_schema(), initial_capacity=2)
        w.add_character("0")
        w.add_character("1")
        cs = w._char_store
        c_cells, c_dens, g_cells, g_dens, _ = w.buffer_views()
        for mv in (c_cells, g_cells, g_dens):
            mv.release()
        try:
            with self.assertRaises(BufferError):
                w.add_character("2")
            n2 = 2 * cs.stride
            self.assertEqual((len(cs.cells), len(cs.dens)), (n2, n2))
            self.assertEqual(len(cs.col_present), n2)
            self.assertEqual(len(cs.struct_present), 2 * cs.struct_count)
            self.assertEqual((len(w._rank), w.capacity), (2, 2))
            self.assertFalse(w.has_character("2"))
        finally:
            c_dens.release()
        r2 = w.add_character("2")
        self.assertEqual((w.key_of(r2), w.capacity), ("2", 4))
        self.assertEqual(len(cs.cells), 4 * cs.stride)

        w.add_character("3")
        rank_mv = w.rank
        try:
            with self.assertRaises(BufferError):
                w.add_character("4")
            n4 = 4 * cs.stride
            self.assertEqual((len(w._rank), w.capacity), (4, 4))
            self.assertEqual((len(cs.cells), len(cs.dens)), (n4, n4))
            self.assertEqual((len(cs.extras), w.has_character("4")), (4, False))
        finally:
            rank_mv.release()
        r4 = w.add_character("4")
        self.assertEqual((w.key_of(r4), w.capacity, len(w._rank)), ("4", 8, 8))
