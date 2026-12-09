"""
对话注册表数据模型、策略校验与条目编译辅助（_models）
===================================================
定义不可变对话条目 DialogueEntry、饱和度策略 SaturationPolicy、
选择结果 DialogueSelection、诊断解释 DialogueExplanation 及安全渲染辅助。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
import math
from types import MappingProxyType
from typing import Any

from Script.Kernel import core
from plugins.condition_filter import AttrContains, AttrEq, Condition, Pred
from plugins.dialogue_registry._expr import (
    SafeContainsInterner,
    coerce_weight,
    render_template,
    rewrite_formula_contains,
    split_condition_expr,
)
from plugins.expr import BoolExpr, FormulaExpr
from plugins.sampling import SamplingRng

PLUGIN_ID = "dialogue_registry"
""" 插件逻辑标识 """

type TextBuilder = Callable[[core.GameState, str, Mapping[str, Any]], str]
type WeightFn = Callable[[core.GameState, str], float | int | Fraction]
type WeightSpec = float | int | Fraction | FormulaExpr | WeightFn
type RngProvider = Callable[[core.GameState, str, str], SamplingRng]


def require_non_empty_str(value: object, name: str) -> str:
    """校验非空白字符串并归一化为内置 str。"""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    text = value if type(value) is str else str.__str__(value)
    if not text.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return text


def require_unit_float(value: object, name: str, *, allow_zero: bool) -> float:
    """校验有限浮点参数落在 [0.0, 1.0] 或 (0.0, 1.0] 区间内。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be float, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if allow_zero:
        if not (0.0 <= num <= 1.0):
            raise ValueError(f"{name} must be in [0.0, 1.0], got {value!r}")
    elif not (0.0 < num <= 1.0):
        raise ValueError(f"{name} must be in (0.0, 1.0], got {value!r}")
    return num


@dataclass(frozen=True, slots=True)
class DialogueEntry:
    """不可变对话条目，声明触发器、文本模板或生成器、条件、权重、多标签与冷却步数。"""

    entry_id: str
    trigger: str
    text: str | TextBuilder
    conditions: tuple[Condition, ...] = ()
    condition_expr: BoolExpr | None = None
    weight: WeightSpec = 1.0
    tags: frozenset[str] = frozenset()
    cooldown_steps: int = 0
    module: str = ""

    def __post_init__(self) -> None:
        """校验对话条目标识、触发器、文本来源、标签、冷却步数与静态权重。"""
        eid = require_non_empty_str(self.entry_id, "entry_id")
        trig = require_non_empty_str(self.trigger, "trigger")
        object.__setattr__(self, "entry_id", eid)
        object.__setattr__(self, "trigger", trig)
        if isinstance(self.text, str):
            require_non_empty_str(self.text, "text")
        elif not callable(self.text):
            raise TypeError(
                f"text must be str or callable, got {type(self.text).__name__}"
            )
        if not isinstance(self.conditions, tuple):
            raise TypeError(
                "conditions must be a tuple of Condition, "
                f"got {type(self.conditions).__name__}"
            )
        for cond in self.conditions:
            if not isinstance(cond, (AttrEq, AttrContains, Pred)):
                raise TypeError(
                    "conditions elements must be AttrEq, AttrContains, or Pred, "
                    f"got {type(cond).__name__}"
                )
        if self.condition_expr is not None and not isinstance(
            self.condition_expr, BoolExpr
        ):
            raise TypeError(
                "condition_expr must be BoolExpr or None, "
                f"got {type(self.condition_expr).__name__}"
            )
        if not isinstance(self.tags, frozenset):
            raise TypeError(
                f"tags must be frozenset[str], got {type(self.tags).__name__}"
            )
        for tag in self.tags:
            require_non_empty_str(tag, "tag")
        if (
            isinstance(self.cooldown_steps, bool)
            or not isinstance(self.cooldown_steps, int)
            or self.cooldown_steps < 0
        ):
            raise ValueError(
                f"cooldown_steps must be int >= 0, got {self.cooldown_steps!r}"
            )
        if not isinstance(self.module, str):
            raise TypeError(
                f"module must be str, got {type(self.module).__name__}"
            )
        if not isinstance(self.weight, FormulaExpr) and not callable(
            self.weight
        ):
            coerce_weight(self.weight, allow_negative=False)


