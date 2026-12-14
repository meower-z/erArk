"""
NPC 决策登记表核心实现（plugins.npc_decision_registry._registry）
===============================================================
维护启动期登记的 NPC 候选规则表与行动计划构建器表，
提供纯只读评估、分层筛选与运行态只读视图调用。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from plugins.npc_decision_registry._models import (
    CandidateEvaluator,
    CandidateRuleEntry,
    DecisionBuilder,
    DecisionBuilderEntry,
    DecisionId,
    DecisionPlan,
    build_builder_entry,
    build_rule_entry,
    check_non_empty_str,
    check_plan,
    check_weight,
)
from Script.Kernel import contract


class NpcDecisionRegistry:
    """按显式排序位与登记顺序排列的 NPC 候选规则与构建器登记表"""

    def __init__(self) -> None:
        self._rule_defs: dict[str, tuple[int, CandidateRuleEntry]] = {}
        self._rule_seq: int = 0
        self._active_rules: tuple[CandidateRuleEntry, ...] = ()
        self._active_rule_map: dict[str, CandidateRuleEntry] = {}
        self._active_by_tier: dict[int, tuple[CandidateRuleEntry, ...]] = {}
        self._active_builders: dict[DecisionId, DecisionBuilderEntry] = {}

    def _refresh_rules(self) -> None:
        ordered = sorted(
            self._rule_defs.values(), key=lambda item: (item[1].order, item[0])
        )
        rules = tuple(entry for _seq, entry in ordered)
        self._active_rules = rules
        self._active_rule_map = {entry.rule_id: entry for entry in rules}
        grouped: dict[int, list[CandidateRuleEntry]] = {}
        for entry in rules:
            grouped.setdefault(entry.tier, []).append(entry)
        self._active_by_tier = {
            tier: tuple(items) for tier, items in grouped.items()
        }

    def register_rule(
        self,
        rule_id: str,
        tier: int,
        decision_id: DecisionId,
        *,
        premises: Sequence[str] = (),
        evaluator: CandidateEvaluator | None = None,
        owner: str | None = None,
        order: int = 0,
    ) -> None:
        """登记 NPC 候选规则；重名拒绝"""
        entry = build_rule_entry(
            rule_id,
            tier,
            decision_id,
            premises=premises,
            evaluator=evaluator,
            owner=owner,
            order=order,
        )
        if entry.rule_id in self._rule_defs:
            existing = self._rule_defs[entry.rule_id][1]
            raise ValueError(
                f"NPC 决策规则 {entry.rule_id!r} 已注册给 {existing.owner!r}，"
                f"不能再注册给 {entry.owner!r}"
            )
        self._rule_seq += 1
        self._rule_defs[entry.rule_id] = (self._rule_seq, entry)
        self._refresh_rules()

    def unregister_rule(
        self, rule_id: str, *, owner: str | None = None
    ) -> None:
        """移除已登记的 NPC 候选规则"""
        existing = self._rule_defs.get(rule_id)
        if existing is None:
            return
        if owner is not None and existing[1].owner != owner:
            return
        self._rule_defs.pop(rule_id, None)
        self._refresh_rules()

    def get_rule(self, rule_id: str) -> CandidateRuleEntry | None:
        """按规则标识查询已登记的候选规则"""
        return self._active_rule_map.get(rule_id)

    def has_rule(self, rule_id: str) -> bool:
        """判断指定候选规则是否已登记"""
        return rule_id in self._active_rule_map

    def active_rules(self) -> tuple[CandidateRuleEntry, ...]:
        """按执行顺序返回全部已登记的候选规则"""
        return self._active_rules

    def rule_ids(self) -> tuple[str, ...]:
        """按执行顺序返回全部已登记的候选规则标识"""
        return tuple(entry.rule_id for entry in self._active_rules)

    def rules_for_tier(self, tier: int) -> tuple[CandidateRuleEntry, ...]:
        """按执行顺序返回指定分层下的全部已登记候选规则"""
        return self._active_by_tier.get(tier, ())

    def active_tiers(self) -> tuple[int, ...]:
        """返回存在已登记候选规则的分层升序元组"""
        return tuple(sorted(self._active_by_tier))

    def register_builder(
        self,
        decision_id: DecisionId,
        builder: DecisionBuilder,
        *,
        owner: str | None = None,
    ) -> None:
        """登记 NPC 行动计划构建器；重名拒绝"""
        entry = build_builder_entry(decision_id, builder, owner=owner)
        checked_id = entry.decision_id
        existing = self._active_builders.get(checked_id)
        if existing is not None:
            raise ValueError(
                f"NPC 决策构建器 {checked_id!r} 已注册给 {existing.owner!r}，"
                f"不能再注册给 {entry.owner!r}"
            )
        self._active_builders[checked_id] = entry

    def unregister_builder(
        self, decision_id: DecisionId, *, owner: str | None = None
    ) -> None:
        """移除已登记的 NPC 行动计划构建器"""
        existing = self._active_builders.get(decision_id)
        if existing is None:
            return
        if owner is not None and existing.owner != owner:
            return
        self._active_builders.pop(decision_id, None)

    def get_builder(
        self, decision_id: DecisionId
    ) -> DecisionBuilderEntry | None:
        """按决策标识查询已登记的行动计划构建器"""
        return self._active_builders.get(decision_id)

    def has_builder(self, decision_id: DecisionId) -> bool:
        """判断指定决策标识是否已登记构建器"""
        return decision_id in self._active_builders

    def active_builders(self) -> tuple[DecisionBuilderEntry, ...]:
        """返回全部已登记的行动计划构建器"""
        return tuple(self._active_builders.values())

    def builder_ids(self) -> tuple[DecisionId, ...]:
        """返回全部已登记的行动计划构建器标识"""
        return tuple(self._active_builders)

    def _eval_premises(
        self,
        rule: CandidateRuleEntry,
        premise_eval: Callable[[str], float] | None,
    ) -> float | None:
        if not rule.premises:
            return 0.0
        if premise_eval is None:
            raise ValueError(
                f"rule {rule.rule_id!r} requires premise_eval for {rule.premises!r}"
            )
        total = 0.0
        for premise in rule.premises:
            weight = check_weight(premise_eval(premise), rule.rule_id)
            if weight <= 0.0:
                return None
            total += weight
        return total

    def evaluate_rule(
        self,
        rule: CandidateRuleEntry,
        view: contract.ReadView,
        who: str,
        *,
        premise_eval: Callable[[str], float] | None = None,
    ) -> float:
        """使用指定只读视图纯函数式求值单条候选规则权重，不命中时返回 0.0"""
        checked_who = check_non_empty_str(who, "who")
        total = self._eval_premises(rule, premise_eval)
        if total is None:
            return 0.0
        if rule.evaluator is not None:
            weight = check_weight(
                rule.evaluator(view.read_for_plugin(rule.owner), checked_who),
                rule.rule_id,
            )
            if weight <= 0.0:
                return 0.0
            total += weight
        if not rule.premises and rule.evaluator is None:
            return 1.0
        return total

    def collect_tier_candidates(
        self,
        tier: int,
        view: contract.ReadView,
        who: str,
        *,
        premise_eval: Callable[[str], float] | None = None,
    ) -> tuple[tuple[CandidateRuleEntry, float], ...]:
        """使用指定只读视图纯函数式收集指定分层全部命中的候选规则及其权重"""
        checked_who = check_non_empty_str(who, "who")
        hits: list[tuple[CandidateRuleEntry, float]] = []
        for rule in self.rules_for_tier(tier):
            weight = self.evaluate_rule(
                rule, view, checked_who, premise_eval=premise_eval
            )
            if weight > 0.0:
                hits.append((rule, weight))
        return tuple(hits)

    def collect_decision(
        self, decision_id: DecisionId, view: contract.ReadView, who: str
    ) -> DecisionPlan | None:
        """使用指定只读视图纯函数式运行构建器并产出行动计划"""
        checked_who = check_non_empty_str(who, "who")
        entry = self._active_builders.get(decision_id)
        if entry is None:
            raise KeyError(decision_id)
        return check_plan(
            entry.builder(view.read_for_plugin(entry.owner), checked_who),
            decision_id,
        )

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的决策规则与构建器"""
        for rule in self.active_rules():
            if stale(rule.owner):
                self.unregister_rule(rule.rule_id)
        for builder in self.active_builders():
            if stale(builder.owner):
                self.unregister_builder(builder.decision_id)
