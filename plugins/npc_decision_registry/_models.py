"""
NPC 决策登记表模型与参数校验（plugins.npc_decision_registry._models）
===================================================================
声明 NPC 候选规则、行动计划与构建器登记项的不可变数据结构及入参校验辅助。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from Script.Kernel import contract

type DecisionId = int | str
""" NPC 决策构建器标识：兼容旧版整数状态机编号与插件命名空间字符串 """


@dataclass(frozen=True, slots=True)
class DecisionPlan:
    """NPC 决策构建器产出的只读行动计划"""

    action_id: str
    duration: int = 1
    action_data: object = None

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id:
            raise ValueError(
                f"action_id must be non-empty str, got {self.action_id!r}"
            )
        if type(self.duration) is not int or self.duration < 1:
            raise ValueError(
                f"duration must be int >= 1, got {self.duration!r}"
            )


type CandidateEvaluator = Callable[[contract.BaseView, str], float]
""" 单个 NPC 候选规则只读评估函数签名：(view, who) -> float """

type DecisionBuilder = Callable[[contract.BaseView, str], DecisionPlan | None]
""" 单个 NPC 行动计划构建函数签名：(view, who) -> DecisionPlan | None """


@dataclass(frozen=True, slots=True)
class CandidateRuleEntry:
    """已登记的单个 NPC 候选规则项"""

    rule_id: str
    tier: int
    decision_id: DecisionId
    owner: str
    premises: tuple[str, ...] = ()
    evaluator: CandidateEvaluator | None = None
    order: int = 0
    always_on: bool = False


@dataclass(frozen=True, slots=True)
class DecisionBuilderEntry:
    """已登记的单个 NPC 行动计划构建器项"""

    decision_id: DecisionId
    owner: str
    builder: DecisionBuilder
    always_on: bool = False


def check_non_empty_str(value: object, label: str) -> str:
    """校验非空字符串参数"""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty str, got {value!r}")
    return value


def check_decision_id(decision_id: object) -> DecisionId:
    """校验决策标识为精确整数或非空字符串"""
    if type(decision_id) is int:
        return decision_id
    if isinstance(decision_id, str) and decision_id:
        return decision_id
    raise ValueError(
        f"decision_id must be int or non-empty str, got {decision_id!r}"
    )


def check_premises(premises: Sequence[str], rule_id: str) -> tuple[str, ...]:
    """校验前提名序列并按原序去重"""
    if isinstance(premises, (str, bytes)):
        raise TypeError(
            f"premises for {rule_id!r} must be a sequence of str, got {type(premises).__name__}"
        )
    out: list[str] = []
    seen: set[str] = set()
    for item in premises:
        checked = check_non_empty_str(item, f"premise in {rule_id!r}")
        if checked not in seen:
            seen.add(checked)
            out.append(checked)
    return tuple(out)


def check_weight(result: object, label: str) -> float:
    """校验候选规则或前提权重返回值并归一化为浮点数"""
    if isinstance(result, bool):
        return float(int(result))
    if isinstance(result, (int, float)):
        return float(result)
    raise TypeError(
        f"npc_decision_registry {label!r} must return int | float | bool, got {result!r}"
    )


def check_plan(result: object, decision_id: DecisionId) -> DecisionPlan | None:
    """校验构建器返回值为 DecisionPlan 或 None"""
    if result is None:
        return None
    if not isinstance(result, DecisionPlan):
        raise TypeError(
            f"npc_decision_registry builder {decision_id!r} must return DecisionPlan | None, got {result!r}"
        )
    return result


def build_rule_entry(
    rule_id: str,
    tier: int,
    decision_id: DecisionId,
    *,
    premises: Sequence[str] = (),
    evaluator: CandidateEvaluator | None = None,
    owner: str | None = None,
    order: int = 0,
    always_on: bool = False,
) -> CandidateRuleEntry:
    """校验并构造不可变的 CandidateRuleEntry。"""
    checked_id = check_non_empty_str(rule_id, "rule_id")
    if type(tier) is not int:
        raise TypeError(
            f"rule tier for {checked_id!r} must be int, got {tier!r}"
        )
    checked_decision = check_decision_id(decision_id)
    checked_premises = check_premises(premises, checked_id)
    if evaluator is not None and not callable(evaluator):
        raise TypeError(
            f"rule evaluator for {checked_id!r} must be callable or None, got {evaluator!r}"
        )
    if owner is None:
        if evaluator is None:
            raise ValueError(
                f"rule {checked_id!r} without evaluator requires explicit owner"
            )
        resolved_owner = evaluator.__module__
    else:
        resolved_owner = owner
    resolved_owner = check_non_empty_str(resolved_owner, "rule owner")
    if type(order) is not int:
        raise TypeError(
            f"rule order for {checked_id!r} must be int, got {order!r}"
        )
    if not isinstance(always_on, bool):
        raise TypeError(
            f"rule always_on for {checked_id!r} must be bool, got {always_on!r}"
        )
    return CandidateRuleEntry(
        rule_id=checked_id,
        tier=tier,
        decision_id=checked_decision,
        owner=resolved_owner,
        premises=checked_premises,
        evaluator=evaluator,
        order=order,
        always_on=always_on,
    )


def build_builder_entry(
    decision_id: DecisionId,
    builder: DecisionBuilder,
    *,
    owner: str | None = None,
    always_on: bool = False,
) -> DecisionBuilderEntry:
    """校验并构造不可变的 DecisionBuilderEntry。"""
    checked_id = check_decision_id(decision_id)
    if not callable(builder):
        raise TypeError(
            f"decision builder for {checked_id!r} must be callable, got {builder!r}"
        )
    resolved_owner = check_non_empty_str(
        builder.__module__ if owner is None else owner, "builder owner"
    )
    if not isinstance(always_on, bool):
        raise TypeError(
            f"builder always_on for {checked_id!r} must be bool, got {always_on!r}"
        )
    return DecisionBuilderEntry(
        decision_id=checked_id,
        owner=resolved_owner,
        builder=builder,
        always_on=always_on,
    )
