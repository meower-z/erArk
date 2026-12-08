"""
单次符号查询会话、只读快照视图与规则索引（_query）：
提供 CompiledRuleIndex、供 ConditionFilter 复用的 _QuerySnapshotView 与 SymbolQuery。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from plugins.condition_filter import ConditionFilter
from plugins.pure_expr import BoolExpr, FormulaExpr

from plugins.expr_symbols._eval_fallback import _PySymbolQuery
from plugins.expr_symbols._types import (
    QueryStats,
    SymbolValue,
    translate_rust_error,
)


def call_rust[R](fn: Callable[..., R], *args: Any) -> R:
    """调用 Rust 桥接方法并将带错误码的 ValueError 翻译为对应领域异常。"""
    try:
        return fn(*args)
    except ValueError as exc:
        mapped = translate_rust_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise


def to_rust_bool(expr: BoolExpr, rust_mod: Any) -> Any:
    """将 BoolExpr 转为 RustBoolExpr，必要时从规范规格延迟构造原生句柄。"""
    if not isinstance(expr, BoolExpr):
        raise TypeError(f"expected BoolExpr, got {type(expr).__name__}")
    return (
        expr._native
        if expr._native is not None
        else rust_mod.RustBoolExpr.from_spec(expr.spec)
    )


def to_rust_formula(expr: FormulaExpr, rust_mod: Any) -> Any:
    """将 FormulaExpr 转为 RustFormulaExpr，必要时从规范规格延迟构造原生句柄。"""
    if not isinstance(expr, FormulaExpr):
        raise TypeError(f"expected FormulaExpr, got {type(expr).__name__}")
    return (
        expr._native
        if expr._native is not None
        else rust_mod.RustFormulaExpr.from_spec(expr.spec)
    )


@dataclass(frozen=True, slots=True)
class CompiledRuleIndex[T]:
    """基于启动期常量折叠与 ConditionFilter 构建的规则筛选索引。"""

    condition_filter: ConditionFilter[tuple[T, BoolExpr | None]]
    rule_count: int
    folded_false_count: int

    def __len__(self) -> int:
        """返回索引内保留的活跃规则数量。"""
        return self.rule_count


class _AttrOnlySnapshotView:
    """供 match_rules 传入 ConditionFilter 的纯属性代理，彻底消除属性与方法名碰撞。"""

    __slots__ = ("_query",)

    def __init__(self, query: SymbolQuery) -> None:
        object.__setattr__(self, "_query", query)

    def __getattribute__(self, name: str) -> Any:
        query = object.__getattribute__(self, "_query")
        return query.resolve(name)


class _QuerySnapshotView:
    """供 ConditionFilter 与 pure_expr 复用的只读快照代理，避免内部槽位与双下划线碰撞。"""

    __slots__ = ("_known_symbols", "_query")

    def __init__(
        self, query: SymbolQuery, known_symbols: frozenset[str]
    ) -> None:
        object.__setattr__(self, "_query", query)
        object.__setattr__(self, "_known_symbols", known_symbols)

    def __getattribute__(self, name: str) -> Any:
        query = object.__getattribute__(self, "_query")
        known = object.__getattribute__(self, "_known_symbols")
        if name == "eval_predicate" and name not in known:
            return query.resolve_bool
        if name == "eval_formula" and name not in known:
            return query.resolve_number
        if name == "__class__" and name not in known:
            return object.__getattribute__(self, "__class__")
        return query.resolve(name)


class SymbolQuery:
    """单次只读状态查询会话，跨表达式与规则筛选共享符号与角色记忆化缓存。"""

    __slots__ = ("_known_symbols", "_native", "_py", "_rust_mod", "_snapshot")

    def __init__(
        self,
        *,
        native: Any = None,
        py_query: _PySymbolQuery | None = None,
        rust_mod: Any = None,
        known_symbols: frozenset[str] = frozenset(),
    ) -> None:
        """使用原生或纯 Python 查询后端初始化会话。"""
        self._native = native
        self._py = py_query
        self._rust_mod = rust_mod
        self._known_symbols = known_symbols
        self._snapshot: _QuerySnapshotView | None = None

    @property
    def snapshot(self) -> _QuerySnapshotView:
        """返回与本查询共享缓存的只读快照视图，可直接传入 ConditionFilter.match。"""
        if self._snapshot is None:
            self._snapshot = _QuerySnapshotView(self, self._known_symbols)
        return self._snapshot

    def eval_bool(self, expr: BoolExpr) -> bool:
        """在当前查询会话上求值布尔表达式。"""
        if not isinstance(expr, BoolExpr):
            raise TypeError(f"expected BoolExpr, got {type(expr).__name__}")
        if self._native is not None:
            return bool(
                call_rust(
                    self._native.eval_bool, to_rust_bool(expr, self._rust_mod)
                )
            )
        assert self._py is not None
        return self._py.eval_bool(expr)

    def eval_formula(self, expr: FormulaExpr) -> Fraction:
        """在当前查询会话上求值精确有理数公式表达式。"""
        if not isinstance(expr, FormulaExpr):
            raise TypeError(f"expected FormulaExpr, got {type(expr).__name__}")
        if self._native is not None:
            return call_rust(
                self._native.eval_formula, to_rust_formula(expr, self._rust_mod)
            )
        assert self._py is not None
        return self._py.eval_formula(expr)

    def resolve(self, symbol_ref: str) -> SymbolValue:
        """解析符号引用（支持可选 role: 前缀）并返回规范符号值。"""
        if self._native is not None:
            return call_rust(self._native.resolve, symbol_ref)
        assert self._py is not None
        return self._py.resolve(symbol_ref)

    def resolve_bool(self, symbol_ref: str) -> bool:
        """解析布尔符号引用。"""
        if self._native is not None:
            return bool(call_rust(self._native.resolve_bool, symbol_ref))
        assert self._py is not None
        return self._py.resolve_bool(symbol_ref)

    def resolve_number(self, symbol_ref: str) -> Fraction:
        """解析精确有理数或整数符号引用并返回 Fraction。"""
        if self._native is not None:
            return call_rust(self._native.resolve_number, symbol_ref)
        assert self._py is not None
        return self._py.resolve_number(symbol_ref)

    def resolve_role(self, role: str) -> str | None:
        """解析角色槽位对应的在场角色 ID，允许缺失时返回 None。"""
        if self._native is not None:
            return call_rust(self._native.resolve_role, role)
        assert self._py is not None
        return self._py.resolve_role(role)

    def eval_union(self, name: str) -> bool:
        """求值已编译的开放联合条件槽位。"""
        if self._native is not None:
            return bool(call_rust(self._native.eval_union, name))
        assert self._py is not None
        return self._py.eval_union(name)

    def eval_adjuster(self, name: str) -> Fraction:
        """求值已编译的公式调节槽位。"""
        if self._native is not None:
            return call_rust(self._native.eval_adjuster, name)
        assert self._py is not None
        return self._py.eval_adjuster(name)

    def match_rules[T](self, rule_index: CompiledRuleIndex[T]) -> list[T]:
        """先经 ConditionFilter 粗筛再对残余条件求值，全程复用单查询符号缓存。"""
        candidates = rule_index.condition_filter.match(
            _AttrOnlySnapshotView(self),
            predicate_eval=lambda _snap, name: self.resolve_bool(name),
        )
        return [
            payload
            for payload, residual in candidates
            if residual is None or self.eval_bool(residual)
        ]

    def stats(self) -> QueryStats:
        """返回本查询的缓存命中、未命中、回调调用与角色解析统计。"""
        if self._native is not None:
            hits, misses, cb_calls, role_res = self._native.stats()
        else:
            assert self._py is not None
            hits, misses, cb_calls, role_res = self._py.stats()
        return QueryStats(hits, misses, cb_calls, role_res)

    def callback_counts(self) -> dict[str, int]:
        """返回本查询内各命名受追踪回调的调用次数映射。"""
        if self._native is not None:
            return dict(self._native.callback_counts())
        assert self._py is not None
        return self._py.callback_counts()
