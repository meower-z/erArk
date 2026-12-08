"""
表达式符号插件（plugins.expr_symbols）角色槽位、运行时状态桥接与缓存测试
====================================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. 可扩展角色槽位（actor/explicit/global_field/index_field/char_field/callback/环路/缺失）；
2. 多状态载体直读（GameState/RustGameState/TrackedGameState）与全数据源覆盖；
3. 子表达式折叠、角色重绑定与环路拦截；
4. 受追踪 Python 逃生舱元数据、原样异常透传及跨规则单次查询记忆化。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from fractions import Fraction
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
from plugins.expr_symbols import (
    CyclicSymbolError,
    MissingRoleError,
    RoleResolver,
    SymbolEngine,
    SymbolRegistryBuilder,
    SymbolScopeError,
    TrackedCallbackInfo,
    UnknownRoleError,
)
from plugins.expr_symbols import _engine as es_engine
from plugins.pure_expr import BoolExpr, FormulaExpr
from tests.fast.base import FastTestCase


class _CustomBoomError(RuntimeError):
    """用于验证受追踪 Python 回调异常原样透传的自定义异常。"""


def _make_py_state() -> GameState:
    return frozen_game(
        GameState(
            clock=240,
            characters=Map(
                {
                    "alice": Character(
                        action=Action(
                            "alice",
                            "study",
                            None,
                            200,
                            60,
                            status=ActionStatus.IN_PROGRESS,
                        ),
                        data=frozen_data(
                            {
                                "stats": {"hp": 80, "bonus": Fraction(3, 2)},
                                "zone": "lab",
                                "tags": ("focus", "ready"),
                                "partner": "bob",
                            }
                        ),
                    ),
                    "bob": Character(
                        action=Action(
                            "bob",
                            "rest",
                            None,
                            210,
                            40,
                            status=ActionStatus.INTERRUPTED,
                            interrupted_at=230,
                            end_settled=True,
                        ),
                        data=frozen_data(
                            {
                                "stats": {"hp": 25, "bonus": Fraction(1, 2)},
                                "zone": "dorm",
                                "tags": ("calm",),
                                "partner": "ghost",
                            }
                        ),
                    ),
                }
            ),
            data=frozen_data(
                {"leader": "bob", "weather": "rain", "nested": {"tier": 3}}
            ),
            index=frozen_data({"focus_who": "alice", "rank": 5}),
        )
    )


def _make_rust_state(mod: Any) -> Any:
    a_act = mod.RustAction("alice", "study", None, 200, 60, "in_progress")
    b_act = mod.RustAction(
        "bob", "rest", None, 210, 40, "interrupted", 230, True
    )
    return mod.RustGameState(
        240,
        {
            "alice": mod.RustCharacter(
                a_act,
                {
                    "stats": {"hp": 80, "bonus": Fraction(3, 2)},
                    "zone": "lab",
                    "tags": ("focus", "ready"),
                    "partner": "bob",
                },
            ),
            "bob": mod.RustCharacter(
                b_act,
                {
                    "stats": {"hp": 25, "bonus": Fraction(1, 2)},
                    "zone": "dorm",
                    "tags": ("calm",),
                    "partner": "ghost",
                },
            ),
        },
        {"leader": "bob", "weather": "rain", "nested": {"tier": 3}},
        {"focus_who": "alice", "rank": 5},
    )


class ExprSymbolsRuntimeTest(FastTestCase):
    """验证可扩展角色、状态桥接、子表达式与单查询记忆化在双后端的严格等价性。"""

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
            return builder.compile()

    def test_extensible_roles_cycles_and_missing_policies(self) -> None:
        """验证显式/全局/索引/级联/回调角色槽位、环路拦截、作用域校验与缺失策略。"""
        for mode in self._modes():
            with self.subTest(mode=mode):
                cyc = (
                    SymbolRegistryBuilder()
                    .register_role(
                        "r1", source=RoleResolver.char_field("r2", "p")
                    )
                    .register_role(
                        "r2", source=RoleResolver.char_field("r1", "p")
                    )
                )
                with self.assertRaises(CyclicSymbolError):
                    self._compile(cyc, mode)

                b = (
                    SymbolRegistryBuilder()
                    .register_role("target")
                    .register_role(
                        "leader", source=RoleResolver.global_field("leader")
                    )
                    .register_role(
                        "focused", source=RoleResolver.index_field("focus_who")
                    )
                    .register_role(
                        "partner",
                        source=RoleResolver.char_field("actor", "partner"),
                    )
                    .register_role(
                        "opt_partner",
                        source=RoleResolver.char_field("target", "partner"),
                        allow_missing=True,
                    )
                    .register_role(
                        "cb_role",
                        callback=lambda _gs: "alice",
                        callback_name="pick_alice",
                        owner_plugin="demo",
                        reason="test role cb",
                    )
                    .register_char_field("hp", ("stats", "hp"), absent_value=-1)
                    .register_global_field(
                        "weather", "weather", absent_value=""
                    )
                )
                eng = self._compile(b, mode)
                self.assertIn("leader", eng.roles())
                self.assertEqual(
                    eng.tracked_callbacks(),
                    (
                        TrackedCallbackInfo(
                            "cb_role",
                            "pick_alice",
                            "role",
                            "demo",
                            None,
                            "test role cb",
                        ),
                    ),
                )
                q = eng.query(
                    _make_py_state(), actor="alice", roles={"target": "bob"}
                )
                self.assertEqual(q.resolve_role("leader"), "bob")
                self.assertEqual(q.resolve_role("focused"), "alice")
                self.assertEqual(q.resolve_role("partner"), "bob")
                self.assertIsNone(q.resolve_role("opt_partner"))
                self.assertEqual(q.resolve_role("cb_role"), "alice")
                self.assertEqual(q.resolve("hp"), 80)
                self.assertEqual(q.resolve("target:hp"), 25)
                self.assertEqual(q.resolve("leader:hp"), 25)
                self.assertEqual(q.resolve("focused:hp"), 80)
                self.assertEqual(q.resolve("partner:hp"), 25)
                self.assertEqual(q.resolve("opt_partner:hp"), -1)
                self.assertEqual(q.resolve("cb_role:hp"), 80)
                self.assertEqual(q.callback_counts(), {"pick_alice": 1})

                with self.assertRaises(UnknownRoleError):
                    eng.fold_formula(FormulaExpr.attr("nope:hp"))
                with self.assertRaises(SymbolScopeError):
                    eng.fold_bool(BoolExpr.attr_eq("actor:weather", "rain"))

                q_missing = eng.query(_make_py_state(), actor="alice")
                with self.assertRaises(MissingRoleError):
                    q_missing.resolve("target:hp")

    def test_runtime_states_sub_exprs_callbacks_and_memoization(self) -> None:
        """验证多状态载体直读、子表达式折叠与重绑定、回调异常透传与单查询跨路径记忆化。"""
        native_mod = _native.load_native()
        for mode in self._modes():
            with self.subTest(mode=mode):
                cyc = (
                    SymbolRegistryBuilder()
                    .register_bool_expr(
                        "a", BoolExpr.callback("b"), absent_value=False
                    )
                    .register_bool_expr(
                        "b", BoolExpr.callback("a"), absent_value=False
                    )
                )
                with self.assertRaises(CyclicSymbolError):
                    self._compile(cyc, mode)

                cb_hits = 0

                def _expensive(_gs: Any, who: str | None) -> bool:
                    nonlocal cb_hits
                    cb_hits += 1
                    return who == "alice"

                def _boom(_gs: Any, _who: str | None) -> Fraction:
                    raise _CustomBoomError("boom-from-cb")

                b = (
                    SymbolRegistryBuilder()
                    .register_role("target")
                    .register_const("k2", 2, absent_value=0)
                    .register_char_field("hp", ("stats", "hp"), absent_value=0)
                    .register_char_field(
                        "bonus", ("stats", "bonus"), absent_value=Fraction(0, 1)
                    )
                    .register_char_action(
                        "act_id", "action_id", absent_value=""
                    )
                    .register_char_action(
                        "act_elapsed", "elapsed", absent_value=0
                    )
                    .register_char_action(
                        "act_settled", "end_settled", absent_value=False
                    )
                    .register_global_field(
                        "tier", ("nested", "tier"), absent_value=0
                    )
                    .register_index_field("rank", "rank", absent_value=0)
                    .register_clock("now", absent_value=0)
                    .register_formula_expr(
                        "folded_sub",
                        FormulaExpr.mul(
                            FormulaExpr.attr("k2"), FormulaExpr.const(5)
                        ),
                        scope="global",
                        absent_value=0,
                    )
                    .register_formula_expr(
                        "eff_hp",
                        FormulaExpr.add(
                            FormulaExpr.attr("hp"), FormulaExpr.attr("tier")
                        ),
                        scope="character",
                        absent_value=0,
                    )
                    .register_bool_expr(
                        "is_strong",
                        BoolExpr.cmp(
                            "ge",
                            FormulaExpr.attr("eff_hp"),
                            FormulaExpr.const(50),
                        ),
                        scope="character",
                        absent_value=False,
                    )
                    .register_bool_callback(
                        "exp_ok",
                        _expensive,
                        owner_plugin="test",
                        reason="memo check",
                        absent_value=False,
                    )
                    .register_formula_callback("boom_f", _boom, absent_value=0)
                )
                eng = self._compile(b, mode)
                self.assertEqual(
                    eng.fold_formula(FormulaExpr.attr("folded_sub")),
                    FormulaExpr.const(10),
                )
                self.assertEqual(len(eng.tracked_callbacks()), 2)

                reads: set[Slot] = set()
                states: list[tuple[str, Any]] = [
                    ("py", _make_py_state()),
                    ("tracked", TrackedGameState(_make_py_state(), reads)),
                ]
                if native_mod is not None:
                    states.append(("rust", _make_rust_state(native_mod)))

                rule_idx = eng.build_rule_index(
                    [
                        (
                            BoolExpr.and_(
                                BoolExpr.callback("exp_ok"),
                                BoolExpr.cmp(
                                    "gt",
                                    FormulaExpr.attr("eff_hp"),
                                    FormulaExpr.const(70),
                                ),
                            ),
                            "hit",
                        )
                    ]
                )
                for st_name, st in states:
                    with self.subTest(state=st_name):
                        cb_hits = 0
                        q = eng.query(
                            st, actor="alice", roles={"target": "bob"}
                        )
                        self.assertEqual(q.resolve("act_id"), "study")
                        self.assertEqual(q.resolve("target:act_elapsed"), 20)
                        self.assertTrue(q.resolve_bool("target:act_settled"))
                        self.assertEqual(q.resolve("now"), 240)
                        self.assertEqual(q.resolve("rank"), 5)
                        self.assertEqual(q.resolve("bonus"), Fraction(3, 2))
                        self.assertEqual(
                            q.resolve_number("eff_hp"), Fraction(83, 1)
                        )
                        self.assertEqual(
                            q.resolve_number("target:eff_hp"), Fraction(28, 1)
                        )
                        self.assertTrue(q.resolve_bool("is_strong"))
                        self.assertFalse(q.resolve_bool("target:is_strong"))
                        self.assertEqual(q.stats().callback_calls, 0)

                        self.assertEqual(q.match_rules(rule_idx), ["hit"])
                        self.assertTrue(
                            q.eval_bool(BoolExpr.callback("exp_ok"))
                        )
                        self.assertTrue(
                            BoolExpr.callback("exp_ok").eval(q.snapshot)
                        )
                        self.assertEqual(cb_hits, 1)
                        self.assertEqual(q.callback_counts(), {"exp_ok": 1})
                        self.assertGreaterEqual(q.stats().cache_hits, 3)

                        with self.assertRaises(_CustomBoomError):
                            q.eval_formula(FormulaExpr.callback("boom_f"))
                self.assertGreater(len(reads), 0)
