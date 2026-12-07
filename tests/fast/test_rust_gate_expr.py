"""
Rust 门控索引与表达式引擎一致性单元测试（test_rust_gate_expr）
===========================================================
验证 erark_gate（RustGateFilter）与 erark_expr（RustBoolExpr / RustFormulaExpr）
在原生扩展与纯 Python 回退下的全量行为等价性，涵盖聚类查找、精确有理数运算、
短路求值、缓存原地回写、深度与类型守卫以及 extract_gates 到 GateFilter 的端到端联调。
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from fractions import Fraction
import random
from typing import Any
from unittest import mock

from Script.Kernel import _native, expr as expr_mod, gate_filter as gf_mod
from Script.Kernel.expr import BoolExpr, FormulaExpr, MAX_EXPR_DEPTH
from Script.Kernel.gate_filter import (
    AttrContains,
    AttrEq,
    Gate,
    GateFilter,
    Pred,
)
from Script.Modules.gameplay_resolution import gate_filter as compat_gf_mod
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
    extra: Any = ()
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


class _CountingSnap:
    """记录属性读取次数的快照，用于验证单次查询属性缓存。"""

    def __init__(self, values: dict[str, Any]) -> None:
        """以属性字典初始化快照与读取计数表。"""
        self._values = values
        self.reads: dict[str, int] = {}

    def __getattr__(self, name: str) -> Any:
        """记录读取次数并返回属性值。"""
        if name in self._values:
            self.reads[name] = self.reads.get(name, 0) + 1
            return self._values[name]
        raise AttributeError(name)


class _CiList(list[str]):
    """重写包含语义的自定义列表子类，用于验证快速路径不破坏子类行为。"""

    def __contains__(self, item: object) -> bool:
        """大小写不敏感匹配字符串成员。"""
        if isinstance(item, str):
            low = item.lower()
            return any(x.lower() == low for x in self)
        return super().__contains__(item)


class _MultiEq:
    """不可哈希且与多个整数相等的对象，用于验证 AttrEq 回退扫描。"""

    def __init__(self, targets: set[int]) -> None:
        """记录视为相等的目标整数集合。"""
        self._targets = targets

    def __eq__(self, other: object) -> bool:
        """判断目标是否在集合内。"""
        return other in self._targets


class RustGateExprParityTest(FastTestCase):
    """验证 GateFilter、BoolExpr、FormulaExpr 的 Rust 与纯 Python 严格一致性。"""

    def _build_pair_filter[T](
        self, items: list[tuple[tuple[Gate, ...], T]]
    ) -> tuple[GateFilter[T], GateFilter[T]]:
        """同时构造当前后端（原生可用时为 Rust）与纯 Python 回退 GateFilter。"""
        active = GateFilter.build(items)
        with mock.patch.object(gf_mod, "_rust", None):
            fallback = GateFilter.build(items)
        return (active, fallback)

    def _build_pair_formula(
        self, builder: Any
    ) -> tuple[FormulaExpr, FormulaExpr]:
        """同时构造当前后端与纯 Python 回退 FormulaExpr。"""
        active = builder()
        with mock.patch.object(expr_mod, "_rust", None):
            fallback = builder()
        return (active, fallback)

    def test_gate_filter_rust_and_python_parity_edge_cases(self) -> None:
        """验证 str/int 快速查找、超大整数、浮点、NaN、不可哈希与自定义子类的一致性。"""
        nan = float("nan")
        int_items: list[tuple[tuple[Gate, ...], str]] = [
            ((AttrEq("code", i),), f"i{i}") for i in range(25)
        ]
        r_int, p_int = self._build_pair_filter(int_items)
        if _native.load_native() is not None:
            self.assertIsNotNone(r_int._rust_filter)
        self.assertIsNone(p_int._rust_filter)
        self.assertEqual(len(r_int), len(p_int))

        for val in (
            0,
            1,
            True,
            False,
            1.0,
            Fraction(2, 1),
            10**30,
            nan,
            _MultiEq({3, 19}),
        ):
            snap = _Snap(code=val)
            self.assertEqual(
                sorted(r_int.match(snap)), sorted(p_int.match(snap))
            )

        str_items: list[tuple[tuple[Gate, ...], str]] = [
            ((AttrContains("tags", f"T{i}"),), f"t{i}") for i in range(25)
        ]
        r_str, p_str = self._build_pair_filter(str_items)
        for box in (
            {"T1", "T9"},
            frozenset({"T2"}),
            {"T3": 1},
            ("T4", "T4", "T5"),
            ["T6", "T6"],
            [["unhashable"], "T7"],
            _CiList(["t8"]),
        ):
            snap = _Snap(tags=box)
            self.assertEqual(
                sorted(r_str.match(snap)), sorted(p_str.match(snap))
            )

    def test_gate_filter_shared_caches_updated_in_place(self) -> None:
        """验证 GateFilter 原地更新外部 attr_cache 与 pred_cache 并复用缓存值。"""
        items: list[tuple[tuple[Gate, ...], int]] = [
            (
                (
                    AttrEq("zone", "Z"),
                    AttrContains("tags", f"k{i}"),
                    Pred("ok"),
                ),
                i,
            )
            for i in range(25)
        ]
        r_gf, p_gf = self._build_pair_filter(items)
        for gf in (r_gf, p_gf):
            snap = _CountingSnap({"zone": "Z", "tags": ("k0", "k5")})
            ac: dict[str, Any] = {}
            pc: dict[str, bool] = {}
            calls: list[str] = []

            def eval_pred(
                _s: _CountingSnap, name: str, log: list[str] = calls
            ) -> bool:
                log.append(name)
                return name == "ok"

            hits = gf.match(snap, eval_pred, attr_cache=ac, pred_cache=pc)
            self.assertEqual(sorted(hits), [0, 5])
            self.assertEqual(snap.reads, {"zone": 1, "tags": 1})
            self.assertEqual(calls, ["ok"])
            self.assertEqual(ac["zone"], "Z")
            self.assertIs(pc["ok"], True)

            hits_again = gf.match(snap, eval_pred, attr_cache=ac, pred_cache=pc)
            self.assertEqual(sorted(hits_again), [0, 5])
            self.assertEqual(snap.reads, {"zone": 1, "tags": 1})
            self.assertEqual(calls, ["ok"])

    def test_formula_exact_rational_ops_and_short_circuit(self) -> None:
        """验证精确有理数全部算子、大整数分数、短路分支与错误边界一致性。"""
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

    def test_expr_strict_types_safety_and_validation_parity(self) -> None:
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
                    cb_f.eval(_CountingSnap({}))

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

    def test_extract_gates_and_gate_filter_end_to_end_parity(self) -> None:
        """验证 extract_gates 化简规则、Rust/Python 一致性及接入 GateFilter 的端到端等价性。"""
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
            tuple[tuple[Gate, ...], tuple[int, BoolExpr | None]]
        ] = []
        for (idx, r_e), (_, p_e) in zip(r_rules, p_rules, strict=True):
            r_gates, r_res = r_e.extract_gates()
            p_gates, p_res = p_e.extract_gates()
            self.assertEqual(r_gates, p_gates)
            self.assertEqual(r_res, p_res)
            r_indexed.append((r_gates, (idx, r_res)))

        gf = GateFilter.build(r_indexed)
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
            for idx, residual in gf.match(snap, attr_cache=ac, pred_cache=pc):
                if residual is None or residual.eval(
                    snap, attr_cache=ac, bool_cache=pc
                ):
                    hits.add(idx)
            self.assertEqual(hits, direct)

    def test_attr_eq_and_extract_gates_parity_for_non_scalar_numbers(
        self,
    ) -> None:
        """验证 float、Fraction、NaN 与自定义等值对象在 attr_eq、attr_in 与提取门控下完全等价。"""
        self.assertIs(compat_gf_mod.GateFilter, GateFilter)
        self.assertIs(compat_gf_mod.AttrEq, AttrEq)

        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(expr_mod, "_rust", None)
            )
            gf_ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(gf_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx, gf_ctx:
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
                        gates, residual = expr.extract_gates()
                        gf = GateFilter.build([(gates, "hit")])
                        ac: dict[str, Any] = {}
                        hits = gf.match(snap, attr_cache=ac)
                        passed = bool(hits) and (
                            residual is None
                            or residual.eval(snap, attr_cache=ac)
                        )
                        self.assertEqual(passed, expected)

    def test_evaluator_property_errors_propagate_and_enum_dedup_parity(
        self,
    ) -> None:
        """验证 eval_predicate/eval_formula 属性抛出的非 AttributeError 异常不吞错，且枚举去重一致。"""

        class _BrokenSnap:
            """属性访问抛出 RuntimeError 的测试快照。"""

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
            gf_ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(gf_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx, gf_ctx:
                gf = GateFilter.build([((Pred("p"),), "hit")])
                with self.assertRaisesRegex(RuntimeError, "pred_attr_boom"):
                    gf.match(broken)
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
        self.assertEqual(expr_rust.extract_gates(), expr_py.extract_gates())
        self.assertEqual(len(expr_rust.extract_gates()[0]), 2)
