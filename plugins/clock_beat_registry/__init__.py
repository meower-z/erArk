"""
角色时间流逝节拍登记表（plugins.clock_beat_registry）
==========================================
基础设施插件：维护按当前对局会话重建的角色时间流逝节拍处理表，
统一承接常规时间推进与时停名义结算，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from Script.Kernel import contract


@dataclass(frozen=True, slots=True)
class CharacterBeat:
    """单次角色时间流逝节拍的不可变窗口上下文"""

    who: str
    since: int
    until: int
    active_minutes: int
    time_stop: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.who, str) or not self.who:
            raise ValueError(f"who must be non-empty str, got {self.who!r}")
        if self.since < 0 or self.until < self.since:
            raise ValueError(
                f"invalid beat window [{self.since}, {self.until}]"
            )
        if self.active_minutes < 0:
            raise ValueError(
                f"active_minutes must be >= 0, got {self.active_minutes}"
            )


type BeatHandler = Callable[
    [contract.BaseView, CharacterBeat], contract.Changes
]
""" 单个角色时间流逝节拍处理函数签名：(view, beat) -> tuple[Change, ...] """


@dataclass(frozen=True, slots=True)
class BeatEntry:
    """已激活的单个角色时间流逝节拍登记项"""

    name: str
    owner: str
    handler: BeatHandler
    phase: int = 0


def overlap_minutes(
    start: int | None, duration: int, since: int, until: int
) -> int:
    """计算活动区间 [start, start + duration] 与时间窗 [since, until] 的重叠分钟数"""
    if start is None or duration <= 0 or until <= since:
        return 0
    return max(0, min(start + duration, until) - max(start, since))


def _check_beat_changes(result: object, name: str) -> contract.Changes:
    if not isinstance(result, tuple) or not all(
        contract.is_change(c) for c in result
    ):
        raise TypeError(
            f"clock_beat_registry {name!r} must return tuple[Change, ...], got {result!r}"
        )
    return cast(contract.Changes, result)


class BeatRegistry:
    """按阶段与会话活跃归属顺序就地重建的角色时间流逝节拍登记表"""

    def __init__(self) -> None:
        self._active: tuple[BeatEntry, ...] = ()
        self._entries: dict[str, BeatEntry] = {}
        self._active_owners: tuple[str, ...] = ()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按阶段与当前会话活跃归属顺序就地重建激活节拍表"""
        self._active_owners = tuple(dict.fromkeys(active_owners))
        order = {name: i for i, name in enumerate(self._active_owners)}
        self._active = tuple(
            sorted(
                (e for e in self._entries.values() if e.owner in order),
                key=lambda e: (e.phase, order[e.owner]),
            )
        )

    def register(
        self,
        name: str,
        handler: BeatHandler,
        *,
        owner: str | None = None,
        phase: int = 0,
    ) -> None:
        """登记角色时间流逝节拍处理函数；归属处于当前会话活跃列表时立即生效"""
        if not isinstance(name, str) or not name:
            raise ValueError(f"beat name must be non-empty str, got {name!r}")
        if not callable(handler):
            raise TypeError(
                f"beat handler for {name!r} must be callable, got {handler!r}"
            )
        resolved_owner = handler.__module__ if owner is None else owner
        if not isinstance(resolved_owner, str) or not resolved_owner:
            raise ValueError(
                f"beat owner must be non-empty str, got {resolved_owner!r}"
            )
        if type(phase) is not int:
            raise TypeError(f"beat phase must be int, got {phase!r}")
        prev = self._entries.get(name)
        if prev is not None and prev.owner != resolved_owner:
            del self._entries[name]
        self._entries[name] = BeatEntry(name, resolved_owner, handler, phase)
        if resolved_owner in self._active_owners or (
            prev is not None and prev.owner in self._active_owners
        ):
            self.rebuild(self._active_owners)

    def unregister(self, name: str) -> None:
        """移除已登记的角色节拍定义并在当前会话活跃时同步重建"""
        removed = self._entries.pop(name, None)
        if removed is not None and removed.owner in self._active_owners:
            self.rebuild(self._active_owners)

    def active_beats(self) -> tuple[BeatEntry, ...]:
        """按执行顺序返回当前会话已激活的全部节拍登记项"""
        return self._active

    def beat_names(self) -> tuple[str, ...]:
        """按执行顺序返回当前会话已激活的全部节拍名称"""
        return tuple(entry.name for entry in self._active)

    def collect_beat(
        self, view: contract.BaseView, beat: CharacterBeat
    ) -> contract.Changes:
        """使用指定只读视图纯函数式收集全部激活节拍返回的变更，不提交内核"""
        collected: list[contract.Change] = []
        for entry in self._active:
            changes = _check_beat_changes(entry.handler(view, beat), entry.name)
            if changes:
                collected.extend(changes)
        return tuple(collected)

    def run_character_beat(self, beat: CharacterBeat) -> None:
        """按活跃顺序为单个角色收集全部激活节拍变更，并在本轮结束后统一提交契约运行时"""
        entries = self._active
        views = tuple(contract.view(entry.owner) for entry in entries)
        collected: list[contract.Change] = []
        for entry, view in zip(entries, views, strict=True):
            changes = _check_beat_changes(entry.handler(view, beat), entry.name)
            if changes:
                collected.extend(changes)
        if collected:
            contract.submit(tuple(collected))


_REGISTRY = BeatRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_beat = _REGISTRY.register
unregister_beat = _REGISTRY.unregister
active_beats = _REGISTRY.active_beats
beat_names = _REGISTRY.beat_names
collect_beat = _REGISTRY.collect_beat
run_character_beat = _REGISTRY.run_character_beat

__all__ = (
    "BeatEntry",
    "BeatHandler",
    "BeatRegistry",
    "CharacterBeat",
    "active_beats",
    "beat_names",
    "collect_beat",
    "overlap_minutes",
    "register_beat",
    "run_character_beat",
    "unregister_beat",
)
