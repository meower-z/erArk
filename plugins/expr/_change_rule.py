"""
按需原生回调的声明式变更规则规格与精确取整工具（_change_rule）：
定义不可变数据类 ChangeRule 及其严格构造期校验、动态回调节点检测与四类精确取整策略。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
import math
from typing import Any, Literal

from Script.Kernel import core
from plugins.expr._expr import BoolExpr, FormulaExpr
from plugins.expr._fallback import to_fraction

type RoundMode = Literal["exact", "int", "floor", "trunc"]
type RuleScope = Literal["character", "global"]
type RuleMode = Literal["value", "add"]

_VALID_ROUND_MODES: frozenset[str] = frozenset(
    ("exact", "int", "floor", "trunc")
)
_VALID_SCOPES: frozenset[str] = frozenset(("character", "global"))
_VALID_MODES: frozenset[str] = frozenset(("value", "add"))


def spec_has_callbacks(spec: tuple[Any, ...]) -> bool:
    """递归检查已校验布尔或公式规格元组中是否包含动态 callback 节点。"""
    tag = spec[0]
    if tag == "callback":
        return True
    if tag in (
        "const",
        "attr",
        "attr_eq",
        "attr_in",
        "attr_contains",
        "map_attr",
        "map_eq",
        "map_in",
        "map_present",
        "map_has_attr_key",
    ):
        return False
    if tag in ("neg", "abs", "floor", "trunc", "jitter", "not"):
        return spec_has_callbacks(spec[1])
    if tag in ("add", "mul", "min", "max", "and", "or"):
        return any(spec_has_callbacks(item) for item in spec[1])
    if tag in ("sub", "div"):
        return spec_has_callbacks(spec[1]) or spec_has_callbacks(spec[2])
    if tag == "cmp":
        return spec_has_callbacks(spec[2]) or spec_has_callbacks(spec[3])
    if tag in ("clamp", "if_else"):
        return (
            spec_has_callbacks(spec[1])
            or spec_has_callbacks(spec[2])
            or spec_has_callbacks(spec[3])
        )
    return False


def _validate_bound(value: Any, name: str) -> Fraction | None:
    """校验可选边界值必须是精确 int 或 Fraction，严格拒绝 bool 与 float。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)):
        raise TypeError(
            f"{name} must be int, Fraction, or None, got {type(value).__name__}"
        )
    return to_fraction(value)


@dataclass(frozen=True, slots=True)
class ChangeRule:
    """声明式状态变更规则规格，可按需编译为内核原生回调或纯 Python 回退。"""

    key: str
    formula: FormulaExpr
    condition: BoolExpr | None = None
    scope: RuleScope = "character"
    mode: RuleMode = "value"
    round_mode: RoundMode = "exact"
    min_value: int | Fraction | None = None
    max_value: int | Fraction | None = None
    action_ids: frozenset[str] | None = None
    skip_unchanged: bool = True
    skip_zero: bool = False
    op: str | None = None
    reason: Any = None
    field: str | None = None

    def __post_init__(self) -> None:
        """严格校验键名、表达式、作用域、模式、取整策略、上下界与动作过滤集合。"""
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("ChangeRule.key must be a non-empty str")
        if not isinstance(self.formula, FormulaExpr):
            raise TypeError("ChangeRule.formula must be a FormulaExpr")
        if spec_has_callbacks(self.formula.spec):
            raise ValueError(
                "compiled native callbacks do not support dynamic callback "
                "nodes in formula"
            )
        if self.condition is not None:
            if not isinstance(self.condition, BoolExpr):
                raise TypeError(
                    "ChangeRule.condition must be a BoolExpr or None"
                )
            if spec_has_callbacks(self.condition.spec):
                raise ValueError(
                    "compiled native callbacks do not support dynamic callback "
                    "nodes in condition"
                )
        if self.scope not in _VALID_SCOPES:
            raise ValueError(
                f"invalid scope {self.scope!r}: expected 'character' or 'global'"
            )
        if self.mode not in _VALID_MODES:
            raise ValueError(
                f"invalid mode {self.mode!r}: expected 'value' or 'add'"
            )
        if self.round_mode not in _VALID_ROUND_MODES:
            raise ValueError(
                f"invalid round_mode {self.round_mode!r}: "
                "expected 'exact', 'int', 'floor', or 'trunc'"
            )
        lo = _validate_bound(self.min_value, "min_value")
        hi = _validate_bound(self.max_value, "max_value")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(
                f"min_value ({self.min_value}) cannot exceed "
                f"max_value ({self.max_value})"
            )
        if self.action_ids is not None:
            if not isinstance(self.action_ids, frozenset) or any(
                not isinstance(aid, str) for aid in self.action_ids
            ):
                raise TypeError(
                    "ChangeRule.action_ids must be frozenset[str] or None"
                )
        if not isinstance(self.skip_unchanged, bool):
            raise TypeError("ChangeRule.skip_unchanged must be bool")
        if not isinstance(self.skip_zero, bool):
            raise TypeError("ChangeRule.skip_zero must be bool")
        if self.op is not None and (
            not isinstance(self.op, str) or not self.op
        ):
            raise ValueError("ChangeRule.op must be a non-empty str or None")
        if self.field is not None:
            if not isinstance(self.field, str) or not self.field:
                raise ValueError(
                    "ChangeRule.field must be a non-empty str or None"
                )
            if self.op is not None and self.op != "patch":
                raise ValueError(
                    f"ChangeRule with field requires op='patch' or op=None, got {self.op!r}"
                )
        if self.reason is not None:
            object.__setattr__(self, "reason", core.frozen(self.reason))


