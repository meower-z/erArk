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
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any

from Script.Kernel import (
    effects,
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
    reg.declare_scalar(
        "c.vec", "character", schema.Vec(schema.ColumnKind.INT, 4, (1, 2))
    )
    reg.declare_struct(
        "c.sparse",
        "character",
        {"a": schema.Int(1), "b": schema.Bool(True)},
        sparse=True,
    )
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
        for attr in dir(world_views.ReadOnlyWorldView):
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
        reg = _build_guardrail_schema()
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
        reg = _build_guardrail_schema()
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

    def test_kernel_world_modules_have_zero_domain_knowledge(self) -> None:
        """验证全部 Script/Kernel/*world*.py 与 journal.py 不含任何领域键名或玩法前缀字面量"""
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
        kernel_dir = Path(ROOT) / "Script" / "Kernel"
        targets = sorted(
            {
                kernel_dir / "journal.py",
                *kernel_dir.glob("*world*.py"),
            }
        )
        names = {path.name for path in targets}
        self.assertTrue(
            {
                "journal.py",
                "world.py",
                "world_views.py",
                "_world_encoding.py",
                "_world_structs.py",
                "_world_store.py",
                "_world_codec.py",
                "_world_undo.py",
                "_world_base.py",
                "_world_commit.py",
                "_world_runtime.py",
            }.issubset(names)
        )
        for path in targets:
            rel = path.relative_to(ROOT).as_posix()
            src = path.read_text(encoding="utf-8")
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
