"""
表达式符号插件（plugins.expr_symbols）清单缺省值折叠与错字/回退守卫测试
===================================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. ManifestCatalog / PluginSession 混合启用禁用扩展零导入零磁盘加载与休眠字段零读取；
2. TOML 有理数、null、容器、作用域声明解析及浮点/畸形表拒绝；
3. 缺省值强制规则、清单冲突、重复注册、未绑定启用符号与消费侧回退优先级。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from fractions import Fraction
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel.read_views import Slot, TrackedGameState
from Script.Kernel.state import (
    Action,
    Character,
    GameState,
    frozen_data,
    frozen_game,
)
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    ManifestCatalog,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    register_discovered_plugins,
)
from immutables import Map
from plugins.expr_symbols import (
    DuplicateSymbolError,
    ExprSymbolsError,
    MissingAbsentValueError,
    SlotConflictError,
    SymbolEngine,
    SymbolRegistryBuilder,
    SymbolScopeError,
    UnboundSymbolError,
    UnknownSymbolError,
    parse_manifest_absent_values,
)
from plugins.expr_symbols import _engine as es_engine
from plugins.pure_expr import BoolExpr, FormulaExpr
from tests.fast.base import FastTestCase


def _write_manifest(plugin_dir: Path, content: str) -> Path:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    path = plugin_dir / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _sample_state() -> GameState:
    return frozen_game(
        GameState(
            clock=120,
            characters=Map(
                {
                    "a": Character(
                        action=Action("a", "idle", None, 100, 30),
                        data=frozen_data(
                            {
                                "hp": 80,
                                "dormant_charge": 999,
                                "zone": "hall",
                            }
                        ),
                    )
                }
            ),
            data=frozen_data({"dormant_world_flag": True}),
            index=frozen_data({"active_count": 1}),
        )
    )


class ExprSymbolsManifestTest(FastTestCase):
    """验证清单缺省值折叠、零导入零磁盘与错字/回退守卫在双后端的一致性。"""

    def _modes(self) -> tuple[str, ...]:
        return (
            ("rust", "python")
            if _native.load_native() is not None
            else ("python",)
        )

    def _mode_ctx(self, mode: str) -> AbstractContextManager[Any]:
        if mode == "python":
            return mock.patch.object(es_engine, "_rust", None)
        return nullcontext()

    def _compile(
        self, builder: SymbolRegistryBuilder, mode: str
    ) -> SymbolEngine:
        with self._mode_ctx(mode):
            eng = builder.compile()
        if mode == "rust":
            self.assertIsNotNone(eng._native)
        else:
            self.assertIsNone(eng._native)
        return eng

    def test_manifest_catalog_and_session_folding_zero_import_zero_disk(
        self,
    ) -> None:
        """验证禁用插件零导入零磁盘加载、休眠字段零读取及清单多类型缺省值解析。"""
        never_mod = "plugins._never_loaded_expr_sym_demo.plugin"
        self.assertNotIn(never_mod, sys.modules)
        reg = PluginRegistry()
        cat = ManifestCatalog()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "opt_aux",
                'id = "opt_aux"\nversion = "0.1.0"\ndisplay_name = "Aux"\n'
                '[python]\npackage = "plugins._never_loaded_expr_sym_demo"\n'
                f'[python.optional]\nmodules = ["{never_mod}"]\ndefault_enabled = false\n'
                "[extensions.expr_symbols.absent_values]\n"
                "aux_flag = false\n"
                "aux_label = { null = true }\n"
                "aux_ratio = { num = 3, den = 4 }\n"
                'aux_tags = ["none"]\n'
                "aux_global = 0\n"
                "[extensions.expr_symbols.scopes]\n"
                'aux_flag = "character"\n'
                'aux_global = "global"\n',
            )
            _write_manifest(
                root / "core_base",
                'id = "core_base"\nversion = "0.1.0"\ndisplay_name = "Base"\n'
                '[python]\npackage = "plugins.core_base"\n'
                "[extensions.expr_symbols.absent_values]\n"
                "hp = 0\n"
                "[extensions.expr_symbols.scopes]\n"
                'hp = "character"\n',
            )
            register_discovered_plugins(root, reg, catalog=cat, strict=True)
            session = PluginSession(
                reg, PluginStore(Path(tmp) / "sel.json"), cat
            )

        for mode in self._modes():
            with self.subTest(mode=mode):
                with mock.patch.object(
                    os,
                    "walk",
                    side_effect=AssertionError("forbidden disk scan"),
                ):
                    b_cat = SymbolRegistryBuilder.from_catalog(cat)
                    b_ses = SymbolRegistryBuilder.from_session(session)
                self.assertNotIn(never_mod, sys.modules)
                for builder in (b_cat, b_ses):
                    builder.register_char_field("hp", "hp")
                    eng = self._compile(builder, mode)
                    self.assertEqual(
                        eng.manifest_symbols()["aux_ratio"].absent_value,
                        Fraction(3, 4),
                    )
                    self.assertIsNone(
                        eng.manifest_symbols()["aux_label"].absent_value
                    )
                    self.assertEqual(
                        eng.manifest_symbols()["aux_tags"].absent_value,
                        ("none",),
                    )
                    folded_b = eng.fold_bool(
                        BoolExpr.and_(
                            BoolExpr.callback("aux_flag"),
                            BoolExpr.cmp(
                                "gt",
                                FormulaExpr.attr("hp"),
                                FormulaExpr.const(10),
                            ),
                        )
                    )
                    self.assertEqual(folded_b, BoolExpr.const(False))
                    folded_f = eng.fold_formula(
                        FormulaExpr.add(
                            FormulaExpr.attr("aux_ratio"),
                            FormulaExpr.const(Fraction(1, 4)),
                        )
                    )
                    self.assertEqual(folded_f, FormulaExpr.const(1))
                    with self.assertRaises(SymbolScopeError):
                        eng.fold_formula(FormulaExpr.attr("actor:aux_global"))

                    reads: set[Slot] = set()
                    tracked = TrackedGameState(_sample_state(), reads)
                    q = eng.query(tracked, actor="a")
                    self.assertFalse(q.eval_bool(folded_b))
                    self.assertEqual(q.eval_formula(folded_f), Fraction(1, 1))
                    self.assertEqual(q.resolve("aux_label"), None)
                    self.assertEqual(q.resolve("aux_tags"), ("none",))
                    self.assertEqual(reads, set())

    def test_manifest_parser_rejects_floats_and_malformed_tables(self) -> None:
        """验证清单解析拒绝浮点、零分母、非法 null 表、布尔分子及无缺省值的作用域段。"""
        self.assertEqual(
            parse_manifest_absent_values({}, plugin_id="empty"), ({}, {})
        )
        bad_sections: tuple[dict[str, Any], ...] = (
            {"absent_values": {"x": 1.5}},
            {"absent_values": {"x": [1, 2.5]}},
            {"absent_values": {"x": {"num": 1, "den": 0}}},
            {"absent_values": {"x": {"num": True, "den": 2}}},
            {"absent_values": {"x": {"null": False}}},
            {"absent_values": {"x": {"other": 1}}},
            {"scopes": {"x": "global"}},
            {"absent_values": {"x": 1}, "scopes": {"y": "global"}},
            {"absent_values": {"x": 1}, "scopes": {"x": "invalid"}},
        )
        for sec in bad_sections:
            with self.subTest(section=sec):
                with self.assertRaises(ExprSymbolsError):
                    parse_manifest_absent_values(sec, plugin_id="demo")

    def test_error_and_fallback_discipline(self) -> None:
        """验证缺省值必填、未绑定启用清单符号、清单冲突、重复注册与回退覆盖优先级。"""
        cat = ManifestCatalog()
        reg = PluginRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "en_mod",
                'id = "en_mod"\nversion = "0.1.0"\ndisplay_name = "En"\n'
                '[python]\npackage = "plugins.en_mod"\n'
                "[extensions.expr_symbols.absent_values]\nen_sym = 10\n",
            )
            _write_manifest(
                root / "dis_mod",
                'id = "dis_mod"\nversion = "0.1.0"\ndisplay_name = "Dis"\n'
                '[python]\npackage = "plugins.dis_mod"\n'
                '[python.optional]\nmodules = ["plugins.dis_mod.p"]\ndefault_enabled = false\n'
                "[extensions.expr_symbols.absent_values]\ndis_sym = 7\n",
            )
            register_discovered_plugins(root, reg, catalog=cat, strict=True)

        for mode in self._modes():
            with self.subTest(mode=mode):
                with self.assertRaises(MissingAbsentValueError):
                    SymbolRegistryBuilder().register_char_field("no_abs", "x")
                with self.assertRaises(MissingAbsentValueError):
                    SymbolRegistryBuilder.from_catalog(
                        cat, PluginSelection()
                    ).register_char_field("dis_sym", "x")
                with self.assertRaises(DuplicateSymbolError):
                    SymbolRegistryBuilder.from_catalog(
                        cat, PluginSelection()
                    ).register_char_field("dis_sym", "x", absent_value=7)
                with self.assertRaises(SlotConflictError):
                    SymbolRegistryBuilder.from_catalog(cat).register_char_field(
                        "en_sym", "x", absent_value=99
                    )
                with self.assertRaises(DuplicateSymbolError):
                    (
                        SymbolRegistryBuilder()
                        .register_char_field("dup", "a", absent_value=0)
                        .register_char_field("dup", "b", absent_value=0)
                    )

                eng_unbound = self._compile(
                    SymbolRegistryBuilder.from_catalog(cat), mode
                )
                with self.assertRaises(UnboundSymbolError):
                    eng_unbound.fold_formula(FormulaExpr.attr("en_sym"))
                with self.assertRaises(UnknownSymbolError):
                    eng_unbound.fold_formula(
                        FormulaExpr.attr("totally_unknown")
                    )

                b_fb = (
                    SymbolRegistryBuilder.from_catalog(cat)
                    .register_char_field("en_sym", "hp")
                    .declare_fallback("third_party", 3)
                    .declare_fallback("dis_sym", 999)
                    .declare_fallback("en_sym", 888)
                )
                eng_fb = self._compile(b_fb, mode)
                self.assertEqual(
                    eng_fb.fold_formula(FormulaExpr.attr("third_party")),
                    FormulaExpr.const(3),
                )
                self.assertEqual(
                    eng_fb.fold_formula(
                        FormulaExpr.attr("third_party"),
                        fallbacks={"third_party": 11},
                    ),
                    FormulaExpr.const(11),
                )
                self.assertEqual(
                    eng_fb.fold_formula(
                        FormulaExpr.attr("dis_sym"), fallbacks={"dis_sym": 555}
                    ),
                    FormulaExpr.const(7),
                )
                self.assertEqual(
                    eng_fb.fold_formula(
                        FormulaExpr.attr("en_sym"), fallbacks={"en_sym": 555}
                    ),
                    FormulaExpr.attr("en_sym"),
                )
