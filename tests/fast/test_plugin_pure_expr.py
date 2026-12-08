"""
纯表达式插件（plugins.pure_expr）Rust 与纯 Python 一致性测试
==========================================================
验证 BoolExpr 与 FormulaExpr 在原生 Rust 扩展与纯 Python 回退下的全量等价性，
涵盖精确有理数运算、短路求值、缓存原地回写、深度与类型守卫、枚举标量去重，
以及 extract_conditions 接入 ConditionFilter 的端到端联调。
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from fractions import Fraction
import random
from typing import Any
from unittest import mock

from Script.Kernel import _native
from plugins.condition_filter import Condition, ConditionFilter
from plugins.condition_filter import _filter as cf_mod
from plugins.pure_expr import BoolExpr, FormulaExpr, MAX_EXPR_DEPTH
from plugins.pure_expr import _expr as expr_mod
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _Snap:
    """领域无关测试快照，提供标量、数值、容器属性与默认回调。"""

    zone: Any = "A"
    code: Any = 0
    score: Any = 10
    ratio: Any = Fraction(3, 2)
    flag: Any = True
    missing_like: Any = None
    tags: Any = ()
    preds: dict[str, bool] | None = None
    formulas: dict[str, int | Fraction] | None = None

    def eval_predicate(self, name: str) -> bool:
        """默认布尔回调求值器。"""
        return (
            False if self.preds is None else bool(self.preds.get(name, False))
        )

    def eval_formula(self, name: str) -> int | Fraction:
        """默认公式回调求值器。"""
        if self.formulas is None or name not in self.formulas:
            raise KeyError(name)
        return self.formulas[name]


class _EmptySnap:
    """不含默认回调方法的极简快照。"""


class PureExprPluginTest(FastTestCase):
    """验证 plugins.pure_expr 在 Rust 与纯 Python 路径下的严格一致性。"""

    def _build_pair_formula(
        self, builder: Any
    ) -> tuple[FormulaExpr, FormulaExpr]:
        """同时构造当前后端与纯 Python 回退 FormulaExpr。"""
        active = builder()
        with mock.patch.object(expr_mod, "_rust", None):
            fallback = builder()
        return (active, fallback)

    def test_formula_exact_rational_ops_and_short_circuit(self) -> None:
        """验证精确有理数全部算子、大整数分数、短路分支与空变长默认值一致性。"""
        big = 10**35 + 7

        def build_formula() -> FormulaExpr:
            return FormulaExpr.clamp(
                FormulaExpr.if_else(
                    BoolExpr.cmp(
                        "ge",
                        FormulaExpr.add(
                            FormulaExpr.attr("score"),
                            FormulaExpr.const(Fraction(1, 3)),
                            FormulaExpr.const(Fraction(1, 6)),
                        ),
                        FormulaExpr.const(10),
                    ),
                    FormulaExpr.add(
                        FormulaExpr.sub(
                            FormulaExpr.mul(
                                FormulaExpr.attr("ratio"),
                                FormulaExpr.const(4),
                            ),
                            FormulaExpr.div(
                                FormulaExpr.abs(
                                    FormulaExpr.neg(FormulaExpr.const(9))
                                ),
                                FormulaExpr.const(3),
                            ),
                        ),
                        FormulaExpr.min(
                            FormulaExpr.max(
                                FormulaExpr.const(2),
                                FormulaExpr.callback("bonus"),
                            ),
                            FormulaExpr.const(big),
                        ),
                    ),
                    FormulaExpr.div(FormulaExpr.const(1), FormulaExpr.const(0)),
                ),
                FormulaExpr.const(0),
                FormulaExpr.const(100),
            )

        r_expr, p_expr = self._build_pair_formula(build_formula)
        if _native.load_native() is not None:
            self.assertIsNotNone(r_expr._native)
        self.assertIsNone(p_expr._native)

        snap = _Snap(
            score=10,
            ratio=Fraction(5, 2),
            formulas={"bonus": Fraction(7, 4)},
        )
        r_ac: dict[str, Any] = {}
        r_fc: dict[str, int | Fraction] = {}
        p_ac: dict[str, Any] = {}
        p_fc: dict[str, int | Fraction] = {}
        r_val = r_expr.eval(snap, attr_cache=r_ac, formula_cache=r_fc)
        p_val = p_expr.eval(snap, attr_cache=p_ac, formula_cache=p_fc)
        self.assertIsInstance(r_val, Fraction)
        self.assertEqual(r_val, p_val)
        self.assertEqual(r_val, Fraction(9, 1))
        self.assertEqual(r_ac, p_ac)
        self.assertEqual(r_fc, p_fc)

        empty_add_r, empty_add_p = self._build_pair_formula(FormulaExpr.add)
        empty_mul_r, empty_mul_p = self._build_pair_formula(FormulaExpr.mul)
        self.assertEqual(empty_add_r.eval(snap), Fraction(0, 1))
        self.assertEqual(empty_add_p.eval(snap), Fraction(0, 1))
        self.assertEqual(empty_mul_r.eval(snap), Fraction(1, 1))
        self.assertEqual(empty_mul_p.eval(snap), Fraction(1, 1))

    def test_strict_types_safety_and_validation_parity(self) -> None:
        """验证拒绝 bool/float 数值、非标量安全判假、除零、非法夹紧与最大深度限制。"""
        for mode in ("active", "fallback"):
            ctx = (
                mock.patch.object(expr_mod, "_rust", None)
                if mode == "fallback"
                else nullcontext()
            )
            with ctx, self.subTest(mode=mode):
                with self.assertRaises(TypeError):
                    FormulaExpr.const(True)
                bad_float: Any = 1.5
                with self.assertRaises(TypeError):
                    FormulaExpr.const(bad_float)
                with self.assertRaises(ValueError):
                    FormulaExpr.min()
                with self.assertRaises(ValueError):
                    FormulaExpr.max()
                with self.assertRaises(ZeroDivisionError):
                    FormulaExpr.from_spec(("const", 1, 0))

                attr_f = FormulaExpr.attr("flag")
                with self.assertRaises(TypeError):
                    attr_f.eval(_Snap(flag=True))
                with self.assertRaises(TypeError):
                    attr_f.eval(_Snap(flag=1.25))

                cb_f = FormulaExpr.callback("bad")
                with self.assertRaises(TypeError):
                    cb_f.eval(_Snap(), formula_eval=lambda _s, _n: False)

                def _bad_cb(_s: Any, _n: str) -> Any:
                    return 2.5

                with self.assertRaises(TypeError):
                    cb_f.eval(_Snap(), formula_eval=_bad_cb)
                with self.assertRaises(TypeError):
                    cb_f.eval(_EmptySnap())

                div_zero = FormulaExpr.div(
                    FormulaExpr.const(5), FormulaExpr.const(0)
                )
                with self.assertRaises(ZeroDivisionError):
                    div_zero.eval(_Snap())

                bad_clamp = FormulaExpr.clamp(
                    FormulaExpr.const(5),
                    FormulaExpr.const(10),
                    FormulaExpr.const(2),
                )
                with self.assertRaises(ValueError):
                    bad_clamp.eval(_Snap())

                deep = BoolExpr.const(True)
                for _ in range(MAX_EXPR_DEPTH - 1):
                    deep = BoolExpr.not_(deep)
                self.assertEqual(deep.eval(_Snap()), False)
                with self.assertRaises(ValueError):
                    BoolExpr.not_(deep)

                eq_one = BoolExpr.attr_eq("code", 1)
                self.assertTrue(eq_one.eval(_Snap(code=True)))
                self.assertTrue(eq_one.eval(_Snap(code=1.0)))
                self.assertFalse(eq_one.eval(_Snap(code=float("nan"))))
                self.assertFalse(eq_one.eval(_Snap(code=[1])))
                self.assertFalse(
                    BoolExpr.attr_in("code", (0, "x")).eval(_Snap(code=None))
                )
                self.assertTrue(
                    BoolExpr.attr_eq("missing_like", None).eval(_Snap())
                )

    def test_bool_short_circuit_and_cache_memoization(self) -> None:
        """验证 BoolExpr 短路不求值未触达分支，且外部缓存按预期原地回写。"""
        for mode in ("active", "fallback"):
            ctx = (
                mock.patch.object(expr_mod, "_rust", None)
                if mode == "fallback"
                else nullcontext()
            )
            with ctx, self.subTest(mode=mode):
                calls: list[str] = []

                def eval_b(_s: Any, name: str, log: list[str] = calls) -> bool:
                    log.append(name)
                    return name == "ok"

                bc: dict[str, bool] = {}
                e_and = BoolExpr.and_(
                    BoolExpr.callback("nope"), BoolExpr.callback("never")
                )
                self.assertFalse(
                    e_and.eval(_Snap(), bool_eval=eval_b, bool_cache=bc)
                )
                self.assertEqual(calls, ["nope"])
                self.assertEqual(bc, {"nope": False})

                calls.clear()
                bc.clear()
                e_or = BoolExpr.or_(
                    BoolExpr.callback("ok"), BoolExpr.callback("never")
                )
                self.assertTrue(
                    e_or.eval(_Snap(), bool_eval=eval_b, bool_cache=bc)
                )
                self.assertEqual(calls, ["ok"])
                self.assertEqual(bc, {"ok": True})

    def test_extract_conditions_and_condition_filter_end_to_end(self) -> None:
        """验证 extract_conditions 化简规则、双后端一致性及接入 ConditionFilter 的端到端等价性。"""
        rng = random.Random(20261207)
        zones = ("Z0", "Z1", "Z2")
        tags = ("t0", "t1", "t2", "t3")
        preds = ("p0", "p1", "p2")

        def make_rules() -> list[tuple[int, BoolExpr]]:
            rules: list[tuple[int, BoolExpr]] = []
            for idx in range(36):
                terms: list[BoolExpr] = [BoolExpr.const(True)]
                if rng.random() < 0.7:
                    terms.append(BoolExpr.attr_eq("zone", rng.choice(zones)))
                if rng.random() < 0.6:
                    terms.append(
                        BoolExpr.attr_contains("tags", rng.choice(tags))
                    )
                if rng.random() < 0.4:
                    terms.append(BoolExpr.attr_in("code", (idx % 4,)))
                else:
                    terms.append(
                        BoolExpr.attr_in("code", (idx % 4, (idx + 1) % 4))
                    )
                if rng.random() < 0.5:
                    terms.append(BoolExpr.callback(rng.choice(preds)))
                if rng.random() < 0.6:
                    terms.append(
                        BoolExpr.cmp(
                            "ge",
                            FormulaExpr.attr("score"),
                            FormulaExpr.const(idx % 6),
                        )
                    )
                if idx == 35:
                    terms.append(BoolExpr.const(False))
                nested = BoolExpr.and_(terms[0], BoolExpr.and_(*terms[1:]))
                rules.append((idx, nested))
            return rules

        r_rules = make_rules()
        rng.seed(20261207)
        with mock.patch.object(expr_mod, "_rust", None):
            p_rules = make_rules()

        r_indexed: list[
            tuple[tuple[Condition, ...], tuple[int, BoolExpr | None]]
        ] = []
        for (idx, r_e), (_, p_e) in zip(r_rules, p_rules, strict=True):
            r_conds, r_res = r_e.extract_conditions()
            p_conds, p_res = p_e.extract_conditions()
            self.assertEqual(r_conds, p_conds)
            self.assertEqual(r_res, p_res)
            r_indexed.append((r_conds, (idx, r_res)))

        cf = ConditionFilter.build(r_indexed)
        for _ in range(30):
            snap = _Snap(
                zone=rng.choice(zones),
                code=rng.randrange(4),
                score=rng.randrange(8),
                tags=frozenset(t for t in tags if rng.random() < 0.45),
                preds={p: rng.random() < 0.5 for p in preds},
            )
            direct = {idx for idx, rule in r_rules if rule.eval(snap)}
            ac: dict[str, Any] = {}
            pc: dict[str, bool] = {}
            hits: set[int] = set()
            for idx, residual in cf.match(snap, attr_cache=ac, pred_cache=pc):
                if residual is None or residual.eval(
                    snap, attr_cache=ac, bool_cache=pc
                ):
                    hits.add(idx)
            self.assertEqual(hits, direct)

    def test_non_scalar_numbers_error_propagation_and_enum_dedup(self) -> None:
        """验证非标量数值等价、回调属性异常传播以及枚举标量提取去重一致性。"""

        class _BrokenSnap:
            """属性访问抛出异常的测试快照。"""

            @property
            def eval_predicate(self) -> Any:
                """模拟谓词求值器属性访问失败。"""
                raise RuntimeError("pred_attr_boom")

            @property
            def eval_formula(self) -> Any:
                """模拟公式求值器属性访问失败。"""
                raise ValueError("formula_attr_boom")

        class _CodeEnum(IntEnum):
            """整数枚举标量测试类型。"""

            ONE = 1

        class _TagEnum(StrEnum):
            """字符串枚举标量测试类型。"""

            VIP = "vip"

        broken = _BrokenSnap()
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(expr_mod, "_rust", None)
            )
            cf_ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(cf_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx, cf_ctx:
                e_eq = BoolExpr.attr_eq("code", 1)
                e_in_one = BoolExpr.attr_in("code", (1,))
                e_in_two = BoolExpr.attr_in("code", (1, 2))
                for val, expected in (
                    (1, True),
                    (True, True),
                    (1.0, True),
                    (Fraction(1, 1), True),
                    (Fraction(3, 2), False),
                    (float("nan"), False),
                    ("1", False),
                ):
                    snap = _Snap(code=val)
                    self.assertEqual(e_eq.eval(snap), expected)
                    self.assertEqual(e_in_one.eval(snap), expected)
                    self.assertEqual(e_in_two.eval(snap), expected)
                    for expr in (e_eq, e_in_one):
                        conds, residual = expr.extract_conditions()
                        cf = ConditionFilter.build([(conds, "hit")])
                        ac: dict[str, Any] = {}
                        hits = cf.match(snap, attr_cache=ac)
                        passed = bool(hits) and (
                            residual is None
                            or residual.eval(snap, attr_cache=ac)
                        )
                        self.assertEqual(passed, expected)

                with self.assertRaisesRegex(RuntimeError, "pred_attr_boom"):
                    BoolExpr.callback("p").eval(broken)
                with self.assertRaisesRegex(ValueError, "formula_attr_boom"):
                    FormulaExpr.callback("f").eval(broken)

        expr_rust = BoolExpr.and_(
            BoolExpr.attr_eq("code", 1),
            BoolExpr.attr_eq("code", _CodeEnum.ONE),
            BoolExpr.attr_contains("tags", "vip"),
            BoolExpr.attr_contains("tags", _TagEnum.VIP),
        )
        with mock.patch.object(expr_mod, "_rust", None):
            expr_py = BoolExpr.and_(
                BoolExpr.attr_eq("code", 1),
                BoolExpr.attr_eq("code", _CodeEnum.ONE),
                BoolExpr.attr_contains("tags", "vip"),
                BoolExpr.attr_contains("tags", _TagEnum.VIP),
            )
        self.assertEqual(
            expr_rust.extract_conditions(), expr_py.extract_conditions()
        )
        self.assertEqual(len(expr_rust.extract_conditions()[0]), 2)
