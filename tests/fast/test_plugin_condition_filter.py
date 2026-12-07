"""
条件筛选插件（plugins.condition_filter）Rust 与纯 Python 一致性测试
=================================================================
验证 ConditionFilter 在原生 Rust 扩展与纯 Python 回退下的严格一致性，
涵盖 str/int 快速查找、大整数、浮点、NaN、不可哈希对象、容器子类包含语义、
外部 attr_cache/pred_cache 原地回写以及 eval_predicate 属性异常传播。
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from unittest import mock

from Script.Kernel import _native
from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
    ConditionFilter,
    Pred,
)
from plugins.condition_filter import _filter as cf_mod
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _Snap:
    """领域无关测试快照，提供标量、容器属性与默认谓词回调。"""

    zone: Any = "A"
    code: Any = 0
    tags: Any = ()
    preds: dict[str, bool] | None = None

    def eval_predicate(self, name: str) -> bool:
        """默认布尔回调求值器。"""
        return (
            False if self.preds is None else bool(self.preds.get(name, False))
        )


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


class ConditionFilterPluginTest(FastTestCase):
    """验证 plugins.condition_filter 在 Rust 与纯 Python 路径下的严格一致性。"""

    def _build_pair[T](
        self, items: list[tuple[tuple[Condition, ...], T]]
    ) -> tuple[ConditionFilter[T], ConditionFilter[T]]:
        """同时构造当前后端（原生可用时为 Rust）与纯 Python 回退 ConditionFilter。"""
        active = ConditionFilter.build(items)
        with mock.patch.object(cf_mod, "_rust", None):
            fallback = ConditionFilter.build(items)
        return (active, fallback)

    def test_rust_and_python_parity_edge_cases(self) -> None:
        """验证 str/int 快速查找、超大整数、浮点、NaN、不可哈希与自定义子类的一致性。"""
        nan = float("nan")
        int_items: list[tuple[tuple[Condition, ...], str]] = [
            ((AttrEq("code", i),), f"i{i}") for i in range(25)
        ]
        r_int, p_int = self._build_pair(int_items)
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

        str_items: list[tuple[tuple[Condition, ...], str]] = [
            ((AttrContains("tags", f"T{i}"),), f"t{i}") for i in range(25)
        ]
        r_str, p_str = self._build_pair(str_items)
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

    def test_shared_caches_updated_in_place(self) -> None:
        """验证 ConditionFilter 原地更新外部 attr_cache 与 pred_cache 并复用缓存值。"""
        items: list[tuple[tuple[Condition, ...], int]] = [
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
        r_cf, p_cf = self._build_pair(items)
        for cf in (r_cf, p_cf):
            snap = _CountingSnap({"zone": "Z", "tags": ("k0", "k5")})
            ac: dict[str, Any] = {}
            pc: dict[str, bool] = {}
            calls: list[str] = []

            def eval_pred(
                _s: _CountingSnap, name: str, log: list[str] = calls
            ) -> bool:
                log.append(name)
                return name == "ok"

            hits = cf.match(snap, eval_pred, attr_cache=ac, pred_cache=pc)
            self.assertEqual(sorted(hits), [0, 5])
            self.assertEqual(snap.reads, {"zone": 1, "tags": 1})
            self.assertEqual(calls, ["ok"])
            self.assertEqual(ac["zone"], "Z")
            self.assertIs(pc["ok"], True)

            hits_again = cf.match(snap, eval_pred, attr_cache=ac, pred_cache=pc)
            self.assertEqual(sorted(hits_again), [0, 5])
            self.assertEqual(snap.reads, {"zone": 1, "tags": 1})
            self.assertEqual(calls, ["ok"])

    def test_predicate_property_error_propagates(self) -> None:
        """验证 eval_predicate 属性抛出的非 AttributeError 异常在双后端均不吞错。"""

        class _BrokenSnap:
            """属性访问抛出 RuntimeError 的测试快照。"""

            @property
            def eval_predicate(self) -> Any:
                """模拟谓词求值器属性访问失败。"""
                raise RuntimeError("pred_attr_boom")

        broken = _BrokenSnap()
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(cf_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                cf = ConditionFilter.build([((Pred("p"),), "hit")])
                with self.assertRaisesRegex(RuntimeError, "pred_attr_boom"):
                    cf.match(broken)
