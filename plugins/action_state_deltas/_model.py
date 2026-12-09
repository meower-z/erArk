"""
行动状态变动双后端桥接模型与差量运算
====================================
封装原生 _erark_rust 热路径探测与纯 Python 回退分派，提供白名单规格 AttributeSpec、
键合法性校验、数值差量计算、CommitDelta 窗口合并、快照白名单对比、窗口过滤与清单元数据查询。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Any, cast

from Script.Kernel import core
from Script.Kernel.state import same_character, same_map
from Script.Kernel._native import load_native
from plugins.action_state_deltas._fallback import (
    EMPTY_WINDOW as EMPTY_WINDOW,
    FALLBACK_CLEANUP_PRIORITY as FALLBACK_CLEANUP_PRIORITY,
    FIELD_CHARS as FIELD_CHARS,
    FIELD_GLOBALS as FIELD_GLOBALS,
    GLOBAL_TARGET as GLOBAL_TARGET,
    PLUGIN_ID as PLUGIN_ID,
    RESERVED_PREFIX as RESERVED_PREFIX,
    WINDOW_KEY as WINDOW_KEY,
    ActionDeltaWindow as ActionDeltaWindow,
    CharBatch,
    CharEntry,
    DeltaPair as DeltaPair,
    DeltaScope as DeltaScope,
    decode_window as decode_window,
    encode_window_py,
    fallback_plugin_info,
    merge_incoming_py,
    numeric_delta_py,
    strict_same_value as strict_same_value,
    validate_key_py,
)

_NATIVE_EXPORTS = (
    "PersistentMap",
    "action_state_deltas_validate_key",
    "action_state_deltas_numeric_delta",
    "action_state_deltas_merge_commit_maps",
    "action_state_deltas_diff_maps",
    "action_state_deltas_filter_window",
    "action_state_deltas_plugin_info",
)

_rust = load_native()


def _active_rust() -> Any:
    """返回具备行动状态变动原生导出的 _erark_rust 模块，缺失或符号不全时返回 None。"""
    rust = _rust
    if rust is not None and all(hasattr(rust, n) for n in _NATIVE_EXPORTS):
        return rust
    return None


def validate_attribute_key(key: str) -> str:
    """校验白名单属性键，拒绝非字符串、空白键与 action_state_deltas.* 自排斥保留键。"""
    if not isinstance(key, str):
        raise TypeError(f"attribute key must be str, got {type(key).__name__}")
    text = key if type(key) is str else str.__str__(key)
    rust = _active_rust()
    if rust is not None:
        return cast(str, rust.action_state_deltas_validate_key(text))
    return validate_key_py(text)


def numeric_delta(
    before: core.JSON, after: core.JSON
) -> int | float | Fraction | None:
    """计算前后数值差量，严格排除布尔与非有限浮点，不支持时返回 None。"""
    rust = _active_rust()
    if rust is not None:
        return cast(
            int | float | Fraction | None,
            rust.action_state_deltas_numeric_delta(before, after),
        )
    return numeric_delta_py(before, after)


@dataclass(frozen=True, slots=True)
class AttributeSpec:
    """单条白名单属性登记规格，记录键名、作用域与可选展示标签和单位。"""

    key: str
    scope: DeltaScope = DeltaScope.CHARACTER
    label: str = ""
    unit: str = ""

    def __post_init__(self) -> None:
        """校验键名合法性、作用域枚举值及 label/unit 字符串类型。"""
        fixed_key = validate_attribute_key(self.key)
        if fixed_key is not self.key:
            object.__setattr__(self, "key", fixed_key)
        if type(self.scope) is not DeltaScope:
            if isinstance(self.scope, str):
                object.__setattr__(self, "scope", DeltaScope(self.scope))
            else:
                raise TypeError("scope must be a DeltaScope or str")
        if not isinstance(self.label, str):
            raise TypeError("label must be a str")
        if not isinstance(self.unit, str):
            raise TypeError("unit must be a str")


def _is_pm_or_none(rust: Any, val: object) -> bool:
    return val is None or isinstance(val, rust.PersistentMap)


def merge_commit_into_window(
    existing_raw: core.JSON,
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
    watched_char_keys: Collection[str],
    watched_global_keys: Collection[str],
) -> tuple[bool, core.JSON]:
    """仅遍历 CommitDelta 触达的白名单键计算差量并合并至窗口，无净变动返回 (False, None)。"""
    char_batches: list[CharBatch] = []
    if watched_char_keys and not same_map(before.characters, after.characters):
        roster = delta.roster_touched
        candidate_attrs = (
            watched_char_keys
            if roster
            else tuple(k for k in delta.char_keys if k in watched_char_keys)
        )
        for attr in candidate_attrs:
            touched = delta.char_keys.get(attr)
            if roster and touched:
                whos: Collection[str] = touched | roster
            elif roster:
                whos = roster
            elif touched:
                whos = touched
            else:
                continue
            entries: list[CharEntry] = []
            for who in whos:
                bc = before.characters.get(who)
                ac = after.characters.get(who)
                if same_character(bc, ac):
                    continue
                if (
                    bc is not None
                    and ac is not None
                    and same_map(bc.data, ac.data)
                ):
                    continue
                entries.append(
                    (
                        who,
                        None if bc is None else bc.data,
                        None if ac is None else ac.data,
                    )
                )
            if entries:
                char_batches.append((attr, entries))
    touched_globals = (
        [k for k in delta.global_keys if k in watched_global_keys]
        if watched_global_keys and not same_map(before.data, after.data)
        else []
    )
    if not char_batches and not touched_globals:
        return False, None
    rust = _active_rust()
    if (
        rust is not None
        and _is_pm_or_none(rust, existing_raw)
        and _is_pm_or_none(rust, before.data)
        and _is_pm_or_none(rust, after.data)
        and all(
            _is_pm_or_none(rust, bm) and _is_pm_or_none(rust, am)
            for _, entries in char_batches
            for _, bm, am in entries
        )
    ):
        changed, merged = rust.action_state_deltas_merge_commit_maps(
            existing_raw,
            char_batches,
            before.data if touched_globals else None,
            after.data if touched_globals else None,
            touched_globals,
        )
        return bool(changed), merged
    incoming_chars: dict[str, dict[str, DeltaPair]] = {}
    for attr, entries in char_batches:
        fixed_attr = validate_attribute_key(attr)
        for who, bm, am in entries:
            bv = None if bm is None else bm.get(fixed_attr)
            av = None if am is None else am.get(fixed_attr)
            if not strict_same_value(bv, av):
                incoming_chars.setdefault(who, {})[fixed_attr] = DeltaPair(
                    bv, av
                )
    incoming_globals: dict[str, DeltaPair] = {}
    for attr in touched_globals:
        fixed_attr = validate_attribute_key(attr)
        bv = before.data.get(fixed_attr)
        av = after.data.get(fixed_attr)
        if not strict_same_value(bv, av):
            incoming_globals[fixed_attr] = DeltaPair(bv, av)
    return merge_incoming_py(existing_raw, incoming_chars, incoming_globals)


def diff_commit_delta(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
    char_whitelist: Collection[str],
    global_whitelist: Collection[str],
) -> ActionDeltaWindow:
    """按 CommitDelta 触达键与白名单交集计算单次提交的净变动窗口。"""
    char_wl = frozenset(validate_attribute_key(k) for k in char_whitelist)
    global_wl = frozenset(validate_attribute_key(k) for k in global_whitelist)
    changed, raw = merge_commit_into_window(
        None, before, after, delta, char_wl, global_wl
    )
    return decode_window(raw) if changed else EMPTY_WINDOW


def diff_snapshots(
    before: core.GameState,
    after: core.GameState,
    char_whitelist: Collection[str],
    global_whitelist: Collection[str],
) -> ActionDeltaWindow:
    """基于结构共享指针短路对比前后快照的白名单净变动，供 preview 预演使用。"""
    char_wl = tuple(validate_attribute_key(k) for k in char_whitelist)
    global_wl = tuple(validate_attribute_key(k) for k in global_whitelist)
    if (not char_wl and not global_wl) or before is after:
        return EMPTY_WINDOW
    char_entries: list[CharEntry] = []
    if char_wl and not same_map(before.characters, after.characters):
        for who, ac in after.characters.items():
            bc = before.characters.get(who)
            if same_character(bc, ac) or (
                bc is not None and same_map(bc.data, ac.data)
            ):
                continue
            char_entries.append((who, None if bc is None else bc.data, ac.data))
        for who, bc in before.characters.items():
            if who not in after.characters:
                char_entries.append((who, bc.data, None))
    globals_changed = bool(global_wl) and not same_map(before.data, after.data)
    if not char_entries and not globals_changed:
        return EMPTY_WINDOW
    rust = _active_rust()
    if (
        rust is not None
        and (
            not globals_changed
            or (
                isinstance(before.data, rust.PersistentMap)
                and isinstance(after.data, rust.PersistentMap)
            )
        )
        and all(
            _is_pm_or_none(rust, bm) and _is_pm_or_none(rust, am)
            for _, bm, am in char_entries
        )
    ):
        raw = rust.action_state_deltas_diff_maps(
            char_entries,
            char_wl,
            before.data if globals_changed else None,
            after.data if globals_changed else None,
            global_wl if globals_changed else (),
        )
        return decode_window(raw)
    chars_out: dict[str, Mapping[str, DeltaPair]] = {}
    for who, bm, am in char_entries:
        bucket: dict[str, DeltaPair] = {}
        for attr in char_wl:
            bv = None if bm is None else bm.get(attr)
            av = None if am is None else am.get(attr)
            if not strict_same_value(bv, av):
                bucket[attr] = DeltaPair(bv, av)
        if bucket:
            chars_out[who] = MappingProxyType(bucket)
    globals_out: dict[str, DeltaPair] = {}
    if globals_changed:
        for attr in global_wl:
            bv = before.data.get(attr)
            av = after.data.get(attr)
            if not strict_same_value(bv, av):
                globals_out[attr] = DeltaPair(bv, av)
    if not chars_out and not globals_out:
        return EMPTY_WINDOW
    return ActionDeltaWindow(
        MappingProxyType(chars_out), MappingProxyType(globals_out)
    )


def filter_raw_window(
    raw: core.JSON,
    visible_chars: Collection[str],
    *,
    include_globals: bool = True,
) -> core.JSON:
    """按可见角色集合与全局开关过滤持久化原始窗口映射，过滤为空时返回 None。"""
    if raw is None:
        return None
    rust = _active_rust()
    if rust is not None and isinstance(raw, rust.PersistentMap):
        return rust.action_state_deltas_filter_window(
            raw, tuple(visible_chars), include_globals
        )
    filtered = decode_window(raw).filter_targets(
        visible_chars, include_globals=include_globals
    )
    return encode_window_py(filtered.chars, filtered.globals)


def plugin_info() -> dict[str, Any]:
    """返回 action_state_deltas 插件清单与常量元数据，未加载原生扩展时返回等价字典。"""
    rust = _active_rust()
    if rust is not None:
        return cast(dict[str, Any], rust.action_state_deltas_plugin_info())
    return fallback_plugin_info()
