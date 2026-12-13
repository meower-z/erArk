"""
零内核启动纯合成契约视图（SyntheticView / SyntheticTriggerView）
==============================================================
供插件快速单测在无需启动内核或构造 World 的前提下直接测试处理器返回的 Changes、
键控随机数以及触发器 watch 声明边界。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from Script.Kernel._contract_changes import (
    UndeclaredWatchError,
    normalize_legacy_reads,
    validate_legacy_read,
)
from Script.Kernel._contract_fields import (
    CharacterField,
    CharacterMap,
    GlobalField,
    GlobalMap,
    IndexDef,
    WatchTarget,
)
from Script.Kernel._contract_rng import KeyedRng
from Script.Kernel._contract_view import _UNSET, BaseView, compile_watch
from Script.Kernel.state import (
    EMPTY_DATA,
    JSON,
    Action,
    ActionStatus,
    frozen_data,
)


def _normalize_key(item: object) -> str:
    if isinstance(
        item, CharacterField | GlobalField | CharacterMap | GlobalMap | IndexDef
    ):
        return item.key
    if isinstance(item, str):
        return item
    raise TypeError(f"unsupported synthetic view key {item!r}")


class _SyntheticBase(BaseView):
    __slots__ = (
        "_clock",
        "_sub",
        "_save_seed",
        "_plugin_id",
        "_legacy_reads",
        "_chars",
        "_globals",
        "_actions",
        "_indexes",
        "_char_keys",
    )

    def __init__(
        self,
        *,
        clock: int = 0,
        sub: int = 0,
        save_seed: int = 0,
        plugin_id: str = "",
        characters: Mapping[str, Mapping[Any, JSON]] | None = None,
        globals_: Mapping[Any, JSON] | None = None,
        actions: Mapping[str, Action] | None = None,
        indexes: Mapping[Any, JSON] | None = None,
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        frozen_chars: dict[str, Mapping[str, JSON]] = {}
        for who, data in (characters or {}).items():
            frozen_chars[who] = frozen_data(
                {_normalize_key(k): v for k, v in data.items()}
            )
        frozen_globals = frozen_data(
            {_normalize_key(k): v for k, v in (globals_ or {}).items()}
        )
        frozen_indexes = frozen_data(
            {_normalize_key(k): v for k, v in (indexes or {}).items()}
        )
        act_map: dict[str, Action] = {}
        for who in frozen_chars:
            if actions is not None and who in actions:
                act_map[who] = actions[who]
            else:
                act_map[who] = Action(
                    who,
                    "kernel.Idle",
                    None,
                    clock,
                    0,
                    ActionStatus.FINISHED,
                    None,
                    True,
                )
        object.__setattr__(self, "_clock", clock)
        object.__setattr__(self, "_sub", sub)
        object.__setattr__(self, "_save_seed", save_seed)
        object.__setattr__(self, "_plugin_id", plugin_id)
        object.__setattr__(
            self, "_legacy_reads", normalize_legacy_reads(legacy_reads)
        )
        object.__setattr__(self, "_chars", frozen_chars)
        object.__setattr__(self, "_globals", frozen_globals)
        object.__setattr__(self, "_actions", act_map)
        object.__setattr__(self, "_indexes", frozen_indexes)
        object.__setattr__(self, "_char_keys", tuple(sorted(frozen_chars)))

    @property
    def clock(self) -> int:
        return self._clock

    @property
    def sub(self) -> int:
        return self._sub

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        if isinstance(field, CharacterField):
            if who is None:
                raise TypeError(f"CharacterField {field.key!r} requires who")
            return self._chars[who].get(field.key, field.default)
        if who is not None:
            raise TypeError(f"GlobalField {field.key!r} does not accept who")
        return self._globals.get(field.key, field.default)

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        if isinstance(map_field, CharacterMap):
            if who is None:
                raise TypeError(f"CharacterMap {map_field.key!r} requires who")
            raw = self._chars[who].get(map_field.key)
        else:
            if who is not None:
                raise TypeError(
                    f"GlobalMap {map_field.key!r} does not accept who"
                )
            raw = self._globals.get(map_field.key)
        return raw if isinstance(raw, Mapping) else EMPTY_DATA

    def characters(self) -> tuple[str, ...]:
        return self._char_keys

    def has(self, who: str) -> bool:
        return who in self._chars

    def action(self, who: str) -> Action:
        return self._actions[who]

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        idx_key = index.key if isinstance(index, IndexDef) else index
        raw = self._indexes.get(idx_key)
        if key is _UNSET:
            return raw
        if isinstance(raw, Mapping) and isinstance(key, str):
            return raw.get(key)
        return None

    def read_legacy(
        self,
        key: str,
        who: str | None = None,
        *,
        default: JSON = None,
    ) -> JSON:
        validate_legacy_read(self._plugin_id, self._legacy_reads, key, who)
        if who is None:
            return self._globals.get(key, default)
        return self._chars[who].get(key, default)


class SyntheticTriggerView(_SyntheticBase):
    """纯合成触发器视图：无 rng 属性并强制校验 watch 声明"""

    __slots__ = ("_watch", "_strict_watch")

    def __init__(
        self,
        *,
        clock: int = 0,
        sub: int = 0,
        plugin_id: str = "",
        characters: Mapping[str, Mapping[Any, JSON]] | None = None,
        globals_: Mapping[Any, JSON] | None = None,
        actions: Mapping[str, Action] | None = None,
        indexes: Mapping[Any, JSON] | None = None,
        watch: Iterable[WatchTarget] = (),
        strict_watch: bool = True,
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        super().__init__(
            clock=clock,
            sub=sub,
            plugin_id=plugin_id,
            characters=characters,
            globals_=globals_,
            actions=actions,
            indexes=indexes,
            legacy_reads=legacy_reads,
        )
        object.__setattr__(self, "_watch", compile_watch(watch))
        object.__setattr__(self, "_strict_watch", strict_watch)

    def _require(self, ok: bool, what: str) -> None:
        if self._strict_watch and not ok:
            raise UndeclaredWatchError(
                f"trigger read {what} not declared in watch"
            )

    @property
    def clock(self) -> int:
        self._require(self._watch.clock, "clock")
        return super().clock

    def get(
        self, field: CharacterField | GlobalField, who: str | None = None
    ) -> JSON:
        self._require(field.key in self._watch.tables, f"field {field.key!r}")
        return super().get(field, who)

    def map(
        self, map_field: CharacterMap | GlobalMap, who: str | None = None
    ) -> Mapping[str, JSON]:
        self._require(
            map_field.key in self._watch.tables, f"map {map_field.key!r}"
        )
        return super().map(map_field, who)

    def characters(self) -> tuple[str, ...]:
        self._require(self._watch.roster, "roster")
        return super().characters()

    def has(self, who: str) -> bool:
        self._require(self._watch.roster, f"roster({who!r})")
        return super().has(who)

    def action(self, who: str) -> Action:
        self._require(self._watch.actions, f"action({who!r})")
        return super().action(who)

    def lookup(self, index: IndexDef | str, key: object = _UNSET) -> JSON:
        idx_key = index.key if isinstance(index, IndexDef) else index
        self._require(idx_key in self._watch.indexes, f"index {idx_key!r}")
        return super().lookup(index, key)

    def read_legacy(
        self,
        key: str,
        who: str | None = None,
        *,
        default: JSON = None,
    ) -> JSON:
        validate_legacy_read(self._plugin_id, self._legacy_reads, key, who)
        self._require(key in self._watch.tables, f"legacy {key!r}")
        if who is None:
            return self._globals.get(key, default)
        return self._chars[who].get(key, default)


class SyntheticView(_SyntheticBase):
    """零内核启动的纯内存契约只读视图，供插件快速单测直接构造"""

    __slots__ = ()

    def __init__(
        self,
        *,
        clock: int = 0,
        sub: int = 0,
        save_seed: int = 0,
        plugin_id: str = "",
        characters: Mapping[str, Mapping[Any, JSON]] | None = None,
        globals_: Mapping[Any, JSON] | None = None,
        actions: Mapping[str, Action] | None = None,
        indexes: Mapping[Any, JSON] | None = None,
        legacy_reads: Iterable[str] | None = None,
    ) -> None:
        super().__init__(
            clock=clock,
            sub=sub,
            save_seed=save_seed,
            plugin_id=plugin_id,
            characters=characters,
            globals_=globals_,
            actions=actions,
            indexes=indexes,
            legacy_reads=legacy_reads,
        )

    def rng(self, tag: str, who: str | None = None) -> KeyedRng:
        """按合成视图参数派生确定性键控随机数流"""
        return KeyedRng.derived(
            self._save_seed,
            self._clock,
            self._sub,
            self._plugin_id,
            tag,
            who,
        )

    def as_trigger(
        self, watch: Iterable[WatchTarget], *, strict_watch: bool = True
    ) -> SyntheticTriggerView:
        """基于相同数据构造无 rng 的合成触发器视图"""
        return SyntheticTriggerView(
            clock=self._clock,
            sub=self._sub,
            plugin_id=self._plugin_id,
            characters=self._chars,
            globals_=self._globals,
            actions=self._actions,
            indexes=self._indexes,
            watch=watch,
            strict_watch=strict_watch,
            legacy_reads=self._legacy_reads,
        )
