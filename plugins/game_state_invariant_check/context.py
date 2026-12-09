# -*- coding: UTF-8 -*-
"""
静态检查系统 - 纯只读检查上下文（CheckContext）
直接面向不可变 GameState 提供实例私有缓存与零拷贝只读视图，
完全脱离 core.state()、working._reading()、game_time.now() 与领域模块级全局缓存。
"""

from collections.abc import Callable, Mapping, Sequence
import datetime
from typing import Any, cast

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import (
    history,
    identity,
    location,
    modes,
    playthrough,
    roster,
    scene_state,
    status,
    work,
)
from plugins import character_location, working_buffer as working
from . import context_helpers
from .check_registry import CharacterUniverse, CheckFailure
from .context_helpers import CharViewsMixin
from .context_views import (
    DecodeCache,
    decode_identity,
    materialize_live_game,
)

_EMPTY_MAP: Mapping[str, Any] = kernel_state.EMPTY_DATA


def _is_npc_key(who: str) -> bool:
    return bool(who) and who[0] != "0" and who.isascii() and who.isdigit()


class CheckContext(CharViewsMixin):
    """单次检查扫描的纯只读视图上下文，所有解码缓存均私有持有，100% 线程安全。"""

    __slots__ = (
        "game",
        "clock",
        "live_mode",
        "_cache",
        "_now",
        "_offstage",
        "_identity_raw",
        "_all_cids",
        "_identity_set",
        "_active_cids",
        "_active_set",
        "_live_cids",
        "_scene_by_room_fallback",
        "_scene_membership",
        "_scene_name_index",
        "_dorm_residents",
        "_dorm_occupancy",
    )

    def __init__(
        self,
        game: core.GameState,
        *,
        cache: DecodeCache | None = None,
        live_mode: bool = False,
    ) -> None:
        """围绕不可变 GameState 构造纯读上下文，可选复用引擎私有 DecodeCache。"""
        self.game = game
        self.clock = game.clock
        self.live_mode = live_mode
        self._cache = cache if cache is not None else DecodeCache()
        self._now: datetime.datetime | None = None
        raw_off = game.data.get(working.OFFSTAGE)
        self._offstage: Mapping[str, Mapping[str, core.JSON]] = (
            cast(Mapping[str, Mapping[str, core.JSON]], raw_off)
            if isinstance(raw_off, Mapping)
            else cast(Mapping[str, Mapping[str, core.JSON]], _EMPTY_MAP)
        )
        raw_id = game.data.get(identity.KEY)
        self._identity_raw: Mapping[str, Mapping[str, Any]] = (
            cast(Mapping[str, Mapping[str, Any]], raw_id)
            if isinstance(raw_id, Mapping)
            else cast(Mapping[str, Mapping[str, Any]], _EMPTY_MAP)
        )
        self._all_cids: tuple[int, ...] | None = None
        self._identity_set: frozenset[int] | None = None
        self._active_cids: tuple[int, ...] | None = None
        self._active_set: frozenset[int] | None = None
        self._live_cids: tuple[int, ...] | None = None
        self._scene_by_room_fallback: Mapping[str, Mapping[str, int]] | None = (
            None
        )
        self._scene_membership: Mapping[int, tuple[str, ...]] | None = None
        self._scene_name_index: Mapping[str, tuple[str, ...]] | None = None
        self._dorm_residents: frozenset[int] | None = None
        self._dorm_occupancy: dict[str, int] | None = None

    @classmethod
    def from_live(cls) -> "CheckContext":
        """仅供旧版无参同步入口使用：物化当前缓冲区并返回只读上下文。"""
        return cls(materialize_live_game(), live_mode=True)

    @property
    def now(self) -> datetime.datetime:
        """从快照 game.clock 换算的游戏时间，绝不读取全局时钟。"""
        now = self._now
        if now is None:
            now = game_time.at(self.clock)
            self._now = now
        return now

    def global_stored(self, key: str) -> core.JSON:
        """读取 game.data 原始键（不补默认值）。"""
        return self.game.data.get(key)

    def global_raw(self, key: str) -> core.JSON:
        """读取 game.data 键，缺失时返回 working 登记的冻结默认值。"""
        val = self.game.data.get(key)
        return working.get(None, key, self.game) if val is None else val

    def index_raw(self, key: str) -> core.JSON:
        """读取 GameState.index 派生索引原始值。"""
        return self.game.index.get(key)

    def char_map(self, cid: int) -> Mapping[str, core.JSON] | None:
        """O(1) 读取角色的持久化数据映射（在编查 characters，离场查 offstage）。"""
        who = str(cid)
        ch = self.game.characters.get(who)
        if ch is not None:
            return ch.data
        entry = self._offstage.get(who)
        return entry if isinstance(entry, Mapping) else None

    def char_stored(self, cid: int, key: str) -> core.JSON:
        """读取角色键的原始存储值（缺失为 None）。"""
        cmap = self.char_map(cid)
        return None if cmap is None else cmap.get(key)

    def char_raw(self, cid: int, key: str) -> core.JSON:
        """读取角色键，缺失时返回 working 登记的冻结默认值。"""
        val = self.char_stored(cid, key)
        return working.get(str(cid), key, self.game) if val is None else val

    def _char_mapping(self, cid: int, key: str) -> Mapping[str, Any]:
        val = self.char_stored(cid, key)
        return (
            cast(Mapping[str, Any], val)
            if isinstance(val, Mapping)
            else _EMPTY_MAP
        )

    def status_raw(self, cid: int) -> Mapping[str, Any]:
        """O(1) 读取 body.status 原始映射。"""
        return self._char_mapping(cid, status.KEY)

    @property
    def identity_raw_map(self) -> Mapping[str, Mapping[str, Any]]:
        """返回 identity.characters 的原始只读映射。"""
        return self._identity_raw

    @property
    def all_cids(self) -> tuple[int, ...]:
        """按升序排列的全部角色 id 元组（按原始映射对象标识缓存）。"""
        if self._all_cids is None:
            raw = self._identity_raw
            self._all_cids = self._cache.get_or_build(
                "all_cids", raw, lambda: tuple(sorted(int(w) for w in raw))
            )
        return self._all_cids

    @property
    def identity_set(self) -> frozenset[int]:
        """全部角色 id 的不可变集合，供 O(1) 存在性判断。"""
        if self._identity_set is None:
            raw = self._identity_raw
            self._identity_set = self._cache.get_or_build(
                "identity_set", raw, lambda: frozenset(self.all_cids)
            )
        return self._identity_set

    def exists(self, cid: object) -> bool:
        """判断整数角色 id 是否存在于身份表。"""
        return type(cid) is int and cid in self.identity_set

    def char_record(self, cid: int) -> Mapping[str, Any] | None:
        """O(1) 读取角色原始身份记录映射。"""
        rec = self._identity_raw.get(str(cid))
        return rec if isinstance(rec, Mapping) else None

    def char_name(self, cid: int) -> str:
        """O(1) 读取角色名，不构造 Identity 对象。"""
        rec = self._identity_raw.get(str(cid))
        return str(rec.get("name", "?")) if isinstance(rec, Mapping) else "?"

    def identity_of(self, cid: int) -> identity.Identity | None:
        """按实例私有缓存解码角色 Identity，绝不写入 identity._built。"""
        rec = self._identity_raw.get(str(cid))
        if not isinstance(rec, Mapping):
            return None
        return self._cache.get_or_build(
            "identity", rec, lambda: decode_identity(cid, rec)
        )

    @property
    def raw_roster_index(self) -> core.JSON:
        """读取 GameState.index['roster.active'] 原始索引值。"""
        return self.game.index.get(roster.ACTIVE_INDEX)

    @property
    def active_cids(self) -> tuple[int, ...]:
        """升序在编 NPC 角色 id 元组（不含 0 号玩家）。"""
        if self._active_cids is None:
            raw = self.game.index.get(roster.ACTIVE_INDEX)
            if type(raw) is tuple:
                self._active_cids = cast(tuple[int, ...], raw)
            else:
                chars = self.game.characters
                self._active_cids = self._cache.get_or_build(
                    "active_cids",
                    chars,
                    lambda: tuple(
                        sorted(int(w) for w in chars if _is_npc_key(w))
                    ),
                )
        return self._active_cids

    @property
    def active_set(self) -> frozenset[int]:
        """在编 NPC 角色 id 不可变集合。"""
        if self._active_set is None:
            cids = self.active_cids
            self._active_set = self._cache.get_or_build(
                "active_set", cids, lambda: frozenset(cids)
            )
        return self._active_set

    def in_roster(self, cid: object) -> bool:
        """常数时间判断角色是否在在编名册中（0 号玩家恒为 False）。"""
        return type(cid) is int and cid > 0 and str(cid) in self.game.characters

    @property
    def live_cids(self) -> tuple[int, ...]:
        """升序活跃角色 id 元组（在编 NPC 加上存在的 0 号玩家）。"""
        if self._live_cids is None:
            self._live_cids = (
                (0, *self.active_cids)
                if 0 in self.identity_set
                else self.active_cids
            )
        return self._live_cids

    def cids_for(self, universe: CharacterUniverse) -> tuple[int, ...]:
        """按 CharacterUniverse 返回确定升序的角色 id 元组。"""
        if universe is CharacterUniverse.ALL:
            return self.all_cids
        if universe is CharacterUniverse.LIVE:
            return self.live_cids
        if universe is CharacterUniverse.ACTIVE_NPCS:
            return self.active_cids
        return (0,) if 0 in self.identity_set else ()

    @property
    def debug_mode(self) -> bool:
        return bool(self.game.data.get(modes.DEBUG, False))

    @property
    def time_stop(self) -> bool:
        return bool(self.game.data.get(modes.TIME_STOP, False))

    @property
    def group_sex(self) -> bool:
        return bool(self.game.data.get(modes.GROUP_SEX, False))

    @property
    def sex_class(self) -> bool:
        return bool(self.game.data.get(modes.SEX_CLASS, False))

    @property
    def scene_closed(self) -> Mapping[str, int]:
        return cast(Mapping[str, int], self.global_raw(scene_state.CLOSED))

    @property
    def scene_by_room(self) -> Mapping[str, Mapping[str, int]]:
        player = self.game.characters.get("0")
        raw_loc = (
            self.game.index.get(character_location.INDEX_KEY)
            if player is not None
            and isinstance(
                player.data.get(character_location.LOCATION_KEY), str
            )
            and bool(player.data.get(character_location.LOCATION_KEY))
            else None
        )
        if isinstance(raw_loc, Mapping):
            return self._cache.get_or_build(
                "scene_by_room_loc",
                raw_loc,
                lambda: context_helpers.build_scene_by_room_from_loc(raw_loc),
            )
        raw = self.game.index.get(scene_state.BY_ROOM)
        if isinstance(raw, Mapping):
            return cast(Mapping[str, Mapping[str, int]], raw)
        if self._scene_by_room_fallback is None:
            rebuilt = scene_state.rebuild_state(self.game)
            self._scene_by_room_fallback = cast(
                Mapping[str, Mapping[str, int]],
                rebuilt.index.get(scene_state.BY_ROOM, _EMPTY_MAP),
            )
        return self._scene_by_room_fallback

    def room_occupants(self, path: str) -> tuple[int, ...]:
        room_map = self.scene_by_room.get(path)
        if not room_map:
            return ()
        return self._cache.get_or_build(
            "room_occ", room_map, lambda: tuple(sorted(room_map.values()))
        )

    @property
    def scene_membership(self) -> Mapping[int, tuple[str, ...]]:
        if self._scene_membership is None:
            by_room = self.scene_by_room
            self._scene_membership = self._cache.get_or_build(
                "scene_membership",
                by_room,
                lambda: context_helpers.build_scene_membership(by_room),
            )
        return self._scene_membership

    @property
    def scene_name_index(self) -> Mapping[str, tuple[str, ...]]:
        if self._scene_name_index is None:
            sd = constant.scene_data
            self._scene_name_index = self._cache.get_or_build(
                "scene_name_index",
                sd,
                lambda: context_helpers.build_scene_name_index(sd),
            )
        return self._scene_name_index

    def clock_marks(self) -> tuple[Any, Any]:
        return (self.game.data.get("ticked"), self.game.data.get("settled_day"))

    def history_recent(self) -> tuple[str, ...]:
        log = cast(Mapping[str, Any], self.global_raw(history.LOG))
        return tuple(cast(Sequence[str], log.get("recent", ())))

    def history_today_count(self) -> int:
        return len(cast(Mapping[str, Any], self.global_raw(history.TODAY)))

    def game_round(self) -> int:
        return cast(int, self.global_raw(playthrough.ROUND))

    def current_country(self) -> int:
        return location.country(self.game)

    def work_lead_state(self, cid: Any, work_id: int) -> work.LeadState:
        return context_helpers.work_lead_state(self, cid, work_id)

    def power_storage_max(self) -> int:
        return context_helpers.power_storage_max(self)

    def dormitory_max_open_layer(self) -> int:
        return context_helpers.dormitory_max_open_layer(self)

    def dormitory_resident_ids(self) -> frozenset[int]:
        if self._dorm_residents is None:
            self._dorm_residents = context_helpers.dormitory_resident_ids(self)
        return self._dorm_residents

    def open_dormitory_room_occupancy(self) -> dict[str, int]:
        if self._dorm_occupancy is None:
            self._dorm_occupancy = (
                context_helpers.open_dormitory_room_occupancy(self)
            )
        return dict(self._dorm_occupancy)


def resolve_ctx(ctx: CheckContext | None) -> CheckContext:
    """检查函数入口辅助：传入上下文时直接沿用，缺省时物化当前缓冲区。"""
    return ctx if ctx is not None else CheckContext.from_live()


def run_per_char_check(
    ctx: CheckContext | None,
    universe: CharacterUniverse,
    check_one: Callable[[CheckContext, int], list[CheckFailure]],
) -> list[CheckFailure]:
    """在指定角色集合上按升序逐角色执行单角色检查函数并汇总失败列表。"""
    resolved = resolve_ctx(ctx)
    failures: list[CheckFailure] = []
    for cid in resolved.cids_for(universe):
        failures.extend(check_one(resolved, cid))
    return failures
