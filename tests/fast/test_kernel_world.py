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
from types import MappingProxyType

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
    reg.declare_scalar("c.int", "character", schema.Int(7))
    reg.declare_scalar("c.bool", "character", schema.Bool(False))
    reg.declare_scalar("c.time", "character", schema.Time(None))
    reg.declare_scalar(
        "c.enum", "character", schema.Enum("idle", table=("idle", "run"))
    )
    reg.declare_scalar("c.num", "character", schema.Num(0))
    reg.declare_scalar(
        "c.vec", "character", schema.Vec(schema.ColumnKind.INT, 4, (1, 2))
    )
    reg.declare_scalar(
        "c.opt_int", "character", schema.Int(0), default=None, sparse=True
    )
    reg.declare_struct(
        "c.sparse",
        "character",
        {
            "a": schema.Int(1),
            "b": schema.Bool(True),
            "r": schema.Num(Fraction(1, 2)),
        },
        sparse=True,
    )
    reg.declare_struct(
        "c.dense",
        "character",
        {"x": schema.Num(0), "y": schema.Enum(0)},
        sparse=False,
    )
    reg.declare_family("c.fam", "character", schema.Int(0))
    reg.declare_bag("c.bag", "character", default=None)
    reg.declare_scalar("c.derived", "character", schema.Int(0), derived=True)

    reg.declare_scalar("g.int", "global", schema.Int(0))
    reg.declare_scalar("g.num", "global", schema.Num(1))
    reg.declare_scalar(
        "g.opt_int", "global", schema.Int(0), default=None, sparse=True
    )
    reg.declare_struct(
        "g.struct",
        "global",
        {"flag": schema.Bool(False), "stamp": schema.Time(None)},
        sparse=True,
    )
    reg.declare_family("g.fam", "global", schema.Num(0))
    reg.declare_bag("g.bag", "global", default=kstate.EMPTY_DATA)
    return reg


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
        act_a = kstate.Action(
            "10",
            "act.walk",
            kstate.frozen_data({"step": 2}),
            5,
            15,
            kstate.ActionStatus.IN_PROGRESS,
            None,
            False,
        )
        act_b = kstate.Action(
            "2",
            "act.rest",
            None,
            0,
            10,
            kstate.ActionStatus.INTERRUPTED,
            4,
            False,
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
        self.assertEqual(w.character_keys(), ("10", "2"))
        row10 = w.row_of("10")
        row2 = w.row_of("2")
        self.assertEqual((w.rank[row10], w.rank[row2]), (0, 1))

        num_slot = w.layout.character.column_index[("c.num", None)]
        cells, dens, _, _, meta = w.buffer_views()
        try:
            flat10 = row10 * meta.char_stride + num_slot
            self.assertEqual((cells[flat10], dens[flat10]), (7, big_den))
            flat2 = row2 * meta.char_stride + num_slot
            self.assertEqual(dens[flat2], 0)
            self.assertEqual(w.get_col(row2, num_slot), huge_frac)

            enum_slot = w.layout.character.column_index[("c.enum", None)]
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

            derived_slot = w.layout.character.column_index[("c.derived", None)]
            w.set_col(row10, derived_slot, 777)

            rt = w.to_game_state()
            self.assertEqual(rt.index, kstate.EMPTY_DATA)
            self.assertEqual(diff_states(game, rt), [])
            self.assertEqual(canonical_digest(rt), canonical_digest(game))

            w.set_col_rat(row10, num_slot, 12, 18)
            self.assertEqual(w.get_col(row10, num_slot), Fraction(2, 3))
            self.assertEqual((cells[flat10], dens[flat10]), (2, 3))
        finally:
            cells.release()
            dens.release()

    def test_character_add_remove_and_lexicographic_rank(self) -> None:
        """验证角色增删、空闲行复用与确定性字典序 rank"""
        reg = _build_test_schema()
        w = kworld.World(reg, clock=10, initial_capacity=2)
        r_b = w.add_character("b")
        r_a = w.add_character("a")
        r_c = w.add_character("c")
        self.assertEqual(w.character_keys(), ("a", "b", "c"))
        self.assertEqual((w.rank[r_a], w.rank[r_b], w.rank[r_c]), (0, 1, 2))
        self.assertEqual(w.key_of(r_a), "a")
        self.assertTrue(w.has_character("b"))

        w.remove_character("b")
        self.assertFalse(w.has_character("b"))
        self.assertEqual(w.character_keys(), ("a", "c"))
        self.assertEqual((w.rank[r_b], w.rank[r_a], w.rank[r_c]), (-1, 0, 1))
        with self.assertRaises(KeyError):
            w.key_of(r_b)

        r_aa = w.add_character("aa")
        self.assertEqual(r_aa, r_b)
        self.assertEqual(w.character_keys(), ("a", "aa", "c"))
        self.assertEqual((w.rank[r_a], w.rank[r_aa], w.rank[r_c]), (0, 1, 2))

    def test_journal_nested_marks_transactions_speculate_and_feed(self) -> None:
        """验证嵌套标记严格 LIFO、transaction 提交/异常回滚、speculate 强制回滚与变更流截断"""
        reg = _build_test_schema()
        w = kworld.World(reg, clock=50)
        r0 = w.add_character("0")
        r1 = w.add_character("1")
        int_slot = w.layout.character.column_index[("c.int", None)]
        w.set_col(r0, int_slot, 10)
        w.set_bag("0", "c.bag", {"v": 1})
        w.journal.clear()
        baseline = w.snapshot()
        baseline_digest = canonical_digest(baseline)

        m1 = w.journal.mark()
        m2 = w.journal.mark()
        with self.assertRaises(ValueError):
            w.journal.commit_mark(m1)
        with self.assertRaises(ValueError):
            w.journal.rollback_to(m1, w)
        w.journal.commit_mark(m2)
        w.journal.commit_mark(m1)

        port: effects.HookOnly[int, None] = effects.HookOnly("test.notice")
        with w.speculate():
            w.clock = 999
            w.sub = 7
            w.set_col(r0, int_slot, 20)
            w.remove_character("0")
            r_new = w.add_character("9")
            w.set_col(r_new, int_slot, 888)
            w.set_family_entry("1", "c.fam", "score", 55)
            w.set_bag("1", "c.bag", {"mut": [1, 2, 3]})
            w.emit_notice(effects.Notice(port, (1,)))
            self.assertEqual(len(w.outbox), 1)
            self.assertEqual(w.get_col(r_new, int_slot), 888)

        self.assertEqual((w.clock, w.sub, w.outbox), (50, 0, []))
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(diff_states(baseline, w.snapshot()), [])
        self.assertEqual(canonical_digest(w.snapshot()), baseline_digest)

        with self.assertRaises(RuntimeError):
            with w.speculate():
                w.set_col(r0, int_slot, 333)
                raise RuntimeError("boom in speculate")
        self.assertEqual(w.get_col(r0, int_slot), 10)

        with self.assertRaises(RuntimeError):
            with w.transaction():
                w.set_col(r0, int_slot, 444)
                w.set_struct_field("0", "c.sparse", "a", 99)
                raise RuntimeError("boom in transaction")
        self.assertEqual(w.get_col(r0, int_slot), 10)
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(canonical_digest(w.snapshot()), baseline_digest)

        with w.transaction():
            w.set_col(r0, int_slot, 77)
            w.set_col(r0, int_slot, 88)
            w.set_col(r1, int_slot, 12)
        self.assertEqual(
            (w.get_col(r0, int_slot), w.get_col(r1, int_slot)), (88, 12)
        )
        self.assertEqual(
            w.journal.drain_feed(),
            (
                (journal.SCOPE_CHARACTER, r0, int_slot),
                (journal.SCOPE_CHARACTER, r1, int_slot),
            ),
        )
        self.assertEqual(w.journal.drain_feed(), ())

    def test_journal_outer_commit_truncates_undo_and_preserves_feed(
        self,
    ) -> None:
        """验证最外层 commit_mark 释放全部撤销缓冲，同时保留未排空变更流"""
        reg = _build_test_schema()
        w = kworld.World(reg)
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
            self.assertEqual(w.journal.mark_depth, 0)
            self.assertEqual(w.journal.scalar_record_count, 0)
            self.assertEqual(w.journal.object_record_count, 0)
            self.assertEqual(len(w.journal._obj_scalar_pos), 0)
            self.assertGreater(w.journal.pending_feed_count, 0)

        events = w.journal.drain_feed()
        self.assertIn((journal.SCOPE_CHARACTER, r0, int_slot), events)
        self.assertEqual(w.journal.pending_feed_count, 0)

    def test_journal_drain_feed_resets_active_mark_offsets(self) -> None:
        """验证活跃标记内调用 drain_feed 后，后续写入在回滚时不会泄露进变更流"""
        reg = _build_test_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")
        int_slot = w.layout.character.column_index[("c.int", None)]
        g_slot = w.layout.global_.column_index[("g.int", None)]
        w.journal.clear()

        w.set_col(r0, int_slot, 1)
        m = w.journal.mark()
        w.set_global_col(g_slot, 2)
        drained = w.journal.drain_feed()
        self.assertEqual(
            drained,
            (
                (journal.SCOPE_CHARACTER, r0, int_slot),
                (journal.SCOPE_GLOBAL, 0, g_slot),
            ),
        )
        w.set_col(r0, int_slot, 99)
        w.journal.rollback_to(m, w)
        self.assertEqual(w.get_col(r0, int_slot), 1)
        self.assertEqual(w.journal.drain_feed(), ())

    def test_scalar_table_default_override_respected(self) -> None:
        """验证 declare_scalar 覆写 default=None 在写入前、删除后与回滚后均生效"""
        reg = _build_test_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")
        c_slot = w.layout.character.column_index[("c.opt_int", None)]
        g_slot = w.layout.global_.column_index[("g.opt_int", None)]

        self.assertIsNone(w.get_col(r0, c_slot))
        self.assertIsNone(w.get_table("0", "c.opt_int"))
        self.assertIsNone(w.get_global_col(g_slot))
        self.assertIsNone(w.get_table(None, "g.opt_int"))

        w.set_col(r0, c_slot, 42)
        w.set_global_col(g_slot, 7)
        self.assertEqual(w.get_col(r0, c_slot), 42)
        self.assertEqual(w.get_global_col(g_slot), 7)

        w.delete_col(r0, c_slot)
        w.delete_global_col(g_slot)
        self.assertIsNone(w.get_col(r0, c_slot))
        self.assertIsNone(w.get_table("0", "c.opt_int"))
        self.assertIsNone(w.get_global_col(g_slot))
        self.assertIsNone(w.get_table(None, "g.opt_int"))

        with w.speculate():
            w.set_col(r0, c_slot, 123)
            w.set_global_col(g_slot, 456)
            self.assertEqual(w.get_col(r0, c_slot), 123)
            self.assertEqual(w.get_global_col(g_slot), 456)
        self.assertIsNone(w.get_col(r0, c_slot))
        self.assertIsNone(w.get_global_col(g_slot))
        self.assertIsNone(w.get_table(None, "g.opt_int"))

    def test_struct_undeclared_field_clears_raw_and_rolls_back(self) -> None:
        """验证 set_struct_field 写入未声明字段会清除旧 struct_raw 并支持完整回滚"""
        reg = _build_test_schema()
        w = kworld.World(reg)
        w.add_character("0")
        w.set_table("0", "c.sparse", "raw_sentinel")
        self.assertEqual(w.get_table("0", "c.sparse"), "raw_sentinel")

        with w.speculate():
            w.set_struct_field("0", "c.sparse", "extra_k", 99)
            self.assertEqual(w.get_struct_field("0", "c.sparse", "extra_k"), 99)
            view = w.get_table("0", "c.sparse")
            self.assertIsInstance(view, MappingProxyType)
            assert isinstance(view, Mapping)
            self.assertEqual(dict(view), {"extra_k": 99})
            snap = w.to_game_state()
            self.assertEqual(
                snap.characters["0"].data["c.sparse"],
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
        reg = _build_test_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")
        expected = ((journal.SCOPE_CHARACTER, r0, -1),)
        w.journal.clear()

        w.set_table("0", "c.sparse", {})
        self.assertEqual(w.journal.drain_feed(), expected)

        w.set_table("0", "c.sparse", {"u": 1})
        self.assertEqual(w.journal.drain_feed(), expected)

        w.set_table("0", "c.sparse", {"u": 2})
        self.assertEqual(w.journal.drain_feed(), expected)

        w.set_table("0", "c.sparse", {})
        self.assertEqual(w.journal.drain_feed(), expected)

        w.set_table("0", "c.sparse", "raw_val")
        w.journal.drain_feed()
        w.set_table("0", "c.sparse", {})
        self.assertEqual(w.journal.drain_feed(), expected)

    def test_zero_copy_buffer_views_and_lock_buffers(self) -> None:
        """验证 buffer_views 零拷贝透视原地写入，以及 lock_buffers 禁止扩容重分配"""
        reg = _build_test_schema()
        w = kworld.World(reg, initial_capacity=2)
        r0 = w.add_character("0")
        w.add_character("1")
        num_slot = w.layout.character.column_index[("c.num", None)]
        g_num_slot = w.layout.global_.column_index[("g.num", None)]

        c_cells, c_dens, g_cells, g_dens, meta = w.buffer_views()
        try:
            self.assertEqual(
                (meta.itemsize, meta.row_count, meta.capacity), (8, 2, 2)
            )
            w.set_col(r0, num_slot, Fraction(7, 18_226_196_000))
            flat = r0 * meta.char_stride + num_slot
            self.assertEqual((c_cells[flat], c_dens[flat]), (7, 18_226_196_000))

            w.set_global_col(g_num_slot, 123456)
            self.assertEqual(
                (g_cells[g_num_slot], g_dens[g_num_slot]), (123456, 1)
            )
        finally:
            c_cells.release()
            c_dens.release()
            g_cells.release()
            g_dens.release()

        with w.lock_buffers():
            with self.assertRaises(RuntimeError):
                w.add_character("2")

        w.reserve(4)
        with w.lock_buffers():
            r2 = w.add_character("2")
            self.assertEqual(w.key_of(r2), "2")
