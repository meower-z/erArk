"""
角色所在地点插件可选 expr 集成测试（test_plugin_character_location_expr_symbols）
================================================================================
验证 plugins.character_location 在启用 expr 时的字符作用域/特定地点全局符号绑定、
双后端（Rust/Python）与三类状态载体（GameState/TrackedGameState/RustGameState）等价求值、
启动期静态折叠、冻结快照隔离、消费侧回退缺省值与边界参数校验。
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel.read_views import Slot, TrackedGameState
from Script.Kernel.state import ActionStatus
from Script.Modules.plugins import MANIFESTS, ManifestExtensionEntry
from plugins import character_location
from plugins.character_location import (
    EMPTY_CATALOG,
    LOCATION_KEY,
    LOCATION_SYMBOL_NAMES,
    SYM_CAPACITY,
    SYM_HEADCOUNT,
    SYM_IS_FULL,
    SYM_LOCATION,
    SYM_REGION,
    SYM_REMAINING_CAPACITY,
    SYM_TAGS,
    LocationCatalog,
    LocationSpec,
    bind_expr_symbols,
    location_symbol_name,
)
from plugins.expr import (
    BoolExpr,
    FormulaExpr,
    SymbolEngine,
    SymbolRegistryBuilder,
)
from plugins.expr import _engine as es_engine
from tests.fast.kernel_toys import KernelTestCase, game
from tests.fast.test_plugin_character_location_catalog import (
    build_sample_catalog,
)


class CharacterLocationExprSymbolsTest(KernelTestCase):
    """验证 character_location 可选 expr 集成在双后端与三类状态载体上的正确性。"""

    def test_expr_symbols_integration_across_backends_and_state_carriers(
        self,
    ) -> None:
        """验证角色与特定地点符号在双后端与 GameState/Tracked/Rust 状态下的折叠与求值。"""
        cat = build_sample_catalog(frozen=False)
        native_mod = _native.load_native()
        modes: tuple[str, ...] = (
            ("rust", "python") if native_mod is not None else ("python",)
        )

        for mode in modes:
            ctx: AbstractContextManager[Any] = (
                mock.patch.object(es_engine, "_rust", None)
                if mode == "python"
                else nullcontext()
            )
            with self.subTest(mode=mode), ctx:
                builder = SymbolRegistryBuilder.from_catalog(MANIFESTS)
                builder.register_role("target")
                cat.bind_expr_symbols(
                    builder, include_locations=("dorm_101", "canteen")
                )
                cat.register(
                    f"added_later_{mode}",
                    region="late_zone",
                    tags=("late",),
                    capacity=1,
                )
                engine: SymbolEngine = builder.compile()

                self.assertEqual(
                    engine.fold_bool(
                        BoolExpr.attr_contains(
                            location_symbol_name("dorm_101", "tags"), "dorm"
                        )
                    ),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    engine.fold_bool(
                        BoolExpr.attr_eq(
                            location_symbol_name("dorm_101", "region"),
                            "west_wing",
                        )
                    ),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    engine.fold_bool(
                        BoolExpr.callback(
                            location_symbol_name("canteen", "is_full")
                        )
                    ),
                    BoolExpr.const(False),
                )

                py_state = character_location.rebuild_index(
                    game(
                        0,
                        {
                            "alice": 10,
                            "bob": 10,
                            "carol": 10,
                            "drifter": 10,
                            "stranger": 10,
                        },
                        {
                            "alice": {LOCATION_KEY: "dorm_101"},
                            "bob": {LOCATION_KEY: "dorm_101"},
                            "carol": {LOCATION_KEY: "canteen"},
                            "drifter": {},
                            "stranger": {LOCATION_KEY: f"added_later_{mode}"},
                        },
                    )
                )
                reads: set[Slot] = set()
                carriers: list[tuple[str, Any]] = [
                    ("py", py_state),
                    ("tracked", TrackedGameState(py_state, reads)),
                ]
                if native_mod is not None:
                    rust_chars = {
                        who: native_mod.RustCharacter(
                            native_mod.RustAction(
                                who,
                                "kernel.Idle",
                                None,
                                0,
                                10,
                                ActionStatus.IN_PROGRESS,
                            ),
                            dict(ch.data),
                        )
                        for who, ch in py_state.characters.items()
                    }
                    raw_idx = py_state.index[character_location.INDEX_KEY]
                    assert isinstance(raw_idx, Mapping)
                    rust_idx = {character_location.INDEX_KEY: dict(raw_idx)}
                    carriers.append(
                        (
                            "rust",
                            native_mod.RustGameState(
                                0, rust_chars, {}, rust_idx
                            ),
                        )
                    )

                expr_in_full_dorm = BoolExpr.and_(
                    BoolExpr.attr_eq(SYM_REGION, "west_wing"),
                    BoolExpr.attr_contains(SYM_TAGS, "dorm"),
                    BoolExpr.callback(SYM_IS_FULL),
                    BoolExpr.cmp(
                        "ge",
                        FormulaExpr.attr(SYM_HEADCOUNT),
                        FormulaExpr.const(2),
                    ),
                )
                expr_target_canteen = BoolExpr.and_(
                    BoolExpr.attr_eq(f"target:{SYM_LOCATION}", "canteen"),
                    BoolExpr.attr_contains(f"target:{SYM_TAGS}", "canteen"),
                    BoolExpr.not_(BoolExpr.callback(f"target:{SYM_IS_FULL}")),
                )
                expr_loc_dorm_full = BoolExpr.callback(
                    location_symbol_name("dorm_101", "is_full")
                )

                for label, st in carriers:
                    with self.subTest(carrier=label):
                        q = engine.query(
                            st, actor="alice", roles={"target": "carol"}
                        )
                        self.assertTrue(q.eval_bool(expr_in_full_dorm))
                        self.assertTrue(q.eval_bool(expr_target_canteen))
                        self.assertTrue(q.eval_bool(expr_loc_dorm_full))
                        self.assertEqual(q.resolve(SYM_CAPACITY), 2)
                        self.assertEqual(q.resolve(SYM_REMAINING_CAPACITY), 0)
                        self.assertEqual(
                            q.resolve(
                                location_symbol_name(
                                    "dorm_101", "remaining_capacity"
                                )
                            ),
                            0,
                        )
                        self.assertIsNone(
                            q.resolve(
                                location_symbol_name(
                                    "canteen", "remaining_capacity"
                                )
                            )
                        )

                        q_drifter = engine.query(st, actor="drifter")
                        self.assertIsNone(q_drifter.resolve(SYM_LOCATION))
                        self.assertIsNone(q_drifter.resolve(SYM_REGION))
                        self.assertEqual(q_drifter.resolve(SYM_TAGS), ())
                        self.assertEqual(q_drifter.resolve(SYM_HEADCOUNT), 0)
                        self.assertFalse(q_drifter.resolve(SYM_IS_FULL))

                        q_stranger = engine.query(st, actor="stranger")
                        self.assertIsNone(q_stranger.resolve(SYM_REGION))
                        self.assertEqual(q_stranger.resolve(SYM_TAGS), ())
                        self.assertFalse(q_stranger.resolve(SYM_IS_FULL))

                self.assertTrue(reads)

    def test_expr_symbols_fallbacks_none_catalog_and_validation(self) -> None:
        """验证无目录绑定、清单驱动静态回退折叠、非ASCII地点编码与非法参数校验。"""
        manifest = MANIFESTS.get("character_location")
        assert manifest is not None
        ext = manifest.extension("expr")
        assert ext is not None
        absent_vals = ext["absent_values"]
        assert isinstance(absent_vals, Mapping)
        self.assertEqual(set(absent_vals.keys()), set(LOCATION_SYMBOL_NAMES))

        b_none = bind_expr_symbols(SymbolRegistryBuilder(), None)
        eng_none = b_none.compile()
        st = character_location.rebuild_index(
            game(0, {"alice": 10}, {"alice": {LOCATION_KEY: "room_x"}})
        )
        q_none = eng_none.query(st, actor="alice")
        self.assertEqual(q_none.resolve(SYM_LOCATION), "room_x")
        self.assertIsNone(q_none.resolve(SYM_REGION))
        self.assertEqual(q_none.resolve(SYM_TAGS), ())
        self.assertEqual(q_none.resolve(SYM_HEADCOUNT), 1)
        self.assertFalse(q_none.resolve(SYM_IS_FULL))

        b_fb = SymbolRegistryBuilder().load_manifest_extensions(
            (
                ManifestExtensionEntry(
                    plugin_id="character_location",
                    enabled=False,
                    section=ext,
                ),
            )
        )
        eng_fb = b_fb.compile()
        self.assertEqual(
            eng_fb.fold_bool(BoolExpr.callback(SYM_IS_FULL)),
            BoolExpr.const(False),
        )
        self.assertEqual(
            eng_fb.fold_bool(BoolExpr.attr_contains(SYM_TAGS, "dorm")),
            BoolExpr.const(False),
        )
        self.assertEqual(
            eng_fb.fold_bool(BoolExpr.attr_eq(SYM_REGION, None)),
            BoolExpr.const(True),
        )
        self.assertEqual(
            eng_fb.fold_formula(FormulaExpr.attr(SYM_HEADCOUNT)),
            FormulaExpr.const(0),
        )
        b_enabled = bind_expr_symbols(
            SymbolRegistryBuilder().load_manifest_extensions(
                (
                    ManifestExtensionEntry(
                        plugin_id="character_location",
                        enabled=True,
                        section=ext,
                    ),
                )
            ),
            EMPTY_CATALOG,
        )
        self.assertIsNotNone(b_enabled.compile())

        unicode_cat = LocationCatalog.from_specs(
            (
                LocationSpec("客厅", "住宅区", frozenset(("lounge",)), 2),
                LocationSpec("north-hall", "wing_a", frozenset(("corridor",))),
                LocationSpec("floor1.room2", "wing_a", frozenset(("dorm",)), 1),
                LocationSpec("u_raw", "wing_b", frozenset(("lab",)), 3),
            )
        )
        b_uni = bind_expr_symbols(
            SymbolRegistryBuilder(), unicode_cat, include_locations=True
        )
        eng_uni = b_uni.compile()
        st_uni = character_location.rebuild_index(
            game(0, {"alice": 10}, {"alice": {LOCATION_KEY: "客厅"}})
        )
        q_uni = eng_uni.query(st_uni, actor="alice")
        self.assertEqual(
            q_uni.resolve(location_symbol_name("客厅", "region")), "住宅区"
        )
        self.assertEqual(
            q_uni.resolve(location_symbol_name("客厅", "headcount")), 1
        )
        self.assertEqual(
            q_uni.resolve(location_symbol_name("floor1.room2", "capacity")), 1
        )
        self.assertNotEqual(
            location_symbol_name("u_raw", "region"),
            location_symbol_name("客厅", "region"),
        )

        b_err = SymbolRegistryBuilder()
        bad_any: Any = "not_a_builder"
        with self.assertRaises(TypeError):
            bind_expr_symbols(bad_any, EMPTY_CATALOG)
        with self.assertRaises(TypeError):
            bind_expr_symbols(b_err, bad_any)
        with self.assertRaises(TypeError):
            bind_expr_symbols(b_err, EMPTY_CATALOG, include_locations=bad_any)
        with self.assertRaises(KeyError):
            bind_expr_symbols(
                b_err, EMPTY_CATALOG, include_locations=("no_such_room",)
            )
        with self.assertRaises(ValueError):
            location_symbol_name("room_a", "bad.field")
        for bad_falsy in ("", b"", bytearray(), 0, False, None):
            bad_specs: Any = bad_falsy
            with self.assertRaises(TypeError):
                LocationCatalog(bad_specs)
