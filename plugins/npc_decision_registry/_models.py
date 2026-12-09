"""
NPC 决策注册表数据模型与候选编译辅助（_models）
=============================================
定义不可变候选条目 DecisionCandidate、只读解释结果 DecisionExplanation
及已编译内部记录 CompiledCandidate 与行动构造辅助函数。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from Script.Kernel import core
from plugins.condition_filter import AttrContains, AttrEq, Condition, Pred
from plugins.expr import BoolExpr, FormulaExpr
from plugins.npc_decision_registry._expr import (
    SafeContainsInterner,
    coerce_weight,
    rewrite_formula_contains,
    split_condition_expr,
)
from plugins.sampling import SamplingRng

PLUGIN_ID = "npc_decision_registry"
""" 插件逻辑标识 """

type ActionBuilder = Callable[[core.GameState, str], core.Action | None]
type WeightFn = Callable[[core.GameState, str], float | int | Fraction]
type WeightSpec = float | int | Fraction | FormulaExpr | WeightFn
type RngProvider = Callable[[core.GameState, str], SamplingRng]


def require_non_empty_str(value: object, name: str) -> str:
    """校验非空白字符串并归一化为内置 str。"""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    text = value if type(value) is str else str.__str__(value)
    if not text.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return text


@dataclass(frozen=True, slots=True)
class DecisionCandidate:
    """不可变 NPC 决策候选条目，声明行动构造、过滤条件、权重与归属模块。"""

    candidate_id: str
    action_id: str | None = None
    build_action: ActionBuilder | None = None
    conditions: tuple[Condition, ...] = ()
    condition_expr: BoolExpr | None = None
    weight: WeightSpec = 1.0
    tags: frozenset[str] = frozenset()
    module: str = ""

    def __post_init__(self) -> None:
        """校验候选标识、行动来源、条件元组、标签集合与静态权重合法性。"""
        cid = require_non_empty_str(self.candidate_id, "candidate_id")
        object.__setattr__(self, "candidate_id", cid)
        if self.action_id is not None:
            aid = require_non_empty_str(self.action_id, "action_id")
            object.__setattr__(self, "action_id", aid)
        if self.build_action is not None and not callable(self.build_action):
            raise TypeError(
                "build_action must be callable or None, "
                f"got {type(self.build_action).__name__}"
            )
        if self.action_id is None and self.build_action is None:
            raise ValueError(
                f"candidate {cid!r} requires at least one of "
                "action_id or build_action"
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
        if not isinstance(self.module, str):
            raise TypeError(
                f"module must be str, got {type(self.module).__name__}"
            )
        if not isinstance(self.weight, FormulaExpr) and not callable(
            self.weight
        ):
            coerce_weight(self.weight, allow_negative=False)


@dataclass(frozen=True, slots=True)
class DecisionExplanation:
    """只读 NPC 决策解释结果，记录过筛候选、有效权重、选中项、行动及所用种子。"""

    eligible: tuple[DecisionCandidate, ...]
    weights: tuple[tuple[str, float], ...]
    chosen: DecisionCandidate | None
    action: core.Action | None
    seed: int | None


@dataclass(frozen=True, slots=True)
class CompiledCandidate:
    """已编译候选内部记录，缓存预提取条件、残余布尔表达式与权重公式句柄。"""

    candidate: DecisionCandidate
    filter_conditions: tuple[Condition, ...]
    residual_expr: BoolExpr | None
    always_false: bool
    static_weight: float | None
    weight_formula: FormulaExpr | None
    weight_fn: WeightFn | None


def compile_candidate(
    candidate: DecisionCandidate, intern_contains: SafeContainsInterner
) -> CompiledCandidate:
    """将显式 AttrContains 转为安全谓词，并仅从 condition_expr 提取 AttrEq 留存残余表达式。"""
    conditions: list[Condition] = []
    for cond in candidate.conditions:
        if isinstance(cond, AttrContains):
            conditions.append(Pred(intern_contains(cond.attr, cond.value)))
        else:
            conditions.append(cond)
    residual: BoolExpr | None = None
    always_false = False
    if candidate.condition_expr is not None:
        lifted, residual, always_false = split_condition_expr(
            candidate.condition_expr, intern_contains
        )
        conditions.extend(lifted)
    static_weight: float | None = None
    weight_formula: FormulaExpr | None = None
    weight_fn: WeightFn | None = None
    raw_weight = candidate.weight
    if isinstance(raw_weight, FormulaExpr):
        weight_formula = rewrite_formula_contains(raw_weight, intern_contains)
    elif callable(raw_weight):
        weight_fn = raw_weight
    else:
        static_weight = coerce_weight(raw_weight, allow_negative=False)
    return CompiledCandidate(
        candidate=candidate,
        filter_conditions=tuple(conditions),
        residual_expr=residual,
        always_false=always_false,
        static_weight=static_weight,
        weight_formula=weight_formula,
        weight_fn=weight_fn,
    )


def build_candidate_action(
    candidate: DecisionCandidate, game: core.GameState, who: str
) -> core.Action | None:
    """按候选的 build_action 或 action_id 构造并校验归属 who 的内核行动。"""
    if candidate.build_action is not None:
        built = candidate.build_action(game, who)
        if built is None:
            return None
        if not isinstance(built, core.Action):
            raise TypeError(
                f"candidate {candidate.candidate_id!r} build_action returned "
                f"{type(built).__name__}, expected Action or None"
            )
        if built.who != who:
            raise ValueError(
                f"candidate {candidate.candidate_id!r} build_action returned "
                f"action for {built.who!r}, expected {who!r}"
            )
        return built
    assert candidate.action_id is not None
    return core.Action(who, candidate.action_id, None, game.clock, 1)
