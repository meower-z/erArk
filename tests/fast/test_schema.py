# -*- coding: UTF-8 -*-
"""
声明式状态模式与非领域读取辅助单元测试
======================================
验证 Script/Kernel/schema.py 的七种列类型、表声明、重复键拒绝、确定性列布局、
键完备性校验与零领域污染，并验证 core.clock、actions.ticked/settled_day 与 identity.records。
"""

import ast
from fractions import Fraction
from pathlib import Path
from typing import cast

from Script.Design import game_time
from Script.Kernel import core, schema, state as kernel_state, world_views
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import actions
from tests.fast.base import FastTestCase
from tests.world import ROOT


class SchemaUnitTest(FastTestCase):
    """测试 Schema 核心能力、纯度及时钟/水位只读辅助接口"""

    def test_all_seven_column_kinds_and_validation(self) -> None:
        """验证七种列类型构造成功并拒绝非法默认值与参数"""
        specs = {
            schema.ColumnKind.INT: schema.Int(7),
            schema.ColumnKind.BOOL: schema.Bool(True),
            schema.ColumnKind.TIME: schema.Time(None),
            schema.ColumnKind.ENUM: schema.Enum("idle", table=("idle", "run")),
            schema.ColumnKind.NUM: schema.Num(Fraction(3, 4)),
            schema.ColumnKind.VEC: schema.Vec(schema.ColumnKind.INT, 2, (1, 2)),
            schema.ColumnKind.BAG: schema.Bag({"a": (1, 2)}),
        }
        self.assertEqual(set(specs), set(schema.ColumnKind))
        self.assertEqual(len(schema.ColumnKind), 7)
        self.assertEqual(specs[schema.ColumnKind.INT].default, 7)
        self.assertEqual(specs[schema.ColumnKind.BOOL].default, True)
        self.assertIsNone(specs[schema.ColumnKind.TIME].default)
        self.assertEqual(specs[schema.ColumnKind.ENUM].table, ("idle", "run"))
        self.assertEqual(specs[schema.ColumnKind.NUM].default, Fraction(3, 4))
        self.assertEqual(specs[schema.ColumnKind.VEC].default, (1, 2))
        self.assertEqual(specs[schema.ColumnKind.VEC].max_len, 2)
        self.assertTrue(
            kernel_state.is_persistent_map(specs[schema.ColumnKind.BAG].default)
        )
        self.assertEqual(
            specs[schema.ColumnKind.BAG].default,
            kernel_state.frozen_data({"a": (1, 2)}),
        )
        with self.assertRaises(TypeError):
            schema.Int(True)
        with self.assertRaises(TypeError):
            schema.Num(False)
        with self.assertRaises(ValueError):
            schema.ColumnSpec(schema.ColumnKind.INT, 0, max_len=3)
        with self.assertRaises(ValueError):
            schema.ColumnSpec(schema.ColumnKind.INT, 0, table="bad")
        with self.assertRaises(ValueError):
            schema.Vec(schema.ColumnKind.INT, -1)
        scaled = schema.Num(2_400_000, scale=10_000)
        self.assertEqual((scaled.default, scaled.scale), (2_400_000, 10_000))
        self.assertEqual(specs[schema.ColumnKind.NUM].scale, 1)
        with self.assertRaises(ValueError):
            schema.Num(0, scale=0)
        with self.assertRaises(ValueError):
            schema.Num(0, scale=True)
        with self.assertRaises(TypeError):
            schema.Num(1.5, scale=10_000)
        with self.assertRaises(TypeError):
            schema.Num(Fraction(1, 2), scale=10_000)
        with self.assertRaises(ValueError):
            schema.ColumnSpec(schema.ColumnKind.INT, 0, scale=10_000)

    def test_declare_shapes_duplicate_rejection_and_verify_keys(self) -> None:
        """验证四种表形态、重复键抛 RuntimeError 与 verify_keys 排序输出"""
        reg = schema.Schema()
        scalar_tbl = reg.declare_scalar("s.flag", "character", schema.Bool())
        sparse_struct = reg.declare_struct(
            "s.sparse",
            "character",
            {"a": schema.Int(1), "b": schema.Bool(False)},
            sparse=True,
        )
        dense_struct = reg.declare_struct(
            "s.dense",
            "character",
            {"x": schema.Num(0), "y": schema.Int(10)},
            sparse=False,
            fold=True,
        )
        fam_tbl = reg.declare_family(
            "g.counts", "global", schema.Int(0), fold=True
        )
        bag_tbl = reg.declare_bag("g.raw", "global", default=None)

        self.assertEqual(scalar_tbl.default, False)
        self.assertEqual(sparse_struct.default, core.EMPTY_DATA)
        self.assertEqual(
            dense_struct.default, core.frozen_data({"x": 0, "y": 10})
        )
        self.assertTrue(dense_struct.fold)
        self.assertEqual(fam_tbl.default, core.EMPTY_DATA)
        self.assertIsNone(bag_tbl.default)
        self.assertTrue(reg.has("s.flag"))
        self.assertFalse(reg.has("missing"))
        self.assertEqual(reg.table("s.flag"), scalar_tbl)
        self.assertEqual(
            [t.key for t in reg.tables_by_scope("character")],
            ["s.dense", "s.flag", "s.sparse"],
        )
        self.assertEqual(
            [t.key for t in reg.tables_by_scope("global")],
            ["g.counts", "g.raw"],
        )
        with self.assertRaises(RuntimeError):
            reg.declare_scalar("s.flag", "character", schema.Bool())
        missing, extra = reg.verify_keys(
            ["s.flag", "s.sparse", "s.dense", "g.counts", "z.missing"]
        )
        self.assertEqual(missing, ("z.missing",))
        self.assertEqual(extra, ("g.raw",))

    def test_column_layout_is_deterministic_across_order(self) -> None:
        """验证不同声明顺序产出完全一致的列、族表与兜底表整数编号布局"""
        first = schema.Schema()
        first.declare_scalar("b.flag", "character", schema.Bool())
        first.declare_struct(
            "a.stats",
            "character",
            {"z": schema.Int(0), "a": schema.Num(1)},
            sparse=False,
        )
        first.declare_family("c.map", "character", schema.Int(0))
        first.declare_bag("d.bag", "character")
        first.declare_scalar("g.clock", "global", schema.Time(0))

        second = schema.Schema()
        second.declare_scalar("g.clock", "global", schema.Time(0))
        second.declare_bag("d.bag", "character")
        second.declare_family("c.map", "character", schema.Int(0))
        second.declare_struct(
            "a.stats",
            "character",
            {"a": schema.Num(1), "z": schema.Int(0)},
            sparse=False,
        )
        second.declare_scalar("b.flag", "character", schema.Bool())

        layout_a = first.column_layout()
        layout_b = second.column_layout()
        self.assertEqual(layout_a, layout_b)
        char_layout = layout_a.for_scope("character")
        self.assertEqual(
            [(c.id, c.table, c.field) for c in char_layout.columns],
            [
                (0, "a.stats", "a"),
                (1, "a.stats", "z"),
                (2, "b.flag", None),
            ],
        )
        self.assertEqual(char_layout.column_index[("a.stats", "z")], 1)
        self.assertEqual(char_layout.family_index["c.map"], 0)
        self.assertEqual(char_layout.bag_index["d.bag"], 0)
        self.assertEqual(
            layout_a.for_scope("global").column_index[("g.clock", None)], 0
        )
        with self.assertRaises(ValueError):
            layout_a.for_scope(cast(schema.Scope, "invalid"))

    def test_clock_and_watermark_helpers(self) -> None:
        """验证 core.clock 读追踪与 actions.ticked/settled_day、identity.records"""
        self.world.chara(0, "博士")
        clock = core.clock()
        self.assertEqual(clock, core.world().clock)
        reads: set[world_views.Slot] = set()
        view = core.world().read_only_view(reads=reads)
        prev = core._world_rt._active_world_view
        core._world_rt._active_world_view = view
        try:
            self.assertEqual(core.clock(), clock)
            self.assertEqual(game_time.now(), game_time.at(clock))
        finally:
            core._world_rt._active_world_view = prev
        self.assertIn(world_views.CLOCK, reads)
        self.assertNotIn(world_views.UNTRACKED, reads)

        bare = core.GameState(clock + 15)
        self.assertEqual(actions.ticked(bare), clock + 15)
        self.assertEqual(actions.settled_day(bare), game_time.day(clock + 15))
        marked = core.with_data(
            bare,
            {actions.TICKED: clock + 5, actions.SETTLED_DAY: 42},
        )
        self.assertEqual(actions.ticked(marked), clock + 5)
        self.assertEqual(actions.settled_day(marked), 42)
        self.assertIn("0", identity.records(core.world()))

    def test_kernel_schema_module_has_zero_domain_knowledge(self) -> None:
        """验证 Script/Kernel/schema.py 不含任何领域键名或玩法前缀字面量"""
        src = (Path(ROOT) / "Script/Kernel/schema.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(src)
        literals = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        domain_keys = set(schema.default_schema().tables())
        self.assertEqual(literals & domain_keys, set())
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
        for lit in literals:
            for prefix in forbidden_prefixes:
                self.assertFalse(
                    lit.startswith(prefix),
                    f"Kernel schema must not contain domain prefix {lit!r}",
                )
        self.assertNotIn(actions.TICKED, literals)
        self.assertNotIn(actions.SETTLED_DAY, literals)
        self.assertNotIn(actions.OPEN, literals)
