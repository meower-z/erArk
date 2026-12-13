# -*- coding: UTF-8 -*-
"""
每步轨迹预言机的规范化摘要与逐路径状态差分
==========================================
提供语义 GameState 的严格类型区分 Merkle SHA-256 摘要（不含派生 index，支持不可变
持久化映射结构共享缓存）、全局 RNG 状态摘要、StepRecord / TraceMismatch 数据模型与
逐路径状态差分（diff_states）。
"""

from __future__ import annotations

import hashlib
import math
import random
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from Script.Kernel import core


class _MissingSentinel:
    """状态差分中表示某侧缺少该键或角色的哨兵类型"""

    __slots__ = ()

    def __repr__(self) -> str:
        """返回可读的缺失标记"""
        return "<MISSING>"


MISSING = _MissingSentinel()
""" 状态差分时表示某侧缺失条目的哨兵值 """


@dataclass(frozen=True, slots=True)
class StepRecord:
    """单次 core.step() 提交后的规范化轨迹记录"""

    step: int
    clock: int
    sub: int
    cause: str
    state_digest: str
    rng_digest: str
    notices: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的紧凑字典"""
        data: dict[str, Any] = {
            "step": self.step,
            "clock": self.clock,
            "sub": self.sub,
            "cause": self.cause,
            "state_digest": self.state_digest,
            "rng_digest": self.rng_digest,
        }
        if self.notices:
            data["notices"] = list(self.notices)
        return data

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> StepRecord:
        """从反序列化字典构造 StepRecord"""
        return cls(
            step=int(raw["step"]),
            clock=int(raw["clock"]),
            sub=int(raw["sub"]),
            cause=str(raw["cause"]),
            state_digest=str(raw["state_digest"]),
            rng_digest=str(raw["rng_digest"]),
            notices=tuple(str(item) for item in raw.get("notices", ())),
        )


@dataclass(frozen=True, slots=True)
class TraceMismatch:
    """两条轨迹对比时定位到的首个分歧点"""

    step: int
    clock: int | None
    cause: str
    fields: tuple[str, ...]
    expected: StepRecord | None
    actual: StepRecord | None
    detail: str


class DigestCache:
    """有界结构共享摘要缓存，利用持久化映射与不可变角色快照的 O(1) 标识复用未改动子树摘要"""

    MAX_MAPS = 65536
    MAX_CHARS = 16384

    __slots__ = (
        "_is_pmap",
        "_map_id",
        "_same_map",
        "_same_char",
        "_maps",
        "_chars",
    )

    def __init__(self) -> None:
        """惰性绑定内核持久化映射与角色身份判断函数并初始化有界缓存表"""
        from Script.Kernel import state as kstate

        self._is_pmap = kstate.is_persistent_map
        self._map_id = kstate.map_identity
        self._same_map = kstate.same_map
        self._same_char = kstate.same_character
        self._maps: dict[int, tuple[object, bytes]] = {}
        self._chars: dict[tuple[str, int], tuple[object, bytes]] = {}

    def get_map(self, mapping: object) -> tuple[int | None, bytes | None]:
        """查询不可变持久化映射的缓存 Merkle 摘要；普通可变字典返回 (None, None)"""
        if not self._is_pmap(mapping):
            return None, None
        ident = self._map_id(mapping)
        hit = self._maps.get(ident)
        if hit is not None and self._same_map(hit[0], mapping):
            return ident, hit[1]
        return ident, None

    def put_map(self, ident: int, mapping: object, digest: bytes) -> None:
        """写入持久化映射的 Merkle 摘要，超限时清理最旧一半条目"""
        if len(self._maps) >= self.MAX_MAPS:
            drop = self.MAX_MAPS // 2
            for key in list(self._maps)[:drop]:
                del self._maps[key]
        self._maps[ident] = (mapping, digest)

    def get_char(self, who: str, char: object) -> tuple[int, bytes | None]:
        """查询不可变角色快照的缓存摘要"""
        ident_fn = getattr(char, "identity_id", None)
        ident = int(ident_fn()) if callable(ident_fn) else id(char)
        hit = self._chars.get((who, ident))
        if hit is not None and self._same_char(hit[0], char):
            return ident, hit[1]
        return ident, None

    def put_char(
        self, who: str, ident: int, char: object, digest: bytes
    ) -> None:
        """写入角色快照摘要，超限时清理最旧一半条目"""
        if len(self._chars) >= self.MAX_CHARS:
            drop = self.MAX_CHARS // 2
            for key in list(self._chars)[:drop]:
                del self._chars[key]
        self._chars[(who, ident)] = (char, digest)


def canonical_bytes(value: object, cache: DigestCache | None = None) -> bytes:
    """把值编码为严格区分类型的规范化字节串，用于集合与异构键排序"""
    parts: list[bytes] = []
    emit_canonical(parts.append, value, cache)
    return b"".join(parts)


def _mapping_digest(
    mapping: Mapping[Any, Any], cache: DigestCache | None
) -> bytes:
    """计算任意映射的 Merkle SHA-256 原始字节（dict 与持久化 Map 产出完全相同的摘要）"""
    ident: int | None = None
    if cache is not None:
        ident, cached = cache.get_map(mapping)
        if cached is not None:
            return cached
    sub = hashlib.sha256()
    write = sub.update
    items = list(mapping.items())
    if all(type(k) is str for k, _ in items):
        items.sort(key=lambda pair: str(pair[0]))
        write(f"M{len(items)}:".encode("ascii"))
        for key, item in items:
            emit_canonical(write, key, cache)
            emit_canonical(write, item, cache)
        write(b";")
    else:
        keyed = sorted(
            ((canonical_bytes(k, cache), item) for k, item in items),
            key=lambda pair: pair[0],
        )
        write(f"M{len(keyed)}:".encode("ascii"))
        for key_bytes, item in keyed:
            write(key_bytes)
            emit_canonical(write, item, cache)
        write(b";")
    raw_digest = sub.digest()
    if cache is not None and ident is not None:
        cache.put_map(ident, mapping, raw_digest)
    return raw_digest


def emit_canonical(
    write: Callable[[bytes], object],
    value: object,
    cache: DigestCache | None = None,
) -> None:
    """把语义值按严格类型标签写入字节流，不支持的类型抛出 TypeError"""
    kind = type(value)
    if value is None:
        write(b"N;")
        return
    if kind is bool:
        write(b"B1;" if value else b"B0;")
        return
    if kind is int:
        write(f"I{value};".encode("ascii"))
        return
    if kind is float:
        assert isinstance(value, float)
        if math.isnan(value):
            write(b"F\x7f\xf8\x00\x00\x00\x00\x00\x00")
        else:
            write(b"F" + struct.pack("!d", value))
        return
    if kind is Fraction:
        assert isinstance(value, Fraction)
        write(f"Q{value.numerator}/{value.denominator};".encode("ascii"))
        return
    if kind is str:
        assert isinstance(value, str)
        raw = value.encode("utf-8")
        write(f"S{len(raw)}:".encode("ascii"))
        write(raw)
        write(b";")
        return
    if kind is tuple or kind is list:
        assert isinstance(value, (tuple, list))
        write(f"L{len(value)}:".encode("ascii"))
        for item in value:
            emit_canonical(write, item, cache)
        write(b";")
        return
    if kind is set or kind is frozenset:
        assert isinstance(value, (set, frozenset))
        encoded = sorted(canonical_bytes(item, cache) for item in value)
        write(f"E{len(encoded)}:".encode("ascii"))
        for item_bytes in encoded:
            write(item_bytes)
        write(b";")
        return
    if kind is dict or isinstance(value, Mapping):
        assert isinstance(value, Mapping)
        write(b"MH:")
        write(_mapping_digest(value, cache))
        write(b";")
        return
    raise TypeError(f"不支持规范化编码的类型: {kind.__name__}")


def value_digest(value: object, cache: DigestCache | None = None) -> str:
    """计算单个规范化值的 SHA-256 十六进制摘要"""
    digest = hashlib.sha256()
    emit_canonical(digest.update, value, cache)
    return digest.hexdigest()


def _emit_action(
    write: Callable[[bytes], object],
    action: core.Action,
    cache: DigestCache | None,
) -> None:
    """把内核 Action 的全部语义字段写入规范化摘要流"""
    write(b"A:")
    emit_canonical(write, action.who, cache)
    emit_canonical(write, action.action_id, cache)
    emit_canonical(write, action.action_data, cache)
    emit_canonical(write, action.start, cache)
    emit_canonical(write, action.duration, cache)
    emit_canonical(write, str(action.status.value), cache)
    emit_canonical(write, action.interrupted_at, cache)
    emit_canonical(write, action.end_settled, cache)
    write(b";")


_HUNGER_KEY = "hunger.level"
_NEEDS_KEY = "body.needs"
_OFFSTAGE_KEY = "roster.offstage"
_HUNGER_DEFAULT = 2_400_000
_LEGACY_NEEDS_DEFAULT: Mapping[str, int] = {
    "tired": 0,
    "hunger": _HUNGER_DEFAULT,
    "urine": 0,
    "milk": 0,
    "hit": 0,
    "hit_max": 0,
    "mana": 0,
    "mana_max": 0,
    "sanity": 0,
    "sanity_max": 0,
    "angry": 0,
    "sleep": 0,
    "desire": 0,
    "drunk": 0,
}


def _project_char_mapping(
    data: Mapping[Any, Any],
) -> Mapping[Any, Any]:
    """将迁移后的 hunger.level 投影回旧键 body.needs["hunger"]，保证键迁移期间轨迹位级一致"""
    has_level = _HUNGER_KEY in data
    raw_needs = data.get(_NEEDS_KEY)
    needs_missing_hunger = (
        isinstance(raw_needs, Mapping) and "hunger" not in raw_needs
    )
    if not has_level and not needs_missing_hunger:
        return data
    level_val = data[_HUNGER_KEY] if has_level else _HUNGER_DEFAULT
    out = dict(data)
    if has_level:
        del out[_HUNGER_KEY]
    if needs_missing_hunger:
        assert isinstance(raw_needs, Mapping)
        projected_needs = dict(raw_needs)
        projected_needs["hunger"] = level_val
        out[_NEEDS_KEY] = projected_needs
    elif _NEEDS_KEY not in out and has_level and level_val != _HUNGER_DEFAULT:
        projected_needs = dict(_LEGACY_NEEDS_DEFAULT)
        projected_needs["hunger"] = level_val
        out[_NEEDS_KEY] = projected_needs
    return out


def _project_global_mapping(
    data: Mapping[Any, Any],
) -> Mapping[Any, Any]:
    """对全局数据中的 roster.offstage 离场角色条目应用与在编角色一致的键名投影"""
    raw_offstage = data.get(_OFFSTAGE_KEY)
    if not isinstance(raw_offstage, Mapping):
        return data
    changed = False
    projected_off: dict[Any, Any] = {}
    for who, entry in raw_offstage.items():
        if isinstance(entry, Mapping):
            mapped = _project_char_mapping(entry)
            if mapped is not entry:
                changed = True
            projected_off[who] = mapped
        else:
            projected_off[who] = entry
    if not changed:
        return data
    out = dict(data)
    out[_OFFSTAGE_KEY] = projected_off
    return out


def _character_digest(
    who: str, char: core.Character, cache: DigestCache | None
) -> bytes:
    """计算单个角色快照的 Merkle SHA-256 原始字节"""
    ident = 0
    if cache is not None:
        ident, cached = cache.get_char(who, char)
        if cached is not None:
            return cached
    sub = hashlib.sha256()
    write = sub.update
    write(b"CH:")
    emit_canonical(write, who, cache)
    _emit_action(write, char.action, cache)
    emit_canonical(write, _project_char_mapping(char.data), cache)
    write(b";")
    raw_digest = sub.digest()
    if cache is not None:
        cache.put_char(who, ident, char, raw_digest)
    return raw_digest


def canonical_digest(
    state: core.GameState, *, cache: DigestCache | None = None
) -> str:
    """计算完整语义 GameState（时钟、有序角色表与全局数据，不含 index）的 SHA-256 摘要"""
    digest = hashlib.sha256()
    write = digest.update
    write(b"G:")
    emit_canonical(write, state.clock, cache)
    char_keys = sorted(state.characters)
    write(f"C{len(char_keys)}:".encode("ascii"))
    for who in char_keys:
        write(_character_digest(who, state.characters[who], cache))
    write(b";D:")
    emit_canonical(write, _project_global_mapping(state.data), cache)
    write(b";")
    return digest.hexdigest()


def rng_digest() -> str:
    """计算当前 Python 全局 random.getstate()（版本、MT19937 状态与 gauss_next）的 SHA-256 摘要"""
    return value_digest(random.getstate())


def _same_value(left: object, right: object) -> bool:
    """严格区分类型的语义相等判断（True != 1 != 1.0 != Fraction(1, 1)，-0.0 != 0.0）"""
    lk = type(left)
    rk = type(right)
    if lk is rk:
        if lk is float:
            assert isinstance(left, float) and isinstance(right, float)
            if math.isnan(left) and math.isnan(right):
                return True
            return struct.pack("!d", left) == struct.pack("!d", right)
        if lk in (type(None), bool, int, Fraction, str):
            return bool(left == right)
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(
            _same_value(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, (set, frozenset)) and isinstance(
        right, (set, frozenset)
    ):
        return canonical_bytes(left) == canonical_bytes(right)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if len(left) != len(right):
            return False
        return _mapping_digest(left, None) == _mapping_digest(right, None)
    return False


def _diff_values(
    path: str,
    expected: object,
    actual: object,
    diffs: list[tuple[str, Any, Any]],
    limit: int,
) -> None:
    """递归收集两个语义值之间至多 limit 条精确路径差异"""
    if len(diffs) >= limit or _same_value(expected, actual):
        return
    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        exp_by_key = {canonical_bytes(k): (k, v) for k, v in expected.items()}
        act_by_key = {canonical_bytes(k): (k, v) for k, v in actual.items()}
        for key_bytes in sorted(set(exp_by_key) | set(act_by_key)):
            if len(diffs) >= limit:
                return
            if key_bytes not in exp_by_key:
                act_k, act_v = act_by_key[key_bytes]
                diffs.append((f"{path}.{act_k}", MISSING, act_v))
            elif key_bytes not in act_by_key:
                exp_k, exp_v = exp_by_key[key_bytes]
                diffs.append((f"{path}.{exp_k}", exp_v, MISSING))
            else:
                exp_k, exp_v = exp_by_key[key_bytes]
                _act_k, act_v = act_by_key[key_bytes]
                _diff_values(f"{path}.{exp_k}", exp_v, act_v, diffs, limit)
        return
    if isinstance(expected, (list, tuple)) and isinstance(
        actual, (list, tuple)
    ):
        if len(expected) != len(actual):
            diffs.append((f"{path}.__len__", len(expected), len(actual)))
            if len(diffs) >= limit:
                return
        for idx in range(min(len(expected), len(actual))):
            if len(diffs) >= limit:
                return
            _diff_values(
                f"{path}[{idx}]", expected[idx], actual[idx], diffs, limit
            )
        return
    diffs.append((path, expected, actual))


def diff_states(
    expected_state: core.GameState,
    actual_state: core.GameState,
    limit: int = 50,
) -> list[tuple[str, Any, Any]]:
    """逐字段对比两个 GameState 的语义内容（不含 index），返回至多 limit 条 (路径, 期望, 实际)"""
    diffs: list[tuple[str, Any, Any]] = []
    if limit <= 0:
        return diffs
    if expected_state.clock != actual_state.clock:
        diffs.append(("clock", expected_state.clock, actual_state.clock))
    all_whos = sorted(
        set(expected_state.characters) | set(actual_state.characters)
    )
    for who in all_whos:
        if len(diffs) >= limit:
            return diffs
        exp_char = expected_state.characters.get(who)
        act_char = actual_state.characters.get(who)
        if exp_char is None:
            diffs.append((f"characters.{who}", MISSING, act_char))
            continue
        if act_char is None:
            diffs.append((f"characters.{who}", exp_char, MISSING))
            continue
        ea, aa = exp_char.action, act_char.action
        for field_name, ev, av in (
            ("who", ea.who, aa.who),
            ("action_id", ea.action_id, aa.action_id),
            ("action_data", ea.action_data, aa.action_data),
            ("start", ea.start, aa.start),
            ("duration", ea.duration, aa.duration),
            ("status", str(ea.status.value), str(aa.status.value)),
            ("interrupted_at", ea.interrupted_at, aa.interrupted_at),
            ("end_settled", ea.end_settled, aa.end_settled),
        ):
            if len(diffs) >= limit:
                return diffs
            _diff_values(
                f"characters.{who}.action.{field_name}", ev, av, diffs, limit
            )
        if len(diffs) >= limit:
            return diffs
        _diff_values(
            f"characters.{who}.data", exp_char.data, act_char.data, diffs, limit
        )
    if len(diffs) < limit:
        _diff_values(
            "data", expected_state.data, actual_state.data, diffs, limit
        )
    return diffs
