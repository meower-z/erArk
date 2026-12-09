"""
行动状态变动核心值类型与纯 Python 回退实现
========================================
定义不可变值类型 DeltaScope、DeltaPair、ActionDeltaWindow 与 EMPTY_WINDOW，
并提供与 Rust crate 语义严格一致的纯 Python 键校验、差量合并、编码解码与元数据回退。
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Any, cast

from Script.Kernel import core, state as kernel_state

PLUGIN_ID = "action_state_deltas"
""" 行动状态变动插件逻辑标识 """
WINDOW_KEY = "action_state_deltas.window"
""" 全局持久化数据中保存当前行动变动窗口的键名 """
RESERVED_PREFIX = "action_state_deltas."
""" 插件自排斥保留键前缀，禁止登记入白名单 """
GLOBAL_TARGET = "global"
""" 全局属性变动在摘要载荷中使用的主体标识 """
FALLBACK_CLEANUP_PRIORITY = 100
""" 未加载 event_priority_tier_registry 时清理事件的默认优先级 """
FIELD_CHARS = "chars"
""" 变动窗口中角色变动分桶的字段名 """
FIELD_GLOBALS = "globals"
""" 变动窗口中全局变动分桶的字段名 """

type OptMap = Mapping[str, core.JSON] | None
type CharEntry = tuple[str, OptMap, OptMap]
type CharBatch = tuple[str, list[CharEntry]]

_EMPTY_PAIRS: Mapping[str, DeltaPair] = MappingProxyType({})
_WINDOW_FIELDS = frozenset((FIELD_CHARS, FIELD_GLOBALS))


def validate_key_py(key: str) -> str:
    """纯 Python 校验白名单属性键，拒绝空白与 action_state_deltas.* 自排斥保留键。"""
    if not key.strip():
        raise ValueError(
            "invalid attribute key: attribute key must not be empty or whitespace-only"
        )
    if key == WINDOW_KEY or key.startswith(RESERVED_PREFIX):
        raise ValueError(
            f"self-exclusion violation: key {key!r} is reserved under {RESERVED_PREFIX!r}"
        )
    return key


def strict_same_value(a: core.JSON, b: core.JSON) -> bool:
    """按严格类型语义比较两份状态值：NaN 自反相等，映射与元组递归比对，不混淆 1 与 True。"""
    if a is b or kernel_state.same_map(a, b):
        return True
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if len(a) != len(b):
            return False
        return all(k in b and strict_same_value(v, b[k]) for k, v in a.items())
    ta, tb = type(a), type(b)
    if ta is not tb:
        return False
    if ta is float:
        fa, fb = cast(float, a), cast(float, b)
        return (math.isnan(fa) and math.isnan(fb)) or fa == fb
    if ta is tuple:
        sa = cast(tuple[core.JSON, ...], a)
        sb = cast(tuple[core.JSON, ...], b)
        return len(sa) == len(sb) and all(
            strict_same_value(x, y) for x, y in zip(sa, sb, strict=True)
        )
    return a == b


def _to_finite_float(val: int | float | Fraction) -> float | None:
    try:
        num = float(val)
    except OverflowError:
        return None
    return num if math.isfinite(num) else None


def numeric_delta_py(
    before: core.JSON, after: core.JSON
) -> int | float | Fraction | None:
    """纯 Python 计算前后数值差量，排除布尔与非有限浮点，不支持时返回 None。"""
    bt, at = type(before), type(after)
    if bt is int and at is int:
        return cast(int, after) - cast(int, before)
    if bt in (int, Fraction) and at in (int, Fraction):
        return cast(int | Fraction, after) - cast(int | Fraction, before)
    if bt in (int, float, Fraction) and at in (int, float, Fraction):
        bf = _to_finite_float(cast(int | float | Fraction, before))
        af = _to_finite_float(cast(int | float | Fraction, after))
        if bf is None or af is None:
            return None
        diff = af - bf
        return diff if math.isfinite(diff) else None
    return None


class DeltaScope(StrEnum):
    """白名单属性所属状态作用域：角色数据或全局数据。"""

    CHARACTER = "character"
    GLOBAL = "global"


@dataclass(frozen=True, slots=True)
class DeltaPair:
    """单条属性变动前后值的不可变无损记录对。"""

    before: core.JSON
    after: core.JSON

    @property
    def numeric_delta(self) -> int | float | Fraction | None:
        """返回数值差量 after - before，非数值或非有限浮点时返回 None。"""
        return numeric_delta_py(self.before, self.after)


@dataclass(frozen=True, slots=True)
class ActionDeltaWindow:
    """不可变行动状态变动窗口，按角色分桶与全局分桶保存全部净变动对。"""

    chars: Mapping[str, Mapping[str, DeltaPair]]
    globals: Mapping[str, DeltaPair]

    def __post_init__(self) -> None:
        """将角色分桶与全局分桶归一化为按字典序冻结的只读映射视图。"""
        if type(self.chars) is not MappingProxyType or any(
            type(bucket) is not MappingProxyType
            for bucket in self.chars.values()
        ):
            frozen_chars = MappingProxyType(
                {
                    who: (
                        bucket
                        if type(bucket) is MappingProxyType
                        else MappingProxyType(
                            {k: bucket[k] for k in sorted(bucket)}
                        )
                    )
                    for who, bucket in sorted(self.chars.items())
                    if bucket
                }
            )
            object.__setattr__(self, "chars", frozen_chars)
        if type(self.globals) is not MappingProxyType:
            frozen_globals = MappingProxyType(
                {k: self.globals[k] for k in sorted(self.globals)}
            )
            object.__setattr__(self, "globals", frozen_globals)

    @property
    def is_empty(self) -> bool:
        """返回窗口内是否不存在任何角色或全局属性变动。"""
        return not self.chars and not self.globals

    def affected_characters(self) -> tuple[str, ...]:
        """返回本次窗口内产生净变动的角色键升序元组。"""
        return tuple(sorted(self.chars))

    def char_delta(self, who: str, key: str) -> DeltaPair | None:
        """查询指定角色某白名单属性的净变动对，无变动时返回 None。"""
        bucket = self.chars.get(who)
        return None if bucket is None else bucket.get(key)

    def char_deltas(self, who: str) -> Mapping[str, DeltaPair]:
        """查询指定角色的只读属性变动映射，无变动时返回空只读映射。"""
        return self.chars.get(who, _EMPTY_PAIRS)

    def global_delta(self, key: str) -> DeltaPair | None:
        """查询指定全局白名单属性的净变动对，无变动时返回 None。"""
        return self.globals.get(key)

    def filter_targets(
        self,
        visible_chars: Collection[str],
        *,
        include_globals: bool = True,
    ) -> ActionDeltaWindow:
        """按可见角色集合与全局开关裁剪窗口，过滤为空时返回 EMPTY_WINDOW。"""
        visible_set = (
            visible_chars
            if isinstance(visible_chars, (set, frozenset))
            else frozenset(visible_chars)
        )
        kept_chars = (
            {
                who: attrs
                for who, attrs in self.chars.items()
                if who in visible_set
            }
            if visible_set
            else {}
        )
        kept_globals = self.globals if include_globals else _EMPTY_PAIRS
        if not kept_chars and not kept_globals:
            return EMPTY_WINDOW
        return ActionDeltaWindow(MappingProxyType(kept_chars), kept_globals)


EMPTY_WINDOW = ActionDeltaWindow(MappingProxyType({}), MappingProxyType({}))
""" 全局共享空行动变动窗口单例 """


def _decode_pair(raw: object) -> DeltaPair:
    if not isinstance(raw, tuple) or len(raw) != 2:
        raise ValueError("delta pair must be a 2-element tuple")
    if strict_same_value(raw[0], raw[1]):
        raise ValueError("delta pair must satisfy before != after")
    return DeltaPair(raw[0], raw[1])


def decode_window(raw: core.JSON) -> ActionDeltaWindow:
    """将持久化原始窗口映射严格解析为 ActionDeltaWindow，None 返回空窗口，结构非法抛 ValueError。"""
    if raw is None:
        return EMPTY_WINDOW
    if not isinstance(raw, Mapping):
        raise ValueError("stored window must be a mapping or None")
    for k in raw:
        if k not in _WINDOW_FIELDS:
            raise ValueError(f"unexpected window field {k!r}")
    chars_raw = raw.get(FIELD_CHARS)
    globals_raw = raw.get(FIELD_GLOBALS)
    if not isinstance(chars_raw, Mapping):
        raise ValueError('window requires mapping field "chars"')
    if not isinstance(globals_raw, Mapping):
        raise ValueError('window requires mapping field "globals"')
    chars: dict[str, Mapping[str, DeltaPair]] = {}
    for who, bucket in sorted(chars_raw.items()):
        if not isinstance(who, str):
            raise ValueError(f"character key must be str, got {who!r}")
        if not isinstance(bucket, Mapping) or not bucket:
            raise ValueError(f"chars[{who!r}] must be a non-empty mapping")
        decoded_attrs: dict[str, DeltaPair] = {}
        for attr, pair_val in sorted(bucket.items()):
            if not isinstance(attr, str):
                raise ValueError(f"attribute key must be str, got {attr!r}")
            fixed_attr = validate_key_py(
                attr if type(attr) is str else str.__str__(attr)
            )
            decoded_attrs[fixed_attr] = _decode_pair(pair_val)
        chars[who] = MappingProxyType(decoded_attrs)
    globals_map: dict[str, DeltaPair] = {}
    for attr, pair_val in sorted(globals_raw.items()):
        if not isinstance(attr, str):
            raise ValueError(f"attribute key must be str, got {attr!r}")
        fixed_attr = validate_key_py(
            attr if type(attr) is str else str.__str__(attr)
        )
        globals_map[fixed_attr] = _decode_pair(pair_val)
    if not chars and not globals_map:
        return EMPTY_WINDOW
    return ActionDeltaWindow(
        MappingProxyType(chars), MappingProxyType(globals_map)
    )


def encode_window_py(
    chars: Mapping[str, Mapping[str, DeltaPair]],
    globals_map: Mapping[str, DeltaPair],
) -> core.JSON:
    """将角色与全局变动映射编码为冻结持久化窗口映射，全部为空时返回 None。"""
    encoded_chars = {
        who: {k: (pair.before, pair.after) for k, pair in attrs.items()}
        for who, attrs in chars.items()
        if attrs
    }
    encoded_globals = {
        k: (pair.before, pair.after) for k, pair in globals_map.items()
    }
    if not encoded_chars and not encoded_globals:
        return None
    return core.frozen_data(
        {FIELD_CHARS: encoded_chars, FIELD_GLOBALS: encoded_globals}
    )


def merge_incoming_py(
    existing_raw: core.JSON,
    incoming_chars: dict[str, dict[str, DeltaPair]],
    incoming_globals: dict[str, DeltaPair],
) -> tuple[bool, core.JSON]:
    """纯 Python 合并增量变动到现有窗口，保留最早 before 并剔除抵消项与空分桶。"""
    if not incoming_chars and not incoming_globals:
        return False, None
    base = decode_window(existing_raw)
    chars: dict[str, dict[str, DeltaPair]] = {
        who: dict(attrs) for who, attrs in base.chars.items()
    }
    globals_map: dict[str, DeltaPair] = dict(base.globals)
    for who, attrs in incoming_chars.items():
        bucket = chars.get(who)
        for attr, pair in attrs.items():
            if bucket is not None and attr in bucket:
                if strict_same_value(bucket[attr].before, pair.after):
                    del bucket[attr]
                else:
                    bucket[attr] = DeltaPair(bucket[attr].before, pair.after)
            else:
                if bucket is None:
                    bucket = {}
                    chars[who] = bucket
                bucket[attr] = pair
        if bucket is not None and not bucket:
            del chars[who]
    for attr, pair in incoming_globals.items():
        if attr in globals_map:
            if strict_same_value(globals_map[attr].before, pair.after):
                del globals_map[attr]
            else:
                globals_map[attr] = DeltaPair(
                    globals_map[attr].before, pair.after
                )
        else:
            globals_map[attr] = pair
    return True, encode_window_py(chars, globals_map)


def fallback_plugin_info() -> dict[str, Any]:
    """返回与 Rust action_state_deltas_plugin_info 结构完全一致的纯 Python 元数据字典。"""
    return {
        "name": PLUGIN_ID,
        "window_key": WINDOW_KEY,
        "reserved_prefix": RESERVED_PREFIX,
        "fallback_cleanup_priority": FALLBACK_CLEANUP_PRIORITY,
        "schemas": [
            {
                "name": WINDOW_KEY,
                "scope": "global",
                "has_rule": True,
                "default": None,
            }
        ],
        "hooks": [
            {
                "kind": "state_rule",
                "target": WINDOW_KEY,
                "priority": 0,
                "callback_kind": "rust_native",
                "callback": "action_state_deltas::apply_window_rule",
            },
            {
                "kind": "index_maintainer",
                "target": WINDOW_KEY,
                "priority": 0,
                "callback_kind": "rust_native",
                "callback": "action_state_deltas::on_commit_window",
            },
            {
                "kind": "kernel_event",
                "target": "action_state_deltas.SummaryCleanup",
                "priority": FALLBACK_CLEANUP_PRIORITY,
                "callback_kind": "rust_native",
                "callback": "action_state_deltas::on_cleanup_window",
            },
        ],
    }
