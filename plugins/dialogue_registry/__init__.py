"""
对话注册表门控插件（dialogue_registry）
=====================================
纯 Python 多标签加权对话门控插件：
强制在任何条件过滤、表达式求值、多标签饱和度与随机采样前先执行 O(1) 同房可见性短路，
安全渲染占位符并向 narrative_stream_protocol 输出 StoryPayload，并在重置或卸载时清理暂态饱和度。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from Script.Kernel import core
from plugins import narrative_stream_protocol as nsp
from plugins.dialogue_registry._expr import (
    SymbolResolver,
    derive_seed,
    render_template,
)
from plugins.dialogue_registry._registry import (
    PLUGIN_ID,
    DialogueEntry,
    DialogueExplanation,
    DialogueRegistry,
    DialogueSelection,
    RngProvider,
    SaturationPolicy,
    TextBuilder,
    WeightFn,
    WeightSpec,
)
from plugins.sampling import SamplingRng

DEFAULT_REGISTRY: DialogueRegistry = DialogueRegistry()
""" 进程级默认多标签对话注册表实例。 """


@core.on_load
def _on_load() -> None:
    """插件载入时按当前活跃插件元组同步默认对话注册表的已编译筛选索引。"""
    DEFAULT_REGISTRY.sync_loaded(core.loaded_plugins())


@core.on_unload
def _on_unload() -> None:
    """插件卸载时清空已编译缓存并重置全部暂态饱和度历史与冷却计数。"""
    DEFAULT_REGISTRY.clear_compiled()
    DEFAULT_REGISTRY.reset_saturation()


@core.output_hook(core.reset)
def _reset_saturation_on_reset(game: core.GameState) -> core.GameState:
    """换入或重置 GameState 时清空默认对话注册表的暂态饱和度历史、冷却与发射步数。"""
    DEFAULT_REGISTRY.reset_saturation()
    return game


def register_entry(entry: DialogueEntry) -> DialogueEntry:
    """向默认对话注册表登记条目，缺省模块归属回退至本插件模块。"""
    return DEFAULT_REGISTRY.register_entry(entry, default_module=__name__)


def unregister_entry(entry_id: str, *, module: str | None = None) -> bool:
    """从默认对话注册表移除指定对话条目。"""
    return DEFAULT_REGISTRY.unregister_entry(entry_id, module=module)


def clear_entries() -> None:
    """清空默认对话注册表的全部已登记对话条目。"""
    DEFAULT_REGISTRY.clear_entries()


def active_entries(
    trigger: str | None = None,
    *,
    plugins: tuple[str, ...] | None = None,
) -> tuple[DialogueEntry, ...]:
    """返回在当前已载入插件（或指定插件元组）下活跃的对话条目元组。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.active_entries(trigger, plugins=resolved)


def select_dialogue(
    game: core.GameState,
    who: str,
    trigger: str,
    *,
    context: Mapping[str, Any] | None = None,
    rng: SamplingRng | None = None,
    ignore_visibility: bool = False,
    plugins: tuple[str, ...] | None = None,
) -> DialogueSelection | None:
    """使用默认对话注册表按可见性短路、条件、多标签饱和度与权重选出一条对话。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.select_dialogue(
        game,
        who,
        trigger,
        context=context,
        rng=rng,
        ignore_visibility=ignore_visibility,
        plugins=resolved,
    )


def emit_dialogue(
    game: core.GameState,
    who: str,
    trigger: str,
    *,
    context: Mapping[str, Any] | None = None,
    rng: SamplingRng | None = None,
    ignore_visibility: bool = False,
    plugins: tuple[str, ...] | None = None,
) -> DialogueSelection:
    """使用默认对话注册表选出对话并向叙事流发出 StoryPayload（不可见时 O(1) 短路）。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.emit_dialogue(
        game,
        who,
        trigger,
        context=context,
        rng=rng,
        ignore_visibility=ignore_visibility,
        plugins=resolved,
    )


def explain_dialogue(
    game: core.GameState,
    who: str,
    trigger: str,
    *,
    context: Mapping[str, Any] | None = None,
    rng: SamplingRng | None = None,
    ignore_visibility: bool = False,
    plugins: tuple[str, ...] | None = None,
) -> DialogueExplanation:
    """纯只读诊断默认对话注册表的过滤、饱和度衰减与权重采样结果。"""
    resolved = core.loaded_plugins() if plugins is None else plugins
    return DEFAULT_REGISTRY.explain_dialogue(
        game,
        who,
        trigger,
        context=context,
        rng=rng,
        ignore_visibility=ignore_visibility,
        plugins=resolved,
    )


def set_saturation_policy(policy: SaturationPolicy) -> None:
    """更新默认对话注册表的多标签饱和度反重复策略。"""
    DEFAULT_REGISTRY.set_saturation_policy(policy)


def reset_saturation() -> None:
    """重置默认对话注册表的暂态饱和度历史与冷却计数。"""
    DEFAULT_REGISTRY.reset_saturation()


def set_stream(stream: nsp.NarrativeStream | None) -> None:
    """设置或清除默认对话注册表的目标叙事流实例。"""
    DEFAULT_REGISTRY.set_stream(stream)


def set_rng_provider(provider: RngProvider | None) -> None:
    """设置或清除默认对话注册表的确定性随机流提供器。"""
    DEFAULT_REGISTRY.set_rng_provider(provider)


def set_symbol_resolver(resolver: SymbolResolver | None) -> None:
    """设置或清除默认对话注册表的只读符号解析器。"""
    DEFAULT_REGISTRY.set_symbol_resolver(resolver)


__all__ = (
    "PLUGIN_ID",
    "TextBuilder",
    "WeightFn",
    "WeightSpec",
    "RngProvider",
    "SymbolResolver",
    "DialogueEntry",
    "SaturationPolicy",
    "DialogueSelection",
    "DialogueExplanation",
    "DialogueRegistry",
    "DEFAULT_REGISTRY",
    "register_entry",
    "unregister_entry",
    "clear_entries",
    "active_entries",
    "select_dialogue",
    "emit_dialogue",
    "explain_dialogue",
    "set_saturation_policy",
    "reset_saturation",
    "set_stream",
    "set_rng_provider",
    "set_symbol_resolver",
    "derive_seed",
    "render_template",
)
