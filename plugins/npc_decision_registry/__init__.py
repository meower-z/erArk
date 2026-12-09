"""
NPC 决策注册表门控插件（npc_decision_registry）
=============================================
纯 Python、无状态、感知插件加载顺序的 NPC 决策门控插件：
复用 condition_filter、expr 与 sampling 执行确定性加权行动选择，
并在载入期自动接入 action_picker 的 npc_choice 自由选择阶段。
"""

from __future__ import annotations

from Script.Kernel import core
from plugins import action_picker
from plugins.npc_decision_registry._expr import (
    SymbolResolver,
    derive_seed,
)
from plugins.npc_decision_registry._registry import (
    PLUGIN_ID,
    ActionBuilder,
    DecisionCandidate,
    DecisionExplanation,
    NpcDecisionRegistry,
    RngProvider,
    WeightFn,
    WeightSpec,
)
from plugins.sampling import SamplingRng

DEFAULT_REGISTRY: NpcDecisionRegistry = NpcDecisionRegistry()
""" 进程级默认 NPC 决策注册表实例，自动接入 action_picker 的 npc_choice 阶段。 """


@core.on_load
def _on_load() -> None:
    """插件载入时按当前活跃插件元组同步默认决策注册表的已编译索引。"""
    DEFAULT_REGISTRY.sync_loaded(core.loaded_plugins())


@core.on_unload
def _on_unload() -> None:
    """插件卸载时清空默认决策注册表的已编译活跃缓存。"""
    DEFAULT_REGISTRY.clear_compiled()


@action_picker.register_npc_choice
def _npc_choice_handler(game: core.GameState, who: str) -> core.Action | None:
    """作为 action_picker 的纯只读 npc_choice 处理器，以拷贝 rng 方式委托默认注册表选择行动。"""
    return DEFAULT_REGISTRY.explain_decision(
        game, who, plugins=core.loaded_plugins()
    ).action


def register_candidate(candidate: DecisionCandidate) -> DecisionCandidate:
    """向默认 NPC 决策注册表登记候选条目，缺省模块归属回退至本插件模块。"""
    return DEFAULT_REGISTRY.register_candidate(
        candidate, default_module=__name__
    )


def unregister_candidate(
    candidate_id: str, *, module: str | None = None
) -> bool:
    """从默认 NPC 决策注册表移除指定候选条目。"""
    return DEFAULT_REGISTRY.unregister_candidate(candidate_id, module=module)


def clear_candidates() -> None:
    """清空默认 NPC 决策注册表的全部已登记候选条目。"""
    DEFAULT_REGISTRY.clear_candidates()


def active_candidates(
    plugins: tuple[str, ...] | None = None,
) -> tuple[DecisionCandidate, ...]:
    """返回在当前已载入插件（或指定插件元组）下活跃的 NPC 决策候选元组。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.active_candidates(resolved)


def decide(
    game: core.GameState,
    who: str,
    *,
    rng: SamplingRng | None = None,
    plugins: tuple[str, ...] | None = None,
) -> core.Action | None:
    """使用默认注册表为指定 NPC 执行一次确定性加权行动决策。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.decide(game, who, rng=rng, plugins=resolved)


def explain_decision(
    game: core.GameState,
    who: str,
    *,
    rng: SamplingRng | None = None,
    plugins: tuple[str, ...] | None = None,
) -> DecisionExplanation:
    """只读执行默认注册表的完整过滤与权重解释流程，不推进外部 rng。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.explain_decision(
        game, who, rng=rng, plugins=resolved
    )


def set_rng_provider(provider: RngProvider | None) -> None:
    """配置或清除默认 NPC 决策注册表的确定性随机流提供器。"""
    DEFAULT_REGISTRY.set_rng_provider(provider)


def set_symbol_resolver(resolver: SymbolResolver | None) -> None:
    """配置或清除默认 NPC 决策注册表的只读符号解析器。"""
    DEFAULT_REGISTRY.set_symbol_resolver(resolver)


__all__ = (
    "PLUGIN_ID",
    "ActionBuilder",
    "WeightFn",
    "WeightSpec",
    "RngProvider",
    "SymbolResolver",
    "DecisionCandidate",
    "DecisionExplanation",
    "NpcDecisionRegistry",
    "DEFAULT_REGISTRY",
    "register_candidate",
    "unregister_candidate",
    "clear_candidates",
    "active_candidates",
    "decide",
    "explain_decision",
    "set_rng_provider",
    "set_symbol_resolver",
    "derive_seed",
)
