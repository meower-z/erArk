"""
NPC 决策登记表（plugins.npc_decision_registry）
==============================================
基础设施插件：维护按当前对局会话重建的 NPC 候选规则与只读行动计划构建器表，
供旧版 NPC AI 与玩法插件以统一契约接入，不携带任何玩法领域语义。
"""

from __future__ import annotations

from plugins.npc_decision_registry._models import (
    CandidateEvaluator as CandidateEvaluator,
    CandidateRuleEntry as CandidateRuleEntry,
    DecisionBuilder as DecisionBuilder,
    DecisionBuilderEntry as DecisionBuilderEntry,
    DecisionId as DecisionId,
    DecisionPlan as DecisionPlan,
)
from plugins.npc_decision_registry._registry import (
    NpcDecisionRegistry as NpcDecisionRegistry,
)
from Script.Kernel import contract

_REGISTRY = NpcDecisionRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_rule = _REGISTRY.register_rule
unregister_rule = _REGISTRY.unregister_rule
get_rule = _REGISTRY.get_rule
has_rule = _REGISTRY.has_rule
active_rules = _REGISTRY.active_rules
rule_ids = _REGISTRY.rule_ids
rules_for_tier = _REGISTRY.rules_for_tier
active_tiers = _REGISTRY.active_tiers
register_builder = _REGISTRY.register_builder
unregister_builder = _REGISTRY.unregister_builder
get_builder = _REGISTRY.get_builder
has_builder = _REGISTRY.has_builder
active_builders = _REGISTRY.active_builders
builder_ids = _REGISTRY.builder_ids
evaluate_rule = _REGISTRY.evaluate_rule
eval_rule_live = _REGISTRY.eval_rule_live
collect_tier_candidates = _REGISTRY.collect_tier_candidates
collect_decision = _REGISTRY.collect_decision
build_decision = _REGISTRY.build_decision
active_owners = _REGISTRY.active_owners
is_owner_active = _REGISTRY.is_owner_active
on_rebuild = _REGISTRY.on_rebuild
rebuild_decisions = _REGISTRY.rebuild

__all__ = (
    "CandidateEvaluator",
    "CandidateRuleEntry",
    "DecisionBuilder",
    "DecisionBuilderEntry",
    "DecisionId",
    "DecisionPlan",
    "NpcDecisionRegistry",
    "active_builders",
    "active_owners",
    "active_rules",
    "active_tiers",
    "build_decision",
    "builder_ids",
    "collect_decision",
    "collect_tier_candidates",
    "eval_rule_live",
    "evaluate_rule",
    "get_builder",
    "get_rule",
    "has_builder",
    "has_rule",
    "is_owner_active",
    "on_rebuild",
    "rebuild_decisions",
    "register_builder",
    "register_rule",
    "rule_ids",
    "rules_for_tier",
    "unregister_builder",
    "unregister_rule",
)
