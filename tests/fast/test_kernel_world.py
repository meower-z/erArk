# -*- coding: UTF-8 -*-
"""
列式可变世界、事务日志与三条 Python 防呆护栏单元测试
====================================================
覆盖 Script/Kernel/world.py、journal.py、world_views.py 的全部七种列类型、
SmallRat 35-bit 分母与溢出、EnumInterner、字典序 rank、嵌套事务与投机回滚、
三条防呆护栏、零拷贝 buffer_views / lock_buffers 及内核零领域纯度。
"""

import ast
import math
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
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
from tests.step_oracle_digest import canonical_digest, diff_states
from tests.world import ROOT


def _try_setitem(target: Any, key: Any, value: Any) -> None:
    target[key] = value


def _try_setattr(target: Any, name: str, value: Any) -> None:
    setattr(target, name, value)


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
    """验证列式 World、Journal 与三条 Python 防呆护栏的核心不变量"""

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
        self.assertEqual(w.rank[row10], 0)
        self.assertEqual(w.rank[row2], 1)

        num_slot = w.layout.character.column_index[("c.num", None)]
        cells, dens, _, _, meta = w.buffer_views()
        flat10 = row10 * meta.char_stride + num_slot
        self.assertEqual(cells[flat10], 7)
        self.assertEqual(dens[flat10], big_den)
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
        self.assertEqual(cells[flat10], 2)
        self.assertEqual(dens[flat10], 3)

    def test_character_add_remove_and_lexicographic_rank(self) -> None:
        """验证角色增删、空闲行复用与确定性字典序 rank"""
        reg = _build_test_schema()
        w = kworld.World(reg, clock=10, initial_capacity=2)
        r_b = w.add_character("b")
        r_a = w.add_character("a")
        r_c = w.add_character("c")
        self.assertEqual(w.character_keys(), ("a", "b", "c"))
        self.assertEqual(w.rank[r_a], 0)
        self.assertEqual(w.rank[r_b], 1)
        self.assertEqual(w.rank[r_c], 2)
        self.assertEqual(w.key_of(r_a), "a")
        self.assertTrue(w.has_character("b"))

        w.remove_character("b")
        self.assertFalse(w.has_character("b"))
        self.assertEqual(w.character_keys(), ("a", "c"))
        self.assertEqual(w.rank[r_b], -1)
        self.assertEqual(w.rank[r_a], 0)
        self.assertEqual(w.rank[r_c], 1)
        with self.assertRaises(KeyError):
            w.key_of(r_b)

        r_aa = w.add_character("aa")
        self.assertEqual(r_aa, r_b)
        self.assertEqual(w.character_keys(), ("a", "aa", "c"))
        self.assertEqual(w.rank[r_a], 0)
        self.assertEqual(w.rank[r_aa], 1)
        self.assertEqual(w.rank[r_c], 2)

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

        self.assertEqual(w.clock, 50)
        self.assertEqual(w.sub, 0)
        self.assertEqual(w.outbox, [])
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(diff_states(baseline, w.snapshot()), [])
        self.assertEqual(canonical_digest(w.snapshot()), baseline_digest)

        with self.assertRaises(RuntimeError):
            with w.speculate():
                w.set_col(r0, int_slot, 333)
                raise RuntimeError("boom in speculate")
        self.assertEqual(w.get_col(r0, int_slot), 10)
        self.assertEqual(canonical_digest(w.snapshot()), baseline_digest)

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
        self.assertEqual(w.get_col(r0, int_slot), 88)
        self.assertEqual(w.get_col(r1, int_slot), 12)
        feed = w.journal.drain_feed()
        self.assertEqual(
            feed,
            (
                (journal.SCOPE_CHARACTER, r0, int_slot),
                (journal.SCOPE_CHARACTER, r1, int_slot),
            ),
        )
        self.assertEqual(w.journal.drain_feed(), ())

    def test_guardrail_1_read_only_view_and_lock(self) -> None:
        """防呆护栏 1：ReadOnlyWorldView 零写方法，read_only_guard 拦截所有可变 World 写入"""
        reg = _build_test_schema()
        w = kworld.World(reg, clock=5)
        r0 = w.add_character("0")
        c_slot = w.layout.character.column_index[("c.int", None)]
        g_slot = w.layout.global_.column_index[("g.int", None)]
        port: effects.HookOnly[int, None] = effects.HookOnly("ro.notice")
        act = kstate.Action(
            "0",
            "act.idle",
            None,
            5,
            1,
            kstate.ActionStatus.IN_PROGRESS,
            None,
            False,
        )

        write_prefixes = (
            "set_",
            "delete_",
            "add_",
            "remove_",
            "emit_",
            "drain_",
        )
        view_attrs = dir(world_views.ReadOnlyWorldView)
        for attr in view_attrs:
            for prefix in write_prefixes:
                self.assertFalse(
                    attr.startswith(prefix),
                    f"ReadOnlyWorldView must not expose write method {attr!r}",
                )

        with w.read_only_guard() as view:
            self.assertEqual(w.read_only_depth, 1)
            self.assertEqual(view.clock, 5)
            self.assertEqual(view.character_keys(), ("0",))
            self.assertEqual(view.get_col(r0, c_slot), 7)
            with self.assertRaises(AttributeError):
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
            )
            for fn in mutations:
                with self.assertRaises(world_views.ReadOnlyViolationError):
                    fn()
            with self.assertRaises(world_views.ReadOnlyViolationError):
                with w.speculate():
                    pass
            with self.assertRaises(world_views.ReadOnlyViolationError):
                with w.transaction():
                    pass

        self.assertEqual(w.read_only_depth, 0)
        w.set_col(r0, c_slot, 123)
        self.assertEqual(w.get_col(r0, c_slot), 123)

    def test_guardrail_2_deep_immutable_cold_reads(self) -> None:
        """防呆护栏 2：freeze_cold 与冷区读取返回深层不可变包装并保留精确标量类型"""
        reg = _build_test_schema()
        w = kworld.World(reg)
        r0 = w.add_character("0")

        raw = {
            "list": [1, {"inner": [2, 3]}],
            "set": {1, 2},
            "neg_zero": -0.0,
            "pos_zero": 0.0,
            "flag": True,
            "one": 1,
            "frac": Fraction(3, 7),
            "none": None,
        }
        frozen_val = world_views.freeze_cold(raw)
        self.assertIsInstance(frozen_val, MappingProxyType)
        assert isinstance(frozen_val, Mapping)
        self.assertIsInstance(frozen_val["list"], tuple)
        inner_seq = frozen_val["list"]
        assert isinstance(inner_seq, tuple)
        self.assertIsInstance(inner_seq[1], MappingProxyType)
        self.assertIsInstance(frozen_val["set"], frozenset)
        self.assertIs(type(frozen_val["flag"]), bool)
        self.assertIs(type(frozen_val["one"]), int)
        self.assertIs(type(frozen_val["frac"]), Fraction)
        nz = frozen_val["neg_zero"]
        assert isinstance(nz, float)
        self.assertEqual(math.copysign(1.0, nz), -1.0)
        with self.assertRaises(TypeError):
            _try_setitem(frozen_val, "new", 1)

        w.set_bag("0", "c.bag", {"items": [1, 2], "meta": {"a": 1}})
        w.set_family("0", "c.fam", {"k": 10})
        vec_slot = w.layout.character.column_index[("c.vec", None)]
        w.set_col(r0, vec_slot, [4, 5, 6])

        bag = w.get_bag("0", "c.bag")
        fam = w.get_family("0", "c.fam")
        vec = w.get_col(r0, vec_slot)
        self.assertIsInstance(bag, MappingProxyType)
        self.assertIsInstance(fam, MappingProxyType)
        self.assertIsInstance(vec, tuple)
        assert isinstance(bag, Mapping)
        self.assertIsInstance(bag["items"], tuple)
        self.assertIsInstance(bag["meta"], MappingProxyType)
        with self.assertRaises(TypeError):
            _try_setitem(bag, "x", 1)
        with self.assertRaises(TypeError):
            _try_setitem(fam, "k", 99)

    def test_guardrail_3_stale_view_epoch_and_snapshot_isolation(self) -> None:
        """防呆护栏 3：transaction/speculate/bump_epoch 使旧视图失效，snapshot 保持隔离"""
        reg = _build_test_schema()
        w = kworld.World(reg, clock=1)
        r0 = w.add_character("0")
        c_slot = w.layout.character.column_index[("c.int", None)]
        w.set_col(r0, c_slot, 50)

        with w.read_only_guard() as v1:
            snap = v1.snapshot()
            self.assertEqual(v1.get_col(r0, c_slot), 50)

        with w.transaction():
            w.set_col(r0, c_slot, 60)

        self.assertEqual(snap.characters["0"].data["c.int"], 50)
        for reader in (
            lambda: v1.clock,
            lambda: v1.sub,
            lambda: v1.epoch,
            lambda: v1.character_keys(),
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
            lambda: v1.snapshot(),
        ):
            with self.assertRaises(world_views.StaleViewError):
                reader()

        v2 = w.read_only_view()
        self.assertEqual(v2.get_col(r0, c_slot), 60)
        with w.speculate():
            w.set_col(r0, c_slot, 999)
        with self.assertRaises(world_views.StaleViewError):
            v2.get_col(r0, c_slot)

        v3 = w.read_only_view()
        self.assertEqual(v3.get_col(r0, c_slot), 60)
        new_epoch = w.bump_epoch()
        self.assertEqual(new_epoch, w.epoch)
        with self.assertRaises(world_views.StaleViewError):
            _ = v3.clock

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
            self.assertEqual(meta.itemsize, 8)
            self.assertEqual(meta.row_count, 2)
            self.assertEqual(meta.capacity, 2)

            w.set_col(r0, num_slot, Fraction(7, 18_226_196_000))
            flat = r0 * meta.char_stride + num_slot
            self.assertEqual(c_cells[flat], 7)
            self.assertEqual(c_dens[flat], 18_226_196_000)

            w.set_global_col(g_num_slot, 123456)
            self.assertEqual(g_cells[g_num_slot], 123456)
            self.assertEqual(g_dens[g_num_slot], 1)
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

    def test_kernel_world_modules_have_zero_domain_knowledge(self) -> None:
        """验证 world.py、journal.py、world_views.py 不含任何领域键名或玩法前缀字面量"""
        domain_keys = set(schema.default_schema().tables())
        forbidden_prefixes = (
            "chara.",
            "body.",
            "activity.",
            "base.",
            "abilities.",
            "mode.",
            "world.",
            "h.",
            "player.",
            "npc.",
            "npc_ai.",
            "roster.",
        )
        for rel in (
            "Script/Kernel/journal.py",
            "Script/Kernel/world_views.py",
            "Script/Kernel/world.py",
        ):
            src = (Path(ROOT) / rel).read_text(encoding="utf-8")
            tree = ast.parse(src)
            literals = {
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
            }
            self.assertEqual(
                literals & domain_keys,
                set(),
                f"{rel} must not contain domain keys",
            )
            for lit in literals:
                for prefix in forbidden_prefixes:
                    self.assertFalse(
                        lit.startswith(prefix),
                        f"{rel} must not contain domain prefix {lit!r}",
                    )
            self.assertNotIn(actions.TICKED, literals)
            self.assertNotIn(actions.SETTLED_DAY, literals)
            self.assertNotIn(actions.OPEN, literals)
