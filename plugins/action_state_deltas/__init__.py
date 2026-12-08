"""
行动状态变动外环基础设施插件
============================
通过白名单动态挂载 @core.on_commit 维护器，在不可变 GameState.data["action_state_deltas.window"]
中以马尔可夫方式累计单次行动及高优先级事件链产生的净状态变动，支持 preview 预演、
time_elapse 排斥、可见性短路以及在 summary_cleanup 优先级冲刷摘要并彻底清除窗口键。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from Script.Kernel import core
from Script.Kernel.read_track import has_rule_frames, record_write, unwrap_game
from Script.Kernel.state import map_delete
from plugins.action_state_deltas import _registry
from plugins.action_state_deltas._model import (
    EMPTY_WINDOW,
    FALLBACK_CLEANUP_PRIORITY,
    FIELD_CHARS,
    FIELD_GLOBALS,
    GLOBAL_TARGET,
    PLUGIN_ID,
    RESERVED_PREFIX,
    WINDOW_KEY,
    ActionDeltaWindow,
    AttributeSpec,
    DeltaPair,
    DeltaScope,
    decode_window,
    filter_raw_window,
    merge_commit_into_window,
    numeric_delta,
    plugin_info,
    validate_attribute_key,
)
from plugins.action_state_deltas._registry import (
    affected_characters,
    attribute_spec,
    char_delta,
    char_deltas,
    char_numeric_delta,
    clear_whitelist,
    coerce_spec_batch,
    current_window,
    diff_commit,
    diff_game_states,
    global_delta,
    global_numeric_delta,
    has_open_window,
    parse_scope,
    peek_action_deltas,
    registered_char_attributes,
    registered_global_attributes,
    set_summary_enabled,
    set_summary_stream,
    set_summary_title,
    set_visibility_predicate,
    unregister_attribute,
)
from plugins.action_state_deltas._summary import (
    build_summary_payload,
    emit_summary_payload,
    resolve_cleanup_priority,
)

CLEANUP_EVENT_NAME = "action_state_deltas.SummaryCleanup"
""" 行动事件链静默后负责冲刷摘要并清理变动窗口的内核事件名 """
SUMMARY_FLUSH_HOOK = "action_state_deltas.SummaryFlush"
""" 清理提交后通过 Notice 派发摘要冲刷的钩子点名 """
IS_VISIBLE_HOOK = "action_state_deltas.IsVisible"
""" 判定变动主体是否对当前观察者可见的导出钩子点名 """
CLEANUP_PRIORITY = resolve_cleanup_priority()
""" 变动窗口清理事件使用的静态内核整数优先级 """

_in_time_elapse: bool = False


def _clear_window_in_state(game: core.GameState) -> core.GameState:
    raw = unwrap_game(game)
    if WINDOW_KEY not in raw.data:
        return raw
    updated = replace(raw, data=map_delete(raw.data, WINDOW_KEY))
    if has_rule_frames():
        record_write(raw, updated, ("g", WINDOW_KEY))
    return updated


def _wire_commit_keys(
    new_char_keys: frozenset[str],
    new_global_keys: frozenset[str],
) -> None:
    if not new_char_keys and not new_global_keys:
        return

    def _maintain_window(
        before: core.GameState,
        after: core.GameState,
        delta: core.CommitDelta,
    ) -> core.GameState:
        """按本批白名单键的 CommitDelta 差量更新或清理行动变动窗口。"""
        if _in_time_elapse:
            return after
        active_chars = (
            new_char_keys & _registry._char_specs.keys()
            if new_char_keys
            else frozenset()
        )
        active_globals = (
            new_global_keys & _registry._global_specs.keys()
            if new_global_keys
            else frozenset()
        )
        if not active_chars and not active_globals:
            return after
        changed, new_window = merge_commit_into_window(
            after.data.get(WINDOW_KEY),
            before,
            after,
            delta,
            active_chars,
            active_globals,
        )
        if not changed:
            return after
        if new_window is None:
            return _clear_window_in_state(after)
        return core.with_value(after, None, WINDOW_KEY, new_window)

    _maintain_window.__module__ = __name__
    core.on_commit(char_keys=new_char_keys, global_keys=new_global_keys)(
        _maintain_window
    )
    _registry._wired_char_keys.update(new_char_keys)
    _registry._wired_global_keys.update(new_global_keys)


def register_attribute(
    key: str,
    *,
    scope: DeltaScope | str = DeltaScope.CHARACTER,
    label: str = "",
    unit: str = "",
) -> AttributeSpec:
    """登记单个角色或全局白名单属性，并为首次出现的键动态挂接提交期维护钩子。"""
    parsed = parse_scope(scope)
    spec = AttributeSpec(key=key, scope=parsed, label=label, unit=unit)
    if parsed is DeltaScope.CHARACTER:
        _registry._char_specs[spec.key] = spec
        if spec.key not in _registry._wired_char_keys:
            _wire_commit_keys(frozenset((spec.key,)), frozenset())
    else:
        _registry._global_specs[spec.key] = spec
        if spec.key not in _registry._wired_global_keys:
            _wire_commit_keys(frozenset(), frozenset((spec.key,)))
    return spec


def register_char_attribute(
    key: str, *, label: str = "", unit: str = ""
) -> AttributeSpec:
    """登记单个角色作用域白名单属性并返回规格对象。"""
    return register_attribute(
        key, scope=DeltaScope.CHARACTER, label=label, unit=unit
    )


def register_global_attribute(
    key: str, *, label: str = "", unit: str = ""
) -> AttributeSpec:
    """登记单个全局作用域白名单属性并返回规格对象。"""
    return register_attribute(
        key, scope=DeltaScope.GLOBAL, label=label, unit=unit
    )


def register_attributes(
    *,
    char_keys: Iterable[str | AttributeSpec] = (),
    global_keys: Iterable[str | AttributeSpec] = (),
) -> tuple[AttributeSpec, ...]:
    """批量登记多个角色与全局白名单属性，并以单次 on_commit 挂接所有新键。"""
    char_batch = coerce_spec_batch(char_keys, DeltaScope.CHARACTER)
    global_batch = coerce_spec_batch(global_keys, DeltaScope.GLOBAL)
    for spec in char_batch:
        _registry._char_specs[spec.key] = spec
    for spec in global_batch:
        _registry._global_specs[spec.key] = spec
    new_chars = frozenset(
        spec.key
        for spec in char_batch
        if spec.key not in _registry._wired_char_keys
    )
    new_globals = frozenset(
        spec.key
        for spec in global_batch
        if spec.key not in _registry._wired_global_keys
    )
    _wire_commit_keys(new_chars, new_globals)
    return (*char_batch, *global_batch)


@core.export(IS_VISIBLE_HOOK)
def is_visible(state: core.GameState, target: str | None) -> bool:
    """判定变动主体对观察者是否可见，支持外部 input_hook 拦截或谓词配置。"""
    pred = _registry._visibility_predicate
    return pred(state, target) if pred is not None else True


@core.output_hook(core.time_elapse)
def mark_time_elapse_output(
    result: tuple[int, core.Effects],
) -> tuple[int, core.Effects]:
    """标记时间流逝效果即将提交，使按分钟自然演化不打开行动变动窗口。"""
    global _in_time_elapse
    _in_time_elapse = True
    return result


@core.output_hook(core.apply_effects)
def clear_time_elapse_after_apply(result: bool) -> bool:
    """效果提交结束后复位时间流逝排斥标记。"""
    global _in_time_elapse
    _in_time_elapse = False
    return result


@core.input_hook(core.step_failed)
def clear_time_elapse_on_failure() -> tuple[()]:
    """单步异常回滚时复位时间流逝排斥标记。"""
    global _in_time_elapse
    _in_time_elapse = False
    return ()


@core.output_hook(core.reset)
def clear_time_elapse_on_reset(game: core.GameState) -> core.GameState:
    """状态换入时复位时间流逝排斥标记并原样返回状态。"""
    global _in_time_elapse
    _in_time_elapse = False
    return game


@core.on_unload
def clear_runtime_on_unload() -> None:
    """插件卸载时复位时间流逝排斥标记。"""
    global _in_time_elapse
    _in_time_elapse = False


@core.rule(WINDOW_KEY)
def apply_window_change(
    game: core.GameState, change: core.Change
) -> core.GameState:
    """作为 action_state_deltas.window 所有者规则，仅接受全局 clear 操作删除窗口键。"""
    if change.who is not None:
        raise ValueError("action_state_deltas.window is a global-only key")
    if change.op != "clear":
        raise ValueError(f"unsupported action_state_deltas op {change.op!r}")
    return _clear_window_in_state(game)


@core.hook_only(SUMMARY_FLUSH_HOOK)
def on_summary_flush(window_raw: core.JSON) -> None:
    """将过滤后的变动窗口转换为叙事流摘要载荷并发送。"""
    window = decode_window(window_raw)
    payload = build_summary_payload(
        window,
        char_specs=_registry._char_specs,
        global_specs=_registry._global_specs,
        title=_registry._summary_title,
    )
    emit_summary_payload(payload, stream=_registry._summary_stream)


def _cleanup_trigger(game: core.GameState) -> core.JSON:
    raw = game.data.get(WINDOW_KEY)
    return raw if isinstance(raw, Mapping) and raw else None


@core.event(
    CLEANUP_EVENT_NAME,
    _cleanup_trigger,
    scope="global",
    priority=CLEANUP_PRIORITY,
)
def summary_cleanup_event(window_raw: core.JSON) -> core.Effects:
    """在事件链静默后按可见性短路过滤窗口，产出清理键与可选摘要冲刷通知。"""
    clear_effect = core.Change(None, WINDOW_KEY, "clear", None)
    if not _registry._summary_enabled or not isinstance(window_raw, Mapping):
        return (clear_effect,)
    state = core.state()
    chars_raw = window_raw.get(FIELD_CHARS)
    globals_raw = window_raw.get(FIELD_GLOBALS)
    visible_chars = [
        who
        for who in (chars_raw if isinstance(chars_raw, Mapping) else ())
        if isinstance(who, str) and is_visible(state, who)
    ]
    include_globals = bool(
        isinstance(globals_raw, Mapping)
        and globals_raw
        and is_visible(state, None)
    )
    if not visible_chars and not include_globals:
        return (clear_effect,)
    filtered = filter_raw_window(
        window_raw, visible_chars, include_globals=include_globals
    )
    if filtered is None:
        return (clear_effect,)
    return (clear_effect, core.Notice(on_summary_flush, (filtered,)))


__all__ = [
    "ActionDeltaWindow",
    "AttributeSpec",
    "CLEANUP_EVENT_NAME",
    "CLEANUP_PRIORITY",
    "DeltaPair",
    "DeltaScope",
    "EMPTY_WINDOW",
    "FALLBACK_CLEANUP_PRIORITY",
    "GLOBAL_TARGET",
    "IS_VISIBLE_HOOK",
    "PLUGIN_ID",
    "RESERVED_PREFIX",
    "SUMMARY_FLUSH_HOOK",
    "WINDOW_KEY",
    "affected_characters",
    "apply_window_change",
    "attribute_spec",
    "build_summary_payload",
    "char_delta",
    "char_deltas",
    "char_numeric_delta",
    "clear_runtime_on_unload",
    "clear_time_elapse_after_apply",
    "clear_time_elapse_on_failure",
    "clear_time_elapse_on_reset",
    "clear_whitelist",
    "current_window",
    "diff_commit",
    "diff_game_states",
    "emit_summary_payload",
    "global_delta",
    "global_numeric_delta",
    "has_open_window",
    "is_visible",
    "mark_time_elapse_output",
    "numeric_delta",
    "on_summary_flush",
    "peek_action_deltas",
    "plugin_info",
    "register_attribute",
    "register_attributes",
    "register_char_attribute",
    "register_global_attribute",
    "registered_char_attributes",
    "registered_global_attributes",
    "resolve_cleanup_priority",
    "set_summary_enabled",
    "set_summary_stream",
    "set_summary_title",
    "set_visibility_predicate",
    "summary_cleanup_event",
    "unregister_attribute",
    "validate_attribute_key",
]
