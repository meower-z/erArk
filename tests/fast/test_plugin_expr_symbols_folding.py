"""
表达式符号插件（plugins.expr_symbols）代数折叠、开放槽位与规则索引测试
====================================================================
在 Rust 原生与纯 Python 回退双路径下验证：
1. 启动期全算子布尔与算术常量折叠、死分支除零放行与死分支错字强制报错；
2. 开放联合条件（空/多贡献优先级/禁用裁剪）及与 ConditionFilter、CompiledRuleIndex 联调；
3. 公式调节槽位（mul/add 空单位元、多项折叠、禁用条件项消去与模式冲突报错）。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from fractions import Fraction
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
from Script.Modules.plugins import FrozenMapping, ManifestExtensionEntry
from immutables import Map
from plugins.condition_filter import ConditionFilter
from plugins.expr_symbols import (
    SlotConflictError,
    SymbolEngine,
    SymbolRegistryBuilder,
    UnknownSymbolError,
)
from plugins.expr_symbols import _engine as es_engine
from plugins.pure_expr import BoolExpr, FormulaExpr
from tests.fast.base import FastTestCase


def _sample_state() -> GameState:
    return frozen_game(
        GameState(
            clock=100,
            characters=Map(
                {
                    "alice": Character(
                        action=Action("alice", "study", None, 90, 30),
                        data=frozen_data(
                            {
                                "stats": {"hp": 80},
                                "zone": "lab",
                                "tags": ("focus", "ready"),
                            }
                        ),
                    )
                }
            ),
        )
    )


class ExprSymbolsFoldingAndSlotsTest(FastTestCase):
    """验证启动期代数折叠、开放联合条件、公式调节槽位与 ConditionFilter 集成。"""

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

    def test_algebraic_folding_and_dead_branch_validation(self) -> None:
        """验证全部布尔与算术常量折叠规则、死分支除零放行与死分支错字拦截。"""
        for mode in self._modes():
            with self.subTest(mode=mode):
                b = (
                    SymbolRegistryBuilder()
                    .register_const("c_false", False, absent_value=False)
                    .register_const("c_true", True, absent_value=False)
                    .register_const("c_num", 6, absent_value=0)
                    .register_const("c_tags", ("red", "blue"), absent_value=())
                    .register_char_field("hp", ("stats", "hp"), absent_value=0)
                    .register_char_field("zone", "zone", absent_value="")
                    .register_bool_callback(
                        "flag", lambda _gs, _who: True, absent_value=False
                    )
                )
                eng = self._compile(b, mode)

                self.assertEqual(
                    eng.fold_bool(
                        BoolExpr.and_(
                            BoolExpr.callback("c_false"),
                            BoolExpr.cmp(
                                "gt",
                                FormulaExpr.div(
                                    FormulaExpr.const(1), FormulaExpr.const(0)
                                ),
                                FormulaExpr.const(0),
                            ),
                        )
                    ),
                    BoolExpr.const(False),
                )
                self.assertEqual(
                    eng.fold_bool(
                        BoolExpr.or_(
                            BoolExpr.callback("c_true"),
                            BoolExpr.callback("flag"),
                        )
                    ),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    eng.fold_bool(
                        BoolExpr.or_(
                            BoolExpr.callback("c_false"),
                            BoolExpr.callback("flag"),
                        )
                    ),
                    BoolExpr.callback("flag"),
                )
                self.assertEqual(
                    eng.fold_bool(
                        BoolExpr.and_(
                            BoolExpr.callback("c_true"),
                            BoolExpr.not_(
                                BoolExpr.not_(BoolExpr.callback("flag"))
                            ),
                        )
                    ),
                    BoolExpr.callback("flag"),
                )
                self.assertEqual(
                    eng.fold_bool(BoolExpr.not_(BoolExpr.callback("c_false"))),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    eng.fold_bool(
                        BoolExpr.cmp(
                            "eq",
                            FormulaExpr.attr("c_num"),
                            FormulaExpr.const(6),
                        )
                    ),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    eng.fold_bool(BoolExpr.attr_eq("c_num", 6)),
                    BoolExpr.const(True),
                )
                self.assertEqual(
                    eng.fold_bool(BoolExpr.attr_in("zone", ())),
                    BoolExpr.const(False),
                )
                self.assertEqual(
                    eng.fold_bool(BoolExpr.attr_in("zone", ("lab",))),
                    BoolExpr.attr_eq("zone", "lab"),
                )
                self.assertEqual(
                    eng.fold_bool(BoolExpr.attr_contains("c_tags", "blue")),
                    BoolExpr.const(True),
                )

                arith = FormulaExpr.clamp(
                    FormulaExpr.max(
                        FormulaExpr.min(
                            FormulaExpr.add(
                                FormulaExpr.sub(
                                    FormulaExpr.mul(
                                        FormulaExpr.attr("c_num"),
                                        FormulaExpr.const(3),
                                    ),
                                    FormulaExpr.div(
                                        FormulaExpr.abs(
                                            FormulaExpr.neg(
                                                FormulaExpr.const(8)
                                            )
                                        ),
                                        FormulaExpr.const(2),
                                    ),
                                ),
                                FormulaExpr.const(2),
                            ),
                            FormulaExpr.const(20),
                        ),
                        FormulaExpr.const(10),
                    ),
                    FormulaExpr.const(0),
                    FormulaExpr.const(15),
                )
                self.assertEqual(eng.fold_formula(arith), FormulaExpr.const(15))
                dead_div = FormulaExpr.if_else(
                    BoolExpr.callback("c_false"),
                    FormulaExpr.div(FormulaExpr.const(1), FormulaExpr.const(0)),
                    FormulaExpr.attr("hp"),
                )
                self.assertEqual(
                    eng.fold_formula(dead_div), FormulaExpr.attr("hp")
                )
                with self.assertRaises(UnknownSymbolError):
                    eng.fold_formula(
                        FormulaExpr.if_else(
                            BoolExpr.callback("c_false"),
                            FormulaExpr.attr("typo_dead"),
                            FormulaExpr.attr("hp"),
                        )
                    )
                with self.assertRaises(UnknownSymbolError):
                    eng.fold_bool(
                        BoolExpr.and_(
                            BoolExpr.callback("c_false"),
                            BoolExpr.attr_eq("typo_and", 1),
                        )
                    )

    def test_open_unions_adjusters_and_condition_filter_integration(
        self,
    ) -> None:
        """验证开放联合条件、公式调节槽位、模式冲突及 CompiledRuleIndex/ConditionFilter 联调。"""
        disabled_ext = ManifestExtensionEntry(
            plugin_id="disabled_ext",
            enabled=False,
            section=FrozenMapping(
                {"absent_values": {"ext_flag": False, "ext_mult": 1}}
            ),
        )
        for mode in self._modes():
            with self.subTest(mode=mode):
                with self.assertRaises(SlotConflictError):
                    (
                        SymbolRegistryBuilder()
                        .declare_adjuster("rate", "mul")
                        .declare_adjuster("rate", "add")
                    )
                with self.assertRaises(SlotConflictError):
                    (
                        SymbolRegistryBuilder()
                        .declare_adjuster("rate", "mul")
                        .contribute_adjuster(
                            "rate", FormulaExpr.const(1), mode="add"
                        )
                    )

                b = (
                    SymbolRegistryBuilder()
                    .load_manifest_extensions((disabled_ext,))
                    .register_char_field("hp", ("stats", "hp"), absent_value=0)
                    .register_char_field("zone", "zone", absent_value="")
                    .register_char_field("tags", "tags", absent_value=())
                    .declare_union("empty_u")
                    .contribute_union(
                        "alert",
                        BoolExpr.cmp(
                            "lt", FormulaExpr.attr("hp"), FormulaExpr.const(30)
                        ),
                        priority=1,
                        plugin_id="low",
                    )
                    .contribute_union(
                        "alert",
                        BoolExpr.callback("ext_flag"),
                        priority=5,
                        plugin_id="disabled_ext",
                    )
                    .contribute_union(
                        "alert",
                        BoolExpr.attr_eq("zone", "lab"),
                        priority=10,
                        plugin_id="high",
                    )
                    .declare_adjuster("empty_mul", "mul")
                    .declare_adjuster("empty_add", "add")
                    .declare_adjuster("speed", "mul")
                    .contribute_adjuster(
                        "speed",
                        FormulaExpr.if_else(
                            BoolExpr.callback("ext_flag"),
                            FormulaExpr.const(5),
                            FormulaExpr.const(1),
                        ),
                    )
                    .contribute_adjuster(
                        "speed", FormulaExpr.const(Fraction(3, 2))
                    )
                    .declare_adjuster("delta", "add")
                    .contribute_adjuster(
                        "delta",
                        FormulaExpr.if_else(
                            BoolExpr.callback("ext_flag"),
                            FormulaExpr.const(99),
                            FormulaExpr.const(0),
                        ),
                    )
                    .contribute_adjuster("delta", FormulaExpr.attr("hp"))
                )
                eng = self._compile(b, mode)
                self.assertEqual(
                    eng.compile_union("empty_u"), BoolExpr.const(False)
                )
                self.assertEqual(
                    eng.compile_union("alert"),
                    BoolExpr.or_(
                        BoolExpr.attr_eq("zone", "lab"),
                        BoolExpr.cmp(
                            "lt", FormulaExpr.attr("hp"), FormulaExpr.const(30)
                        ),
                    ),
                )
                self.assertEqual(
                    eng.compile_adjuster("empty_mul"), FormulaExpr.const(1)
                )
                self.assertEqual(
                    eng.compile_adjuster("empty_add"), FormulaExpr.const(0)
                )
                self.assertEqual(
                    eng.compile_adjuster("unreg_mul", mode="mul"),
                    FormulaExpr.const(1),
                )
                self.assertEqual(
                    eng.compile_adjuster("unreg_add", mode="add"),
                    FormulaExpr.const(0),
                )
                self.assertEqual(
                    eng.compile_adjuster("speed"),
                    FormulaExpr.const(Fraction(3, 2)),
                )
                self.assertEqual(
                    eng.compile_adjuster("delta"), FormulaExpr.attr("hp")
                )

                rules = [
                    (
                        BoolExpr.and_(
                            BoolExpr.attr_eq("zone", "lab"),
                            BoolExpr.attr_contains("tags", "focus"),
                            BoolExpr.cmp(
                                "ge",
                                FormulaExpr.attr("hp"),
                                FormulaExpr.const(50),
                            ),
                        ),
                        "r_lab_ok",
                    ),
                    (
                        BoolExpr.and_(
                            BoolExpr.callback("ext_flag"),
                            BoolExpr.attr_eq("zone", "lab"),
                        ),
                        "r_dead",
                    ),
                    (BoolExpr.attr_eq("zone", "dorm"), "r_dorm"),
                ]
                idx = eng.build_rule_index(rules)
                self.assertEqual(idx.rule_count, 2)
                self.assertEqual(idx.folded_false_count, 1)
                self.assertEqual(len(idx.condition_filter), 2)

                q = eng.query(_sample_state(), actor="alice")
                self.assertTrue(q.eval_union("alert"))
                self.assertEqual(q.eval_adjuster("speed"), Fraction(3, 2))
                self.assertEqual(q.eval_adjuster("delta"), Fraction(80, 1))
                self.assertEqual(q.match_rules(idx), ["r_lab_ok"])

                folded_r = eng.fold_bool(rules[0][0])
                conds, residual = folded_r.extract_conditions()
                cf = ConditionFilter.build([(conds, ("direct", residual))])
                hits = cf.match(q.snapshot)
                self.assertEqual(len(hits), 1)
                assert hits[0][1] is not None
                self.assertTrue(hits[0][1].eval(q.snapshot))
