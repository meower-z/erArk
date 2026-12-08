"""
角色可用性标记插件（plugins.character_availability_flag_registry）清单折叠与边界守卫测试
=====================================================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. 真实 plugin.toml 清单扩展与全局 MANIFESTS 零冲突绑定；
2. 贡献插件禁用或本插件自身禁用时，下游引用零导入零磁盘自动折叠为恒假；
3. 名称校验、冲突拒绝、短名/错字不可被短路掩盖、未绑定引擎拦截与不可变副本隔离。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel.state import (
    Action,
    Character,
    GameState,
    frozen_data,
    frozen_game,
)
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    MANIFESTS,
    ManifestCatalog,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    register_discovered_plugins,
)
from immutables import Map
from plugins.character_availability_flag_registry import (
    ABNORMAL_ATTIRE,
    IMMOBILIZED,
    OFF_ISLAND,
    PRESET_FLAG_NAMES,
    UNCONSCIOUS,
    AvailabilityFlagError,
    AvailabilityFlagRegistry,
    CompiledAvailabilityFlags,
    FlagConflictError,
    FlagContribution,
    FlagSpec,
    InvalidFlagNameError,
    UnknownFlagError,
    all_flags_expr,
    any_flag_expr,
    flag_expr,
    flag_ref,
    none_flags_expr,
    validate_flag_name,
)
from plugins.expr_symbols import (
    DuplicateSymbolError,
    SymbolEngine,
    SymbolRegistryBuilder,
    UnknownRoleError,
    UnknownSymbolError,
)
from plugins.expr_symbols import _engine as es_engine
from plugins.pure_expr import BoolExpr
from tests.fast.base import FastTestCase


def _write_manifest(plugin_dir: Path, content: str) -> Path:
    """在指定临时插件目录写入 plugin.toml 清单。"""
    plugin_dir.mkdir(parents=True, exist_ok=True)
    path = plugin_dir / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _tiny_state() -> GameState:
    """构造最小只读 GameState 测试样本。"""
    return frozen_game(
        GameState(
            clock=10,
            characters=Map(
                {
                    "a": Character(
                        action=Action("a", "idle", None, 0, 10),
                        data=frozen_data({"flag_on": True}),
                    )
                }
            ),
        )
    )


class CharacterAvailabilityFlagRegistryEdgeTest(FastTestCase):
    """验证禁用折叠、真实清单零冲突集成以及边界校验与对抗用例。"""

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

    def _compile_engine(
        self, builder: SymbolRegistryBuilder, mode: str
    ) -> SymbolEngine:
        with self._mode_ctx(mode):
            return builder.compile()

    def test_real_manifest_binding_and_disabled_plugin_folding(self) -> None:
        """验证本插件真实清单与全局 MANIFESTS 无冲突绑定，且自身或贡献插件禁用时均折叠为恒假。"""
        never_avail_mod = "plugins._never_imported_avail_plugin.plugin"
        never_sleep_mod = "plugins._never_imported_sleep_contrib.plugin"
        never_hypno_mod = "plugins._never_imported_hypno_custom.plugin"
        for mod in (never_avail_mod, never_sleep_mod, never_hypno_mod):
            self.assertNotIn(mod, sys.modules)

        real_toml = (
            Path(__file__).resolve().parents[2]
            / "plugins"
            / "character_availability_flag_registry"
            / MANIFEST_FILENAME
        ).read_text(encoding="utf-8")
        opt_avail_toml = real_toml.replace(
            'package = "plugins.character_availability_flag_registry"',
            'package = "plugins._never_imported_avail_plugin"\n'
            "[python.optional]\n"
            f'modules = ["{never_avail_mod}"]\n'
            "default_enabled = false",
        )

        reg_opt = PluginRegistry()
        cat = ManifestCatalog()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "expr_symbols",
                'id = "expr_symbols"\nversion = "0.1.0"\ndisplay_name = "ES"\n'
                '[python]\npackage = "plugins.expr_symbols"\n',
            )
            _write_manifest(
                root / "character_availability_flag_registry", opt_avail_toml
            )
            _write_manifest(
                root / "sleep_contrib",
                'id = "sleep_contrib"\nversion = "0.1.0"\ndisplay_name = "Sleep"\n'
                '[python]\npackage = "plugins._never_imported_sleep_contrib"\n'
                f'[python.optional]\nmodules = ["{never_sleep_mod}"]\ndefault_enabled = false\n'
                "[extensions.expr_symbols.absent_values]\n"
                "sleep_deep = false\n"
                "[extensions.expr_symbols.scopes]\n"
                'sleep_deep = "character"\n',
            )
            _write_manifest(
                root / "hypno_custom",
                'id = "hypno_custom"\nversion = "0.1.0"\ndisplay_name = "Hypno"\n'
                '[python]\npackage = "plugins._never_imported_hypno_custom"\n'
                f'[python.optional]\nmodules = ["{never_hypno_mod}"]\ndefault_enabled = false\n'
                "[extensions.expr_symbols.absent_values]\n"
                '"availability.hypnosis.trance" = false\n'
                "[extensions.expr_symbols.scopes]\n"
                '"availability.hypnosis.trance" = "character"\n',
            )
            register_discovered_plugins(root, reg_opt, catalog=cat, strict=True)
            session = PluginSession(
                reg_opt, PluginStore(Path(tmp) / "sel.json"), cat
            )

        for mode in self._modes():
            with self.subTest(mode=mode):
                with mock.patch.object(
                    os, "walk", side_effect=AssertionError("禁止触碰磁盘")
                ):
                    b_real = SymbolRegistryBuilder.from_catalog(MANIFESTS)
                flags_real = AvailabilityFlagRegistry()
                flags_real.bind_to_builder(b_real)
                eng_real = self._compile_engine(b_real, mode)
                compiled_real = CompiledAvailabilityFlags.from_engine(
                    flags_real, eng_real
                )
                for name in PRESET_FLAG_NAMES:
                    self.assertTrue(compiled_real.is_always_false(name))

                with mock.patch.object(
                    os, "walk", side_effect=AssertionError("禁止触碰磁盘")
                ):
                    b_disabled_all = SymbolRegistryBuilder.from_session(session)
                b_disabled_all.register_role("target")
                eng_disabled_all = self._compile_engine(b_disabled_all, mode)
                for name in PRESET_FLAG_NAMES:
                    self.assertEqual(
                        eng_disabled_all.fold_bool(flag_expr(name)),
                        BoolExpr.const(False),
                    )
                    self.assertEqual(
                        eng_disabled_all.fold_bool(
                            flag_expr(name, role="target")
                        ),
                        BoolExpr.const(False),
                    )
                self.assertEqual(
                    eng_disabled_all.fold_bool(flag_expr("hypnosis.trance")),
                    BoolExpr.const(False),
                )
                self.assertEqual(
                    eng_disabled_all.fold_bool(
                        none_flags_expr(UNCONSCIOUS, OFF_ISLAND)
                    ),
                    BoolExpr.const(True),
                )

                with self.assertRaises(DuplicateSymbolError):
                    b_bad = SymbolRegistryBuilder.from_catalog(cat)
                    AvailabilityFlagRegistry().bind_to_builder(b_bad)

                sel_avail_on = PluginSelection(
                    enabled={"character_availability_flag_registry": True}
                )
                b_contrib_off = SymbolRegistryBuilder.from_catalog(
                    cat, sel_avail_on
                )
                flags_contrib_off = AvailabilityFlagRegistry()
                flags_contrib_off.contribute(
                    UNCONSCIOUS,
                    BoolExpr.callback("sleep_deep"),
                    plugin_id="sleep_bridge",
                )
                flags_contrib_off.bind_to_builder(b_contrib_off)
                eng_contrib_off = self._compile_engine(b_contrib_off, mode)
                compiled_contrib_off = CompiledAvailabilityFlags.from_engine(
                    flags_contrib_off, eng_contrib_off
                )
                self.assertTrue(
                    compiled_contrib_off.is_always_false(UNCONSCIOUS)
                )
                self.assertEqual(
                    compiled_contrib_off.compiled_expr(UNCONSCIOUS),
                    BoolExpr.const(False),
                )

        for mod in (never_avail_mod, never_sleep_mod, never_hypno_mod):
            self.assertNotIn(mod, sys.modules)

    def test_boundary_validation_conflicts_and_typos_rejected(self) -> None:
        """验证非法标记名、类型错误、开放/派生冲突、短名错字与未绑定引擎均严格报错。"""
        for bad_name in (
            "",
            "OffIsland",
            "off-island",
            ".off_island",
            "off_island.",
            "a..b",
            "a:b",
            "1bad",
            " off_island",
            "availability",
            "availability.off_island",
        ):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(InvalidFlagNameError):
                    validate_flag_name(bad_name)

        with self.assertRaises(TypeError):
            validate_flag_name(123)
        self.assertEqual(flag_ref(OFF_ISLAND), "availability.off_island")
        self.assertEqual(
            flag_ref(OFF_ISLAND, role="target"),
            "target:availability.off_island",
        )
        self.assertEqual(any_flag_expr(), BoolExpr.const(False))
        self.assertEqual(all_flags_expr(), BoolExpr.const(True))
        self.assertEqual(none_flags_expr(), BoolExpr.const(True))
        self.assertEqual(
            any_flag_expr(OFF_ISLAND),
            BoolExpr.callback("availability.off_island"),
        )
        self.assertEqual(
            all_flags_expr(OFF_ISLAND),
            BoolExpr.callback("availability.off_island"),
        )
        self.assertEqual(
            none_flags_expr(OFF_ISLAND),
            BoolExpr.not_(BoolExpr.callback("availability.off_island")),
        )

        reg = AvailabilityFlagRegistry()
        with self.assertRaises(FlagConflictError):
            reg.declare_derived(OFF_ISLAND, BoolExpr.const(False))
        reg.declare_derived(
            "busy_any",
            any_flag_expr(UNCONSCIOUS, IMMOBILIZED),
            owner_plugin="p1",
        )
        reg.declare_derived(
            "busy_any",
            any_flag_expr(UNCONSCIOUS, IMMOBILIZED),
            display_name="任意忙碌",
            owner_plugin="p2",
        )
        with self.assertRaises(FlagConflictError):
            reg.declare_derived("busy_any", flag_expr(OFF_ISLAND))
        with self.assertRaises(FlagConflictError):
            reg.declare_flag("busy_any")
        with self.assertRaises(FlagConflictError):
            reg.contribute("busy_any", BoolExpr.const(True))

        bad_clause: Any = True
        with self.assertRaises(TypeError):
            reg.contribute(OFF_ISLAND, bad_clause)
        with self.assertRaises(TypeError):
            reg.contribute(OFF_ISLAND, BoolExpr.const(True), priority=True)
        with self.assertRaises(AvailabilityFlagError):
            reg.declare_flag("custom_a", owner_plugin=" ")
        with self.assertRaises(TypeError):
            FlagContribution(clause=BoolExpr.const(True), order=-1)
        with self.assertRaises(FlagConflictError):
            FlagSpec(
                name="bad_derived",
                symbol="availability.bad_derived",
                kind="derived",
                preset=True,
                derived_expr=BoolExpr.const(False),
            )

        cloned = reg.copy()
        cloned.declare_flag("only_in_clone")
        self.assertNotIn("only_in_clone", reg)
        self.assertIn("only_in_clone", cloned)

        for mode in self._modes():
            with self.subTest(mode=mode):
                unbound_eng = self._compile_engine(
                    SymbolRegistryBuilder(), mode
                )
                with self.assertRaises(AvailabilityFlagError):
                    CompiledAvailabilityFlags.from_engine(reg, unbound_eng)

                b = SymbolRegistryBuilder().register_char_field(
                    "flag_on", "flag_on", absent_value=False
                )
                r2 = AvailabilityFlagRegistry()
                r2.contribute(
                    UNCONSCIOUS, BoolExpr.callback("flag_on"), plugin_id="p"
                )
                r2.bind_to_builder(b)
                b.contribute_union(
                    "availability.off_island",
                    BoolExpr.const(True),
                    plugin_id="external_union",
                )
                eng = self._compile_engine(b, mode)
                compiled = CompiledAvailabilityFlags.from_engine(r2, eng)

                st = _tiny_state()
                self.assertEqual(
                    compiled.compiled_expr(OFF_ISLAND), BoolExpr.const(False)
                )
                self.assertFalse(compiled.is_flagged(st, "a", OFF_ISLAND))
                self.assertTrue(compiled.is_always_false(OFF_ISLAND))
                from_iter = CompiledAvailabilityFlags.from_engine(
                    r2.specs(), eng
                )
                self.assertTrue(from_iter.is_flagged(st, "a", UNCONSCIOUS))
                with self.assertRaises(FlagConflictError):
                    CompiledAvailabilityFlags.from_engine(
                        (compiled.spec(OFF_ISLAND), compiled.spec(OFF_ISLAND)),
                        eng,
                    )
                with self.assertRaises(UnknownFlagError):
                    compiled.is_flagged(st, "a", "typo_flag")
                with self.assertRaises(UnknownFlagError):
                    compiled.any_flagged(st, "a", (UNCONSCIOUS, "typo_flag"))
                with self.assertRaises(UnknownFlagError):
                    compiled.all_flagged(
                        st, "a", (ABNORMAL_ATTIRE, "typo_flag")
                    )
                with self.assertRaises(TypeError):
                    compiled.active_flags(st, "a", flags=OFF_ISLAND)
                with self.assertRaises(UnknownRoleError):
                    compiled.symbol_expr(OFF_ISLAND, role="missing_role")
                with self.assertRaises(UnknownSymbolError):
                    compiled.engine.fold_bool(flag_expr("never_registered"))
                with self.assertRaises(TypeError):
                    _mut: Any = compiled.specs
                    _mut["x"] = compiled.spec(OFF_ISLAND)
