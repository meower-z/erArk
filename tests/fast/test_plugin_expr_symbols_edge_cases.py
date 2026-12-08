"""
表达式符号插件（plugins.expr_symbols）边界与审查回归测试
======================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. 角色子表达式中的显式 actor: 前缀在跨角色调用时保持锚定 actor；
2. 回调角色与 Scalar 公式操作数不被 0*x/同分支折叠消去，And/Or 保留短路前非全函数项；
3. set/frozenset 容器归一化按确定性规范排序，拒绝尾随换行符的非法符号与角色名；
4. _query/_role/eval_predicate/__tag__ 等合法符号名在查询与规则匹配中无代理名碰撞。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from fractions import Fraction
from typing import Any
from unittest import mock

from Script.Kernel import _native
from Script.Kernel.state import (
    Action,
    ActionStatus,
    Character,
    GameState,
    frozen_data,
    frozen_game,
)
from Script.Modules.plugins import FrozenMapping, ManifestExtensionEntry
from immutables import Map
from plugins.expr_symbols import (
    ExprSymbolsError,
    RoleResolver,
    SymbolEngine,
    SymbolRegistryBuilder,
    normalize_symbol_value,
    validate_role_name,
    validate_symbol_name,
)
import plugins.expr_symbols._engine as es_engine
from plugins.pure_expr import BoolExpr, FormulaExpr
from tests.fast.base import FastTestCase


def _make_state(chars: dict[str, dict[str, Any]]) -> GameState:
    char_map: dict[str, Character] = {}
    for cid, cdata in chars.items():
        act = Action(
            who=cid,
            action_id="idle",
            action_data=None,
            start=0,
            duration=10,
            status=ActionStatus.IN_PROGRESS,
            interrupted_at=None,
            end_settled=False,
        )
        char_map[cid] = Character(action=act, data=frozen_data(cdata))
    return frozen_game(
        GameState(
            clock=0,
            characters=Map(char_map),
            data=frozen_data({}),
            index=frozen_data({}),
        )
    )


class ExprSymbolsEdgeCasesTest(FastTestCase):
    """验证跨角色锚定、全函数守卫、集合确定性、换行校验与代理无碰撞。"""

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

    def test_sub_expr_preserves_explicit_actor_prefix_under_other_roles(
        self,
    ) -> None:
        """验证角色子表达式内的显式 actor: 前缀在 target: 调用下仍解析为 actor。"""
        state = _make_state({"alice": {"hp": 40}, "bob": {"hp": 90}})
        for mode in self._modes():
            with self.subTest(mode=mode):
                b = (
                    SymbolRegistryBuilder()
                    .register_role("target", source=RoleResolver.explicit())
                    .register_char_field("hp", "hp", absent_value=0)
                    .register_bool_expr(
                        "stronger_than_actor",
                        BoolExpr.cmp(
                            "gt",
                            FormulaExpr.attr("hp"),
                            FormulaExpr.attr("actor:hp"),
                        ),
                        absent_value=False,
                    )
                    .register_formula_expr(
                        "hp_diff_from_actor",
                        FormulaExpr.sub(
                            FormulaExpr.attr("hp"),
                            FormulaExpr.attr("actor:hp"),
                        ),
                        absent_value=0,
                    )
                )
                eng = self._compile(b, mode)
                q = eng.query(state, actor="alice", roles={"target": "bob"})
                self.assertTrue(q.resolve_bool("target:stronger_than_actor"))
                self.assertFalse(q.resolve_bool("stronger_than_actor"))
                self.assertEqual(
                    q.resolve_number("target:hp_diff_from_actor"), Fraction(50)
                )
                self.assertEqual(
                    q.resolve_number("hp_diff_from_actor"), Fraction(0)
                )

    def test_totality_guards_role_callbacks_scalar_formulas_and_logic_order(
        self,
    ) -> None:
        """验证回调角色、Scalar 公式与短路前非全函数项在折叠中不被错误消去。"""
        state = _make_state(
            {"alice": {"hp": 10, "mood": "calm"}, "bob": {"hp": 20}}
        )
        for mode in self._modes():
            with self.subTest(mode=mode):
                role_calls = 0
                cb_calls = 0

                def pick_dyn(_g: Any) -> str:
                    nonlocal role_calls
                    role_calls += 1
                    return "bob"

                def guard_cb(_g: Any, _w: str | None) -> bool:
                    nonlocal cb_calls
                    cb_calls += 1
                    return True

                off = ManifestExtensionEntry(
                    plugin_id="off_mod",
                    enabled=False,
                    section=FrozenMapping(
                        {"absent_values": FrozenMapping({"off_flag": False})}
                    ),
                )
                b = (
                    SymbolRegistryBuilder()
                    .load_manifest_extensions((off,))
                    .register_role(
                        "dyn_role",
                        source=RoleResolver.callback(pick_dyn, name="pick_dyn"),
                    )
                    .register_char_field("hp", "hp", absent_value=0)
                    .register_char_field(
                        "mood", "mood", kind="scalar", absent_value="calm"
                    )
                    .register_bool_callback(
                        "guard_cb",
                        guard_cb,
                        absent_value=False,
                        callback_name="guard_cb",
                    )
                )
                eng = self._compile(b, mode)

                mul_role = eng.fold_formula(
                    FormulaExpr.mul(
                        FormulaExpr.const(0), FormulaExpr.attr("dyn_role:hp")
                    )
                )
                self.assertNotEqual(mul_role, FormulaExpr.const(0))

                mul_scalar = eng.fold_formula(
                    FormulaExpr.mul(
                        FormulaExpr.const(0), FormulaExpr.attr("mood")
                    )
                )
                self.assertNotEqual(mul_scalar, FormulaExpr.const(0))

                and_cb = eng.fold_bool(
                    BoolExpr.and_(
                        BoolExpr.callback("guard_cb"),
                        BoolExpr.callback("off_flag"),
                    )
                )
                self.assertEqual(
                    and_cb,
                    BoolExpr.and_(
                        BoolExpr.callback("guard_cb"), BoolExpr.const(False)
                    ),
                )

                or_cb = eng.fold_bool(
                    BoolExpr.or_(
                        BoolExpr.callback("guard_cb"),
                        BoolExpr.not_(BoolExpr.callback("off_flag")),
                    )
                )
                self.assertEqual(
                    or_cb,
                    BoolExpr.or_(
                        BoolExpr.callback("guard_cb"), BoolExpr.const(True)
                    ),
                )

                q = eng.query(state, actor="alice")
                self.assertEqual(q.eval_formula(mul_role), Fraction(0))
                self.assertEqual(role_calls, 1)
                with self.assertRaises(TypeError):
                    q.eval_formula(mul_scalar)
                self.assertFalse(q.eval_bool(and_cb))
                self.assertEqual(cb_calls, 1)
                self.assertTrue(q.eval_bool(or_cb))

    def test_deterministic_sets_newline_rejection_and_proxy_name_safety(
        self,
    ) -> None:
        """验证集合确定性排序、尾随换行符拒绝及保留形态符号名在双后端无碰撞。"""
        self.assertEqual(
            normalize_symbol_value({"zeta", "alpha", 2, True, None}),
            (None, True, 2, "alpha", "zeta"),
        )
        with self.assertRaises(ExprSymbolsError):
            validate_symbol_name("hp\n")
        with self.assertRaises(ExprSymbolsError):
            validate_role_name("actor\n")

        state = _make_state(
            {
                "alice": {
                    "_query": "qval",
                    "_role": "rval",
                    "eval_predicate": "epval",
                    "__tag__": "dunder",
                }
            }
        )
        for mode in self._modes():
            with self.subTest(mode=mode):
                b = (
                    SymbolRegistryBuilder()
                    .register_char_field(
                        "_query", "_query", kind="scalar", absent_value=""
                    )
                    .register_char_field(
                        "_role", "_role", kind="scalar", absent_value=""
                    )
                    .register_char_field(
                        "eval_predicate",
                        "eval_predicate",
                        kind="scalar",
                        absent_value="",
                    )
                    .register_char_field(
                        "__tag__", "__tag__", kind="scalar", absent_value=""
                    )
                    .register_value_callback(
                        "tags",
                        lambda _g, _w: {"b", "a", 1},
                        kind="container",
                        absent_value=frozenset(("z", "a")),
                        callback_name="tags_cb",
                    )
                    .register_bool_expr(
                        "check_reserved",
                        BoolExpr.and_(
                            BoolExpr.attr_eq("_query", "qval"),
                            BoolExpr.attr_eq("_role", "rval"),
                            BoolExpr.attr_eq("eval_predicate", "epval"),
                            BoolExpr.attr_eq("__tag__", "dunder"),
                        ),
                        absent_value=False,
                    )
                )
                eng = self._compile(b, mode)
                idx = eng.build_rule_index(
                    [
                        (
                            BoolExpr.and_(
                                BoolExpr.attr_eq("_query", "qval"),
                                BoolExpr.attr_eq("eval_predicate", "epval"),
                                BoolExpr.attr_eq("__tag__", "dunder"),
                                BoolExpr.callback("check_reserved"),
                            ),
                            "matched",
                        )
                    ]
                )
                q = eng.query(state, actor="alice")
                self.assertTrue(q.resolve_bool("check_reserved"))
                self.assertEqual(q.match_rules(idx), ["matched"])
                self.assertEqual(q.resolve("tags"), (1, "a", "b"))
                for attr_name, expected in (
                    ("_query", "qval"),
                    ("__tag__", "dunder"),
                    ("eval_predicate", "epval"),
                ):
                    self.assertEqual(getattr(q.snapshot, attr_name), expected)
