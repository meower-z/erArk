"""
NPC 决策登记表核心实现（plugins.npc_decision_registry._registry）
===============================================================
维护按当前对局会话重建的 NPC 候选规则表与行动计划构建器表，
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
    """按会话活跃归属与显式排序位就地重建的 NPC 候选规则与构建器登记表"""

    def __init__(self) -> None:
        self._rule_defs: dict[str, tuple[int, CandidateRuleEntry]] = {}
        self._rule_seq: int = 0
        self._active_rules: list[CandidateRuleEntry] = []
        self._active_rule_map: dict[str, CandidateRuleEntry] = {}
        self._active_by_tier: dict[int, tuple[CandidateRuleEntry, ...]] = {}
        self._always_on_builders: dict[DecisionId, DecisionBuilderEntry] = {}
        self._builders_by_owner: dict[
            str, dict[DecisionId, DecisionBuilderEntry]
        ] = {}
        self._builder_owners: dict[DecisionId, str] = {}
        self._active_builders: dict[DecisionId, DecisionBuilderEntry] = {}
        self._active_owners: tuple[str, ...] = ()
        self._active_owner_set: frozenset[str] = frozenset()
        self._listeners: list[Callable[[], None]] = []

    def _notify_rebuild(self) -> None:
        for fn in tuple(self._listeners):
            fn()

    def on_rebuild(self, fn: Callable[[], None]) -> None:
        """登记重建同步回调（去重），先立即调用一次并在后续每次活跃表变更时通知"""
        if not callable(fn):
            raise TypeError(f"rebuild listener must be callable, got {fn!r}")
        if fn not in self._listeners:
            self._listeners.append(fn)
        fn()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按当前会话活跃归属顺序就地重建激活候选规则与决策构建器表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        self._active_owner_set = frozenset(deduped)
        owner_rank = {owner: idx for idx, owner in enumerate(deduped)}

        selected: list[tuple[int, int, int, CandidateRuleEntry]] = []
        for seq, entry in self._rule_defs.values():
            if entry.always_on:
                rank = -1
            elif entry.owner in owner_rank:
                rank = owner_rank[entry.owner]
            else:
                continue
            selected.append((entry.order, rank, seq, entry))
        selected.sort(key=lambda item: (item[0], item[1], item[2]))
        self._active_rules.clear()
        self._active_rules.extend(item[3] for item in selected)
        self._active_rule_map = {
            entry.rule_id: entry for entry in self._active_rules
        }

        grouped: dict[int, list[CandidateRuleEntry]] = {}
        for entry in self._active_rules:
            grouped.setdefault(entry.tier, []).append(entry)
        self._active_by_tier = {
            tier: tuple(items) for tier, items in grouped.items()
        }

        self._active_builders.clear()
        self._active_builders.update(self._always_on_builders)
        for owner in deduped:
            bucket = self._builders_by_owner.get(owner)
            if bucket is not None:
                self._active_builders.update(bucket)

        self._notify_rebuild()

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
        always_on: bool = False,
    ) -> None:
        """登记 NPC 候选规则；重名拒绝，常驻或归属活跃时立即生效"""
        entry = build_rule_entry(
            rule_id,
            tier,
            decision_id,
            premises=premises,
            evaluator=evaluator,
            owner=owner,
            order=order,
            always_on=always_on,
        )
        if entry.rule_id in self._rule_defs:
            existing = self._rule_defs[entry.rule_id][1]
            raise ValueError(
                f"NPC 决策规则 {entry.rule_id!r} 已注册给 {existing.owner!r}，"
                f"不能再注册给 {entry.owner!r}"
            )
        self._rule_seq += 1
        self._rule_defs[entry.rule_id] = (self._rule_seq, entry)
        if entry.always_on or entry.owner in self._active_owner_set:
            self.rebuild(self._active_owners)

    def unregister_rule(
        self, rule_id: str, *, owner: str | None = None
    ) -> None:
        """移除已登记的 NPC 候选规则并在当前会话受影响时同步重建"""
        existing = self._rule_defs.get(rule_id)
        if existing is None:
            return
        entry = existing[1]
        if owner is not None and entry.owner != owner:
            return
        self._rule_defs.pop(rule_id, None)
        if entry.always_on or entry.owner in self._active_owner_set:
            self.rebuild(self._active_owners)

    def get_rule(self, rule_id: str) -> CandidateRuleEntry | None:
        """按规则标识查询当前会话已激活的候选规则"""
        return self._active_rule_map.get(rule_id)

    def has_rule(self, rule_id: str) -> bool:
        """判断指定候选规则在当前会话是否已激活"""
        return rule_id in self._active_rule_map

    def active_rules(self) -> tuple[CandidateRuleEntry, ...]:
        """按执行顺序返回当前会话全部已激活的候选规则"""
        return tuple(self._active_rules)

    def rule_ids(self) -> tuple[str, ...]:
        """按执行顺序返回当前会话全部已激活的候选规则标识"""
        return tuple(entry.rule_id for entry in self._active_rules)

    def rules_for_tier(self, tier: int) -> tuple[CandidateRuleEntry, ...]:
        """按执行顺序返回当前会话指定分层下的全部已激活候选规则"""
        return self._active_by_tier.get(tier, ())

    def active_tiers(self) -> tuple[int, ...]:
        """返回当前会话存在激活候选规则的分层升序元组"""
        return tuple(sorted(self._active_by_tier))

    def register_builder(
        self,
        decision_id: DecisionId,
        builder: DecisionBuilder,
        *,
        owner: str | None = None,
        always_on: bool = False,
    ) -> None:
        """登记 NPC 行动计划构建器；同层重复拒绝，活跃归属可覆盖常驻基线"""
        entry = build_builder_entry(
            decision_id, builder, owner=owner, always_on=always_on
        )
        checked_id = entry.decision_id
        if entry.always_on:
            existing = self._always_on_builders.get(checked_id)
            if existing is not None:
                raise ValueError(
                    f"NPC 决策构建器 {checked_id!r} 已常驻注册给 {existing.owner!r}，"
                    f"不能再注册给 {entry.owner!r}"
                )
            self._always_on_builders[checked_id] = entry
            self.rebuild(self._active_owners)
            return
        existing_owner = self._builder_owners.get(checked_id)
        if existing_owner is not None:
            raise ValueError(
                f"NPC 决策构建器 {checked_id!r} 已注册给 {existing_owner!r}，"
                f"不能再注册给 {entry.owner!r}"
            )
        self._builder_owners[checked_id] = entry.owner
        self._builders_by_owner.setdefault(entry.owner, {})[checked_id] = entry
        if entry.owner in self._active_owner_set:
            self.rebuild(self._active_owners)

    def _pop_scoped_builder(self, decision_id: DecisionId, owner: str) -> bool:
        self._builder_owners.pop(decision_id, None)
        bucket = self._builders_by_owner.get(owner)
        if bucket is not None:
            bucket.pop(decision_id, None)
            if not bucket:
                self._builders_by_owner.pop(owner, None)
        return owner in self._active_owner_set

    def unregister_builder(
        self, decision_id: DecisionId, *, owner: str | None = None
    ) -> None:
        """移除已登记的 NPC 行动计划构建器并在当前会话受影响时同步重建"""
        changed = False
        always = self._always_on_builders.get(decision_id)
        if always is not None and (owner is None or always.owner == owner):
            self._always_on_builders.pop(decision_id, None)
            changed = True
        reg_owner = self._builder_owners.get(decision_id)
        if reg_owner is not None and (owner is None or reg_owner == owner):
            if self._pop_scoped_builder(decision_id, reg_owner):
                changed = True
        if changed:
            self.rebuild(self._active_owners)

    def get_builder(
        self, decision_id: DecisionId
    ) -> DecisionBuilderEntry | None:
        """按决策标识查询当前会话已激活的行动计划构建器"""
        return self._active_builders.get(decision_id)

    def has_builder(self, decision_id: DecisionId) -> bool:
        """判断指定决策标识在当前会话是否已激活构建器"""
        return decision_id in self._active_builders

    def active_builders(self) -> tuple[DecisionBuilderEntry, ...]:
        """返回当前会话全部已激活的行动计划构建器"""
        return tuple(self._active_builders.values())

    def builder_ids(self) -> tuple[DecisionId, ...]:
        """返回当前会话全部已激活的行动计划构建器标识"""
        return tuple(self._active_builders)

    def active_owners(self) -> tuple[str, ...]:
        """返回当前会话全部活跃归属标识"""
        return self._active_owners

    def is_owner_active(self, owner: str) -> bool:
        """判断指定归属标识在当前会话是否活跃"""
        return owner in self._active_owner_set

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

    def _eval_rule_with_view(
        self,
        rule: CandidateRuleEntry,
        who: str,
        get_view: Callable[[], contract.BaseView],
        premise_eval: Callable[[str], float] | None,
    ) -> float:
        checked_who = check_non_empty_str(who, "who")
        total = self._eval_premises(rule, premise_eval)
        if total is None:
            return 0.0
        if rule.evaluator is not None:
            weight = check_weight(
                rule.evaluator(get_view(), checked_who), rule.rule_id
            )
            if weight <= 0.0:
                return 0.0
            total += weight
        if not rule.premises and rule.evaluator is None:
            return 1.0
        return total

    def evaluate_rule(
        self,
        rule: CandidateRuleEntry,
        view: contract.BaseView,
        who: str,
        *,
        premise_eval: Callable[[str], float] | None = None,
    ) -> float:
        """使用指定只读视图纯函数式求值单条候选规则权重，不命中时返回 0.0"""
        return self._eval_rule_with_view(rule, who, lambda: view, premise_eval)

    def eval_rule_live(
        self,
        rule: CandidateRuleEntry,
        who: str,
        *,
        premise_eval: Callable[[str], float] | None = None,
    ) -> float:
        """在运行时只读求值单条候选规则，仅在需要 evaluator 时获取归属只读视图"""
        return self._eval_rule_with_view(
            rule, who, lambda: contract.view(rule.owner), premise_eval
        )

    def collect_tier_candidates(
        self,
        tier: int,
        view: contract.BaseView,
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

    def _invoke_builder(
        self,
        decision_id: DecisionId,
        who: str,
        view: contract.BaseView | None,
    ) -> DecisionPlan | None:
        checked_who = check_non_empty_str(who, "who")
        entry = self._active_builders.get(decision_id)
        if entry is None:
            raise KeyError(decision_id)
        resolved = contract.view(entry.owner) if view is None else view
        return check_plan(entry.builder(resolved, checked_who), decision_id)

    def collect_decision(
        self, decision_id: DecisionId, view: contract.BaseView, who: str
    ) -> DecisionPlan | None:
        """使用指定只读视图纯函数式运行激活构建器并产出行动计划"""
        return self._invoke_builder(decision_id, who, view)

    def build_decision(
        self, decision_id: DecisionId, who: str
    ) -> DecisionPlan | None:
        """获取归属只读视图并运行激活构建器产出行动计划"""
        return self._invoke_builder(decision_id, who, None)
