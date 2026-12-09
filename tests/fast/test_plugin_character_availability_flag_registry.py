"""
角色可用性标记插件（plugins.character_availability_flag_registry）核心语义与双后端测试
==================================================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. 7 个 erArk 内置预设标记始终有效且无贡献者时启动期折叠为恒假；
2. 开放无冲突多插件共登与逻辑 OR 合并、多标记独立同时成立（非单调优先级层级）；
3. 派生组合标记、跨标记引用、环路拦截与多角色（actor/target/partner）求值；
4. GameState / TrackedGameState / RustGameState 载体等价、SymbolQuery 缓存复用与 ConditionFilter 索引。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel.read_views import Slot, TrackedGameState
from Script.Kernel.state import (
    Action,
    ActionStatus,
    Character,
    GameState,
    frozen_data,
    frozen_game,
)
from immutables import Map
from plugins.character_availability_flag_registry import (
    ABNORMAL_ATTIRE,
    HIGH_PRIORITY_ERRAND,
    IMMOBILIZED,
    IMPAIRED_CONSCIOUSNESS,
    OFF_ISLAND,
    PHYSIOLOGICAL_NEEDS,
    PRESET_FLAG_NAMES,
    PRESET_FLAGS,
    UNCONSCIOUS,
    AvailabilityFlagRegistry,
    CompiledAvailabilityFlags,
    all_flags_expr,
    any_flag_expr,
    flag_expr,
    flag_symbol,
    none_flags_expr,
)
from plugins.condition_filter import ConditionFilter
from plugins.expr import (
    BoolExpr,
    CyclicSymbolError,
    FormulaExpr,
    RoleResolver,
    SymbolRegistryBuilder,
)
from plugins.expr import _engine as es_engine
from tests.fast.base import FastTestCase

_CHAR_FIELDS = (
    "hp",
    "sleep_deep",
    "hunger",
    "attire",
    "region",
    "hypnosis_stage",
    "partner",
)
_SAMPLE_CHARS: dict[str, tuple[str, int, int, dict[str, Any]]] = {
    who: (act, start, dur, dict(zip(_CHAR_FIELDS, vals, strict=True)))
    for who, act, start, dur, vals in (
        (
            "alice",
            "rest",
            300,
            120,
            (0, True, 95, "undressed", "rhodes", "trance", "bob"),
        ),
        (
            "bob",
            "dispatch",
            320,
            60,
            (80, False, 20, "uniform", "off_island", "none", "carol"),
        ),
        (
            "carol",
            "idle",
            350,
            30,
            (90, False, 15, "uniform", "rhodes", "none", "alice"),
        ),
    )
}


def _make_py_state() -> GameState:
    """构造含多名不同受阻组合角色的只读 Python GameState 测试样本。"""
    return frozen_game(
        GameState(
            clock=360,
            characters=Map(
                {
                    who: Character(
                        action=Action(who, act, None, start, dur),
                        data=frozen_data(data),
                    )
                    for who, (act, start, dur, data) in _SAMPLE_CHARS.items()
                }
            ),
        )
    )


def _make_rust_state(mod: Any) -> Any:
    """构造与 _make_py_state 完全等价的 RustGameState 测试样本。"""
    return mod.RustGameState(
        360,
        {
            who: mod.RustCharacter(
                mod.RustAction(
                    who, act, None, start, dur, ActionStatus.IN_PROGRESS
                ),
                dict(data),
            )
            for who, (act, start, dur, data) in _SAMPLE_CHARS.items()
        },
        {},
        {},
    )


def _base_symbol_builder() -> SymbolRegistryBuilder:
    """构造注册示例底层 gameplay 符号的 SymbolRegistryBuilder。"""
    return (
        SymbolRegistryBuilder()
        .register_role("target")
        .register_role(
            "partner", source=RoleResolver.char_field("actor", "partner")
        )
        .register_char_field("hp", "hp", absent_value=100)
        .register_char_field("sleep_deep", "sleep_deep", absent_value=False)
        .register_char_field("hunger", "hunger", absent_value=0)
        .register_char_field("attire", "attire", absent_value="uniform")
        .register_char_field("region", "region", absent_value="rhodes")
        .register_char_field(
            "hypnosis_stage", "hypnosis_stage", absent_value="none"
        )
    )


def _build_demo_registry() -> AvailabilityFlagRegistry:
    """构造多插件无冲突共登、开放 OR 贡献与派生组合标记的完整测试注册表。"""
    hp_zero = BoolExpr.cmp("le", FormulaExpr.attr("hp"), FormulaExpr.const(0))
    hungry = BoolExpr.cmp(
        "ge", FormulaExpr.attr("hunger"), FormulaExpr.const(80)
    )
    return (
        AvailabilityFlagRegistry()
        .declare_flag(UNCONSCIOUS, owner_plugin="sleep")
        .declare_flag(UNCONSCIOUS, owner_plugin="combat")
        .contribute(
            UNCONSCIOUS,
            BoolExpr.callback("sleep_deep"),
            priority=5,
            plugin_id="sleep",
            description="深度睡眠",
        )
        .contribute(
            UNCONSCIOUS,
            hp_zero,
            priority=20,
            plugin_id="combat",
            description="生命归零",
        )
        .contribute(PHYSIOLOGICAL_NEEDS, hungry, plugin_id="hunger")
        .contribute(
            ABNORMAL_ATTIRE,
            BoolExpr.attr_eq("attire", "undressed"),
            plugin_id="clothing",
        )
        .contribute(
            OFF_ISLAND,
            BoolExpr.attr_eq("region", "off_island"),
            plugin_id="expedition",
        )
        .contribute(
            "hypnosis.trance",
            BoolExpr.attr_eq("hypnosis_stage", "trance"),
            plugin_id="hypnosis_core",
        )
        .declare_flag(
            "hypnosis.trance",
            display_name="催眠恍惚",
            description="处于浅层或深层催眠恍惚状态",
            owner_plugin="hypnosis_addon",
        )
        .contribute(
            IMPAIRED_CONSCIOUSNESS,
            flag_expr("hypnosis.trance"),
            plugin_id="hypnosis_core",
        )
        .declare_derived(
            "cannot_converse",
            any_flag_expr(UNCONSCIOUS, OFF_ISLAND),
            display_name="无法交谈",
            owner_plugin="dialogue",
        )
        .declare_derived(
            "fully_clear",
            none_flags_expr(
                PHYSIOLOGICAL_NEEDS,
                ABNORMAL_ATTIRE,
                IMPAIRED_CONSCIOUSNESS,
                UNCONSCIOUS,
                OFF_ISLAND,
            ),
            owner_plugin="scheduler",
        )
        .declare_derived(
            "unconscious_and_undressed",
            all_flags_expr(UNCONSCIOUS, ABNORMAL_ATTIRE),
            owner_plugin="scene",
        )
    )


class CharacterAvailabilityFlagRegistryTest(FastTestCase):
    """验证角色可用性标记预设折叠、开放共登、派生组合、多载体与规则索引在双后端的一致性。"""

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
        self,
        reg: AvailabilityFlagRegistry,
        builder: SymbolRegistryBuilder | None,
        mode: str,
    ) -> CompiledAvailabilityFlags:
        with self._mode_ctx(mode):
            compiled = reg.compile(builder)
        if mode == "rust":
            self.assertIsNotNone(compiled.engine._native)
        else:
            self.assertIsNone(compiled.engine._native)
        return compiled

    def test_seven_presets_fold_to_false_when_empty(self) -> None:
        """验证 7 个内置预设标记始终存在，无贡献者时启动期全量折叠为恒假且零读取状态。"""
        self.assertEqual(len(PRESET_FLAGS), 7)
        self.assertEqual(
            PRESET_FLAG_NAMES,
            (
                PHYSIOLOGICAL_NEEDS,
                IMMOBILIZED,
                HIGH_PRIORITY_ERRAND,
                ABNORMAL_ATTIRE,
                IMPAIRED_CONSCIOUSNESS,
                UNCONSCIOUS,
                OFF_ISLAND,
            ),
        )
        for mode in self._modes():
            with self.subTest(mode=mode):
                compiled = self._compile(AvailabilityFlagRegistry(), None, mode)
                self.assertEqual(compiled.flag_names(), PRESET_FLAG_NAMES)
                self.assertEqual(compiled.open_flag_names(), PRESET_FLAG_NAMES)
                self.assertEqual(compiled.derived_flag_names(), ())
                reads: set[Slot] = set()
                tracked = TrackedGameState(_make_py_state(), reads)
                for name in PRESET_FLAG_NAMES:
                    self.assertTrue(compiled.is_always_false(name))
                    self.assertIs(compiled.folded_const(name), False)
                    self.assertEqual(
                        compiled.compiled_expr(name), BoolExpr.const(False)
                    )
                    self.assertEqual(
                        compiled.symbol_expr(name), BoolExpr.const(False)
                    )
                    self.assertFalse(
                        compiled.is_flagged(tracked, "alice", name)
                    )
                self.assertEqual(
                    compiled.active_flags(tracked, "alice"), frozenset()
                )
                self.assertEqual(
                    compiled.evaluate(tracked, "alice"),
                    {name: False for name in PRESET_FLAG_NAMES},
                )
                self.assertEqual(reads, set())

                idx = compiled.build_rule_index(
                    [
                        (flag_expr(OFF_ISLAND), "only_off"),
                        (none_flags_expr(*PRESET_FLAG_NAMES), "all_clear"),
                    ]
                )
                self.assertEqual(idx.folded_false_count, 1)
                self.assertEqual(idx.rule_count, 1)
                q = compiled.engine.query(tracked, actor="alice")
                self.assertEqual(q.match_rules(idx), ["all_clear"])
                self.assertEqual(reads, set())

    def test_open_coregistration_independent_flags_and_derived(self) -> None:
        """验证多插件无冲突共登 OR 合并、多标记独立同时成立、派生组合与跨状态载体等价。"""
        native_mod = _native.load_native()
        for mode in self._modes():
            with self.subTest(mode=mode):
                reg = _build_demo_registry()
                trance_spec = reg.get("hypnosis.trance")
                self.assertIsNotNone(trance_spec)
                assert trance_spec is not None
                self.assertEqual(trance_spec.display_name, "催眠恍惚")
                self.assertEqual(
                    trance_spec.owners, ("hypnosis_core", "hypnosis_addon")
                )

                compiled = self._compile(reg, _base_symbol_builder(), mode)
                self.assertEqual(
                    compiled.compiled_expr(UNCONSCIOUS),
                    BoolExpr.or_(
                        BoolExpr.cmp(
                            "le", FormulaExpr.attr("hp"), FormulaExpr.const(0)
                        ),
                        BoolExpr.callback("sleep_deep"),
                    ),
                )
                self.assertEqual(
                    compiled.compiled_expr(OFF_ISLAND),
                    BoolExpr.attr_eq("region", "off_island"),
                )
                self.assertTrue(compiled.is_always_false(IMMOBILIZED))
                self.assertTrue(compiled.is_always_false(HIGH_PRIORITY_ERRAND))
                self.assertIsNone(compiled.folded_const(UNCONSCIOUS))

                reads: set[Slot] = set()
                states: list[tuple[str, Any]] = [
                    ("py", _make_py_state()),
                    ("tracked", TrackedGameState(_make_py_state(), reads)),
                ]
                if native_mod is not None:
                    states.append(("rust", _make_rust_state(native_mod)))

                alice_open = frozenset(
                    {
                        PHYSIOLOGICAL_NEEDS,
                        ABNORMAL_ATTIRE,
                        IMPAIRED_CONSCIOUSNESS,
                        UNCONSCIOUS,
                        "hypnosis.trance",
                    }
                )
                for st_name, st in states:
                    with self.subTest(state=st_name):
                        self.assertEqual(
                            compiled.active_flags(st, "alice"), alice_open
                        )
                        self.assertTrue(
                            compiled.is_flagged(
                                st, "alice", "unconscious_and_undressed"
                            )
                        )
                        self.assertTrue(
                            compiled.any_flagged(
                                st, "alice", (IMMOBILIZED, UNCONSCIOUS)
                            )
                        )
                        self.assertTrue(
                            compiled.all_flagged(
                                st, "alice", (UNCONSCIOUS, ABNORMAL_ATTIRE)
                            )
                        )
                        self.assertFalse(
                            compiled.all_flagged(
                                st, "alice", (UNCONSCIOUS, OFF_ISLAND)
                            )
                        )
                        self.assertEqual(
                            compiled.active_flags(
                                st, "bob", include_derived=True
                            ),
                            frozenset({OFF_ISLAND, "cannot_converse"}),
                        )
                        self.assertEqual(
                            compiled.active_flags(st, "carol"), frozenset()
                        )
                        self.assertTrue(
                            compiled.is_flagged(st, "carol", "fully_clear")
                        )

                        q = compiled.engine.query(
                            st, actor="alice", roles={"target": "bob"}
                        )
                        self.assertTrue(compiled.eval_flag(q, UNCONSCIOUS))
                        self.assertFalse(
                            compiled.eval_flag(q, UNCONSCIOUS, role="target")
                        )
                        self.assertTrue(
                            compiled.eval_flag(q, OFF_ISLAND, role="target")
                        )
                        self.assertTrue(
                            compiled.eval_flag(q, OFF_ISLAND, role="partner")
                        )
                        self.assertEqual(
                            compiled.eval_active_flags(q, role="target"),
                            frozenset({OFF_ISLAND}),
                        )
                        self.assertEqual(q.stats().callback_calls, 0)
                        self.assertGreater(q.stats().cache_hits, 0)
                self.assertGreater(len(reads), 0)

    def test_condition_filter_indexing_and_cycle_detection(self) -> None:
        """验证可用性标记无缝进入 ConditionFilter/CompiledRuleIndex 索引，且环路在编译期被拦截。"""
        for mode in self._modes():
            with self.subTest(mode=mode):
                reg = (
                    AvailabilityFlagRegistry()
                    .contribute(
                        OFF_ISLAND,
                        BoolExpr.attr_eq("region", "off_island"),
                        plugin_id="expedition",
                    )
                    .contribute(
                        ABNORMAL_ATTIRE,
                        BoolExpr.attr_eq("attire", "undressed"),
                        plugin_id="clothing",
                    )
                )
                compiled = self._compile(reg, _base_symbol_builder(), mode)
                rule_index = compiled.build_rule_index(
                    [
                        (
                            BoolExpr.and_(
                                flag_expr(OFF_ISLAND),
                                BoolExpr.not_(flag_expr(ABNORMAL_ATTIRE)),
                            ),
                            "off_island_normal_attire",
                        ),
                        (
                            BoolExpr.and_(
                                flag_expr(IMMOBILIZED), flag_expr(OFF_ISLAND)
                            ),
                            "dead_immobilized_rule",
                        ),
                        (
                            BoolExpr.and_(
                                compiled.compiled_expr(OFF_ISLAND),
                                BoolExpr.cmp(
                                    "ge",
                                    FormulaExpr.attr("hp"),
                                    FormulaExpr.const(50),
                                ),
                            ),
                            "expanded_attr_indexed",
                        ),
                    ]
                )
                self.assertEqual(rule_index.folded_false_count, 1)
                self.assertEqual(rule_index.rule_count, 2)

                st = _make_py_state()
                q_bob = compiled.engine.query(st, actor="bob")
                self.assertEqual(
                    set(q_bob.match_rules(rule_index)),
                    {"off_island_normal_attire", "expanded_attr_indexed"},
                )
                q_carol = compiled.engine.query(st, actor="carol")
                self.assertEqual(q_carol.match_rules(rule_index), [])

                conds, residual = compiled.compiled_expr(
                    OFF_ISLAND
                ).extract_conditions()
                self.assertEqual(len(conds), 1)
                self.assertIsNone(residual)
                cf = ConditionFilter.build([(conds, "off_island_direct")])
                self.assertEqual(
                    cf.match(q_bob.snapshot), ["off_island_direct"]
                )
                self.assertEqual(cf.match(q_carol.snapshot), [])

                cyc = (
                    AvailabilityFlagRegistry()
                    .contribute(IMMOBILIZED, flag_expr(UNCONSCIOUS))
                    .contribute(UNCONSCIOUS, flag_expr(IMMOBILIZED))
                )
                with self.assertRaises(CyclicSymbolError):
                    self._compile(cyc, SymbolRegistryBuilder(), mode)
                self.assertEqual(
                    flag_symbol(OFF_ISLAND), "availability.off_island"
                )