@dataclass(frozen=True, slots=True)
class SaturationPolicy:
    """不可变多标签饱和度反重复策略，定义条目衰减、标签衰减、滑动窗口与权重倍率下限。"""

    entry_decay: float = 0.5
    tag_decay: float = 0.75
    recency_window: int = 10
    min_weight_floor: float = 0.05

    def __post_init__(self) -> None:
        """校验各衰减系数、窗口长度与权重下限在合法闭开区间内。"""
        object.__setattr__(
            self,
            "entry_decay",
            require_unit_float(
                self.entry_decay, "entry_decay", allow_zero=False
            ),
        )
        object.__setattr__(
            self,
            "tag_decay",
            require_unit_float(self.tag_decay, "tag_decay", allow_zero=False),
        )
        if (
            isinstance(self.recency_window, bool)
            or not isinstance(self.recency_window, int)
            or self.recency_window < 0
        ):
            raise ValueError(
                f"recency_window must be int >= 0, got {self.recency_window!r}"
            )
        object.__setattr__(
            self,
            "min_weight_floor",
            require_unit_float(
                self.min_weight_floor, "min_weight_floor", allow_zero=True
            ),
        )


@dataclass(frozen=True, slots=True)
class DialogueSelection:
    """不可变对话选择结果，携带选中条目、渲染正文、衰减后有效权重及不可见短路标记。"""

    entry: DialogueEntry | None
    rendered_text: str | None
    effective_weight: float
    skipped_invisible: bool = False


@dataclass(frozen=True, slots=True)
class DialogueExplanation:
    """只读对话选择解释结果，记录短路状态、全部过筛条目、衰减后权重、选中项与所用种子。"""

    trigger: str
    skipped_invisible: bool
    eligible: tuple[DialogueEntry, ...]
    weights: tuple[tuple[str, float], ...]
    chosen: DialogueEntry | None
    rendered_text: str | None
    seed: int | None
    selection: DialogueSelection


@dataclass(frozen=True, slots=True)
class CompiledEntry:
    """已编译对话条目内部记录，缓存预提取条件、残余布尔表达式与权重公式句柄。"""

    entry: DialogueEntry
    filter_conditions: tuple[Condition, ...]
    residual_expr: BoolExpr | None
    always_false: bool
    static_weight: float | None
    weight_formula: FormulaExpr | None
    weight_fn: WeightFn | None


def compile_entry(
    entry: DialogueEntry, intern_contains: SafeContainsInterner
) -> CompiledEntry:
    """将显式 AttrContains 转为安全谓词，并仅从 condition_expr 提取 AttrEq 留存残余表达式。"""
    conditions: list[Condition] = []
    for cond in entry.conditions:
        if isinstance(cond, AttrContains):
            conditions.append(Pred(intern_contains(cond.attr, cond.value)))
        else:
            conditions.append(cond)
    residual: BoolExpr | None = None
    always_false = False
    if entry.condition_expr is not None:
        lifted, residual, always_false = split_condition_expr(
            entry.condition_expr, intern_contains
        )
        conditions.extend(lifted)
    static_weight: float | None = None
    weight_formula: FormulaExpr | None = None
    weight_fn: WeightFn | None = None
    raw_weight = entry.weight
    if isinstance(raw_weight, FormulaExpr):
        weight_formula = rewrite_formula_contains(raw_weight, intern_contains)
    elif callable(raw_weight):
        weight_fn = raw_weight
    else:
        static_weight = coerce_weight(raw_weight, allow_negative=False)
    return CompiledEntry(
        entry=entry,
        filter_conditions=tuple(conditions),
        residual_expr=residual,
        always_false=always_false,
        static_weight=static_weight,
        weight_formula=weight_formula,
        weight_fn=weight_fn,
    )


def render_entry_text(
    entry: DialogueEntry,
    game: core.GameState,
    who: str,
    trigger: str,
    context: Mapping[str, Any] | None,
) -> str:
    """使用默认键与调用方上下文安全渲染对话模板或调用文本生成回调。"""
    merged: dict[str, Any] = {
        "who": who,
        "trigger": trigger,
        "clock": game.clock,
    }
    if context is not None:
        merged.update(context)
    if callable(entry.text):
        rendered = entry.text(game, who, MappingProxyType(merged))
        return require_non_empty_str(rendered, "rendered dialogue text")
    rendered = render_template(entry.text, merged)
    return require_non_empty_str(rendered, "rendered dialogue text")


def empty_explanation(
    trigger: str,
    *,
    skipped_invisible: bool = False,
    eligible: tuple[DialogueEntry, ...] = (),
    weights: tuple[tuple[str, float], ...] = (),
    seed: int | None = None,
) -> DialogueExplanation:
    """构造无选中条目的不可变 DialogueExplanation 与配套 DialogueSelection。"""
    sel = DialogueSelection(
        entry=None,
        rendered_text=None,
        effective_weight=0.0,
        skipped_invisible=skipped_invisible,
    )
    return DialogueExplanation(
        trigger=trigger,
        skipped_invisible=skipped_invisible,
        eligible=eligible,
        weights=weights,
        chosen=None,
        rendered_text=None,
        seed=seed,
        selection=sel,
    )
