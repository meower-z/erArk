"""
行动选择器门控插件（action_picker）
==================================
纯 Python、零插件依赖，以单一所有者身份封口内核 kernel.PickNextAction 钩子点：
载入本插件时，任何其他已载入模块直接挂接 core.pick_next_action 的原始钩子均在载入期
或运行期抛出 core.HookSealed；未载入本插件时不激活封口，保持与既有测试完全隔离。
"""

from __future__ import annotations

from Script.Kernel import core
from plugins.action_picker._picker import (
    DECISION_STAGES,
    FALLBACK,
    FORCED_TAKEOVER,
    NPC_CHOICE,
    ON_PICKED,
    ONGOING_CONTINUATION,
    PARTNER_HOLD,
    PLAYER_CHOICE,
    PLUGIN_ID,
    ActionPicker,
    PickDecision,
    PickHandler,
    PickObserver,
    PickOutcomeStage,
    PickStage,
    ProtagonistPredicate,
)

DEFAULT_PICKER: ActionPicker = ActionPicker()
""" 进程级默认行动选择器实例，由本模块封口并挂载至 core.pick_next_action。 """

core.seal(core.pick_next_action, __name__)


@core.on_load
def _on_load() -> None:
    DEFAULT_PICKER.sync_loaded(core.loaded_plugins())


@core.on_unload
def _on_unload() -> None:
    DEFAULT_PICKER.clear_compiled()


@core.input_hook(core.pick_next_action)
def _gatekeeper_pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
    game = core.state()
    plugins = core.loaded_plugins()
    picked = DEFAULT_PICKER.pick_stage(game, who, plugins)
    if picked is None:
        return (who,)
    action, stage = picked
    DEFAULT_PICKER.notify_observers(game, who, action, stage, plugins)
    return core.Intercept(action)


@core.output_hook(core.pick_next_action)
def _gatekeeper_fallback_observer(action: core.Action) -> core.Action:
    DEFAULT_PICKER.notify_observers(
        core.state(), action.who, action, FALLBACK, core.loaded_plugins()
    )
    return action


def register_forced(fn: PickHandler) -> PickHandler:
    """在 forced_takeover（强制接管）阶段登记处理器，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register(FORCED_TAKEOVER, fn)


def register_partner_hold(fn: PickHandler) -> PickHandler:
    """在 partner_hold（双人锁定维持）阶段登记处理器，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register(PARTNER_HOLD, fn)


def register_continuation(fn: PickHandler) -> PickHandler:
    """在 ongoing_continuation（多步行动续行）阶段登记处理器，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register(ONGOING_CONTINUATION, fn)


def register_player_choice(fn: PickHandler) -> PickHandler:
    """在 player_choice（主角自由选择）阶段登记处理器，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register(PLAYER_CHOICE, fn)


def register_npc_choice(fn: PickHandler) -> PickHandler:
    """在 npc_choice（NPC 自由选择）阶段登记处理器，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register(NPC_CHOICE, fn)


def register_observer(fn: PickObserver) -> PickObserver:
    """登记 on_picked 选定后只读观察者，支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register_observer(fn)


def register_protagonist_check(
    fn: ProtagonistPredicate,
) -> ProtagonistPredicate:
    """登记主角判定谓词（按模块载入逆序与同模块后登记优先），支持装饰器与直接调用。"""
    return DEFAULT_PICKER.register_protagonist_check(fn)


def set_protagonist_predicate(
    fn: ProtagonistPredicate,
) -> ProtagonistPredicate:
    """为 fn.__module__ 设置唯一主角判定谓词（替换同模块旧谓词），支持装饰器与直接调用。"""
    return DEFAULT_PICKER.set_protagonist_predicate(fn)


def is_protagonist(game: core.GameState, who: str) -> bool:
    """使用当前已载入插件的活跃主角谓词判断 who 是否为主角，默认返回 False。"""
    return DEFAULT_PICKER.is_protagonist(game, who, core.loaded_plugins())


def explain_pick(game: core.GameState, who: str) -> PickDecision:
    """纯只读执行一次完整决策流水线并返回 PickDecision，不触发观察者。"""
    return DEFAULT_PICKER.explain_pick(game, who, core.loaded_plugins())


def preview_pick(game: core.GameState, who: str) -> core.Action:
    """纯只读预览将为 who 选出的行动，不触发观察者。"""
    return DEFAULT_PICKER.preview_pick(game, who, core.loaded_plugins())


def active_handlers(stage: PickStage) -> tuple[PickHandler, ...]:
    """返回指定决策阶段当前活跃的处理器元组（按执行顺序）。"""
    return DEFAULT_PICKER.active_handlers(stage, core.loaded_plugins())


def active_observers() -> tuple[PickObserver, ...]:
    """返回当前活跃的 on_picked 观察者元组（按执行顺序）。"""
    return DEFAULT_PICKER.active_observers(core.loaded_plugins())


__all__ = (
    "PLUGIN_ID",
    "FORCED_TAKEOVER",
    "PARTNER_HOLD",
    "ONGOING_CONTINUATION",
    "PLAYER_CHOICE",
    "NPC_CHOICE",
    "FALLBACK",
    "ON_PICKED",
    "DECISION_STAGES",
    "PickStage",
    "PickOutcomeStage",
    "PickHandler",
    "PickObserver",
    "ProtagonistPredicate",
    "PickDecision",
    "ActionPicker",
    "DEFAULT_PICKER",
    "register_forced",
    "register_partner_hold",
    "register_continuation",
    "register_player_choice",
    "register_npc_choice",
    "register_observer",
    "register_protagonist_check",
    "set_protagonist_predicate",
    "is_protagonist",
    "explain_pick",
    "preview_pick",
    "active_handlers",
    "active_observers",
)