def coerce_rational_py(value: Fraction, mode: RoundMode) -> int | Fraction:
    """按指定取整模式将精确有理数转换为 Fraction 或精确 int。"""
    if mode == "exact":
        return value
    if mode == "int":
        return round(value)
    if mode == "floor":
        return math.floor(value)
    return math.trunc(value)


def has_dup_targets_py(rules: Sequence[ChangeRule]) -> bool:
    """检查规则序列中是否存在重复的 (scope, key, field) 写入目标。"""
    seen: set[tuple[RuleScope, str, str | None]] = set()
    for rule in rules:
        pair = (rule.scope, rule.key, rule.field)
        if pair in seen:
            return True
        seen.add(pair)
    return False


def normalize_action_ids(
    action_ids: frozenset[str] | Iterable[str] | None,
) -> frozenset[str] | None:
    """校验并规范化可选的 action_ids 过滤集合，拒绝传入裸 str。"""
    if action_ids is None:
        return None
    if isinstance(action_ids, str):
        raise TypeError("action_ids must be an iterable of str, not str")
    out: set[str] = set()
    for item in action_ids:
        if not isinstance(item, str):
            raise TypeError(
                f"action_ids elements must be str, got {type(item).__name__}"
            )
        out.add(item)
    return frozenset(out)


def validate_rules_seq(rules: Sequence[ChangeRule]) -> tuple[ChangeRule, ...]:
    """校验规则集合类型并冻结为 ChangeRule 元组。"""
    if isinstance(rules, (str, bytes)):
        raise TypeError("rules must be a sequence of ChangeRule")
    out: list[ChangeRule] = []
    for item in rules:
        if not isinstance(item, ChangeRule):
            raise TypeError(
                f"expected ChangeRule instance, got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


def rule_to_wire(rule: ChangeRule) -> tuple[Any, ...]:
    """将已校验 ChangeRule 序列化为传递至 Rust 桥接层的 14 元组规格。"""
    formula_wire = (
        rule.formula._native
        if rule.formula._native is not None
        else rule.formula.spec
    )
    cond_wire = (
        None
        if rule.condition is None
        else (
            rule.condition._native
            if rule.condition._native is not None
            else rule.condition.spec
        )
    )
    return (
        rule.key,
        formula_wire,
        cond_wire,
        rule.scope,
        rule.mode,
        rule.round_mode,
        rule.min_value,
        rule.max_value,
        None if rule.action_ids is None else tuple(sorted(rule.action_ids)),
        rule.skip_unchanged,
        rule.skip_zero,
        rule.op,
        rule.reason,
        rule.field,
    )
