# -*- coding: UTF-8 -*-
"""
静态检查系统 - 实例私有解码缓存与纯视图编解码助手
所有缓存均由单次评估上下文或单个增量引擎实例独占，绝不读写领域模块级全局可变字典。
"""

from collections.abc import Callable, Mapping
import datetime
from typing import Any, cast

from Script.Core import game_type
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import (
    activity,
    dirty_codec,
    h_state_codec,
    identity,
    wardrobe,
)
from Script.Modules.domains.activity_record import Behavior
from plugins import working_buffer as working

_MAX_CACHE_ENTRIES = 8192


class DecodeCache:
    """实例私有的对象标识解码缓存，通过持有原对象引用防止 id 复用导致命中失配。"""

    __slots__ = ("_entries", "_max_entries")

    def __init__(self, max_entries: int = _MAX_CACHE_ENTRIES) -> None:
        """构造空缓存实例。"""
        self._entries: dict[tuple[object, ...], tuple[object, Any]] = {}
        self._max_entries = max_entries

    def get_or_build[T](
        self, tag: str, raw: object, builder: Callable[[], T]
    ) -> T:
        """按底层结构标识或可哈希元组值查找缓存，命中时直接复用，否则构造并缓存。"""
        key: tuple[object, ...]
        if type(raw) is tuple:
            try:
                key = (tag, raw, tuple(map(type, raw)))
                hit = self._entries.get(key)
            except TypeError:
                return builder()
            if hit is not None:
                return cast(T, hit[1])
        else:
            key = (tag, kernel_state.map_identity(raw))
            hit = self._entries.get(key)
            if hit is not None and kernel_state.same_map(hit[0], raw):
                return cast(T, hit[1])
        built = builder()
        if len(self._entries) >= self._max_entries:
            drop_count = self._max_entries // 2
            for old_key in list(self._entries)[:drop_count]:
                self._entries.pop(old_key, None)
        self._entries[key] = (raw, built)
        return built

    def clear(self) -> None:
        """清空实例私有缓存。"""
        self._entries.clear()


def decode_identity(cid: int, record: Mapping[str, Any]) -> identity.Identity:
    """将单条原始身份映射解码为不可变 Identity，不触碰 identity._built 全局缓存。"""
    year, month, day = record["birthday"]
    return identity.Identity(
        cid,
        record["name"],
        record["sex"],
        record["talk_size"],
        record["text_color"],
        datetime.date(year, month, day),
        record["adv"],
        record["profession"],
        record["race"],
        record["token_text"],
    )


def decode_cloth_view(raw: core.JSON) -> wardrobe.ClothView:
    """将 body.cloth 原始映射解码为只读 ClothView，不触碰 readonly._views。"""
    return wardrobe._view(raw)


def decode_dirty_view(raw: core.JSON) -> game_type.DIRTY:
    """将 body.dirty 原始映射解码为 DIRTY 对象，不触碰 dirty._open。"""
    return dirty_codec.decode(cast(Mapping[str, Any], raw))


def decode_h_state_view(raw: core.JSON) -> game_type.BODY_H_STATE:
    """将 h.state 原始映射解码为 BODY_H_STATE 对象，不触碰 h_state._open。"""
    return h_state_codec.decode(cast(Mapping[str, Any], raw))


def decode_behavior(raw: core.JSON) -> Behavior:
    """将 activity.behavior 原始映射包装为只读 Behavior。"""
    return Behavior(cast(Mapping[str, Any], raw))


def decode_second_behaviors(raw: core.JSON) -> Mapping[str, int]:
    """将 activity.second_behavior 原始映射解码为按配置排序的只读映射。"""
    return activity._second_view(raw)


def materialize_live_game() -> core.GameState:
    """
    仅供旧版无参同步入口使用：将当前 working 缓冲区（若有未提交写入）物化为纯 GameState 快照。
    缓冲区无未提交写入时 O(1) 直接返回底层不可变 GameState。
    """
    return working.snapshot()
