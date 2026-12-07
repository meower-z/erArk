# -*- coding: UTF-8 -*-
"""
静态检查系统 - 实例私有解码缓存与纯视图编解码助手
所有缓存均由单次评估上下文或单个增量引擎实例独占，绝不读写领域模块级全局可变字典。
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
import datetime
from typing import Any, cast

from Script.Core import game_type
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import (
    activity,
    dirty_codec,
    growth,
    h_state_codec,
    hypnosis,
    identity,
    pregnancy,
    roster,
    scene_state,
    wardrobe,
)
from Script.Modules.domains.activity_record import Behavior
from Script.Modules.gameplay_resolution import working

_MAX_CACHE_ENTRIES = 8192


class DecodeCache:
    """实例私有的对象标识解码缓存，通过持有原对象引用防止 id 复用导致命中失配。"""

    __slots__ = ("_entries", "_max_entries")

    def __init__(self, max_entries: int = _MAX_CACHE_ENTRIES) -> None:
        """构造空缓存实例。"""
        self._entries: dict[tuple[str, int], tuple[object, Any]] = {}
        self._max_entries = max_entries

    def get_or_build[T](
        self, tag: str, raw: object, builder: Callable[[], T]
    ) -> T:
        """按 (tag, id(raw)) 查找缓存，对象标识一致时直接复用，否则构造并缓存。"""
        key = (tag, id(raw))
        hit = self._entries.get(key)
        if hit is not None and hit[0] is raw:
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


def decode_growth_view(raw: core.JSON) -> game_type.CHILD_GROWTH | None:
    """将 growth.child 原始映射解码为 CHILD_GROWTH 对象，缺失时返回 None。"""
    if raw is None or not isinstance(raw, Mapping):
        return None
    return growth._decode(cast(Mapping[str, core.JSON], raw))


def decode_pregnancy_view(raw: core.JSON) -> game_type.PREGNANCY:
    """将 body.pregnancy 原始映射解码为 PREGNANCY 对象，不触碰 pregnancy._open。"""
    return pregnancy._decode_fields(cast(Mapping[str, core.JSON], raw))


def decode_hypnosis_view(raw: core.JSON) -> game_type.HYPNOSIS:
    """将 mind.hypnosis 原始映射解码为 HYPNOSIS 对象。"""
    stored = cast(Mapping[str, Any], raw)
    out = game_type.HYPNOSIS()
    if not stored:
        return out
    out.hypnosis_degree = stored.get(
        "hypnosis_degree", hypnosis.DEFAULT["hypnosis_degree"]
    )
    out.increase_body_sensitivity = stored.get(
        "increase_body_sensitivity",
        hypnosis.DEFAULT["increase_body_sensitivity"],
    )
    out.force_ovulation = stored.get(
        "force_ovulation", hypnosis.DEFAULT["force_ovulation"]
    )
    out.blockhead = stored.get("blockhead", hypnosis.DEFAULT["blockhead"])
    out.active_h = stored.get("active_h", hypnosis.DEFAULT["active_h"])
    out.roleplay = list(stored.get("roleplay", hypnosis.DEFAULT["roleplay"]))
    out.pain_as_pleasure = stored.get(
        "pain_as_pleasure", hypnosis.DEFAULT["pain_as_pleasure"]
    )
    return out


def decode_behavior(raw: core.JSON) -> Behavior:
    """将 activity.behavior 原始映射包装为只读 Behavior。"""
    return Behavior(cast(Mapping[str, Any], raw))


def decode_second_behaviors(raw: core.JSON) -> Mapping[str, int]:
    """将 activity.second_behavior 原始映射解码为按配置排序的只读映射。"""
    return activity._second_view(raw)


def registered_default(key: str) -> core.JSON:
    """读取领域键在 working 中登记的冻结默认值，未登记时返回 None。"""
    spec = working._keys.get(key)
    return None if spec is None else spec.default


def _overlay_roster_and_pending(
    base: core.GameState,
    buf: working._Buffer,
) -> core.GameState:
    chars_mut = base.characters.mutate()
    raw_off = base.data.get(working.OFFSTAGE)
    off_base = (
        cast(core.StateData, raw_off)
        if isinstance(raw_off, Mapping)
        else kernel_state.EMPTY_DATA
    )
    off_batch = kernel_state.MapBatch(off_base)
    off_dirty = False
    data_batch = kernel_state.MapBatch(base.data)
    data_dirty = False

    for who, joining in buf.roster_ops.items():
        if joining:
            if who not in chars_mut:
                parked = off_batch.pop(who, None)
                off_dirty = off_dirty or parked is not None
                char_data = (
                    kernel_state.frozen_data(
                        cast(Mapping[str, core.JSON], parked)
                    )
                    if isinstance(parked, Mapping)
                    else kernel_state.EMPTY_DATA
                )
                act = core.Action(
                    who=who,
                    action_id="",
                    action_data=None,
                    start=base.clock,
                    duration=0,
                )
                chars_mut[who] = core.Character(action=act, data=char_data)
        else:
            if who in chars_mut:
                old_char = chars_mut[who]
                del chars_mut[who]
                off_batch[who] = old_char.data
                off_dirty = True

    for who in buf.forgotten:
        if off_batch.pop(who, None) is not None:
            off_dirty = True

    for (who, key), hit in buf.pending.items():
        if not hit.written:
            continue
        if who is None:
            data_batch[key] = hit.value
            data_dirty = True
            continue
        if who in chars_mut:
            ch = chars_mut[who]
            chars_mut[who] = replace(
                ch, data=kernel_state.map_set(ch.data, key, hit.value)
            )
        else:
            existing = off_batch.get(who)
            base_rec = (
                cast(Mapping[str, core.JSON], existing)
                if isinstance(existing, Mapping)
                else kernel_state.EMPTY_DATA
            )
            off_batch[who] = kernel_state.map_set(base_rec, key, hit.value)
            off_dirty = True

    if off_dirty:
        data_batch[working.OFFSTAGE] = off_batch.finish()
        data_dirty = True

    new_chars = chars_mut.finish()
    new_data = data_batch.finish() if data_dirty else base.data
    updated = replace(base, characters=new_chars, data=new_data)
    if buf.roster_ops:
        updated = roster.rebuild_state(updated)
    pos_dirty = activity.POSITION in buf.revisions or bool(buf.roster_ops)
    if pos_dirty:
        updated = scene_state.rebuild_state(updated)
    return updated


def materialize_live_game() -> core.GameState:
    """
    仅供旧版无参同步入口使用：将当前 working 缓冲区（若有未提交写入）物化为纯 GameState 快照。
    缓冲区无未提交写入时 O(1) 直接返回底层不可变 GameState。
    """
    buf = working._reading()
    base = buf.game()
    if not buf.pending and not buf.roster_ops and not buf.forgotten:
        return base
    return _overlay_roster_and_pending(base, buf)
