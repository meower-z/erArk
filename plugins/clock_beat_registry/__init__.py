"""
角色时间流逝节拍登记表（plugins.clock_beat_registry）
==================================================
基础设施插件：维护启动期登记的角色时间流逝节拍处理表，
统一承接常规时间推进与时停名义结算，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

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


type BeatHandler = Callable[[contract.WriteHandle, CharacterBeat], None]


@dataclass(frozen=True, slots=True)
class BeatEntry:
    """已登记的单个角色时间流逝节拍项"""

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


class BeatRegistry:
    """按阶段与登记顺序排列的角色时间流逝节拍登记表"""

    def __init__(self) -> None:
        self._active: tuple[BeatEntry, ...] = ()
        self._entries: dict[str, tuple[int, BeatEntry]] = {}
        self._seq: int = 0

    def _refresh(self) -> None:
        ordered = sorted(
            self._entries.values(), key=lambda item: (item[1].phase, item[0])
        )
        self._active = tuple(entry for _seq, entry in ordered)

    def register(
        self,
        name: str,
        handler: BeatHandler,
        *,
        owner: str | None = None,
        phase: int = 0,
    ) -> None:
        """登记角色时间流逝节拍处理函数"""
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
        if prev is not None and prev[1].owner == resolved_owner:
            seq = prev[0]
        else:
            self._seq += 1
            seq = self._seq
        self._entries[name] = (
            seq,
            BeatEntry(name, resolved_owner, handler, phase),
        )
        self._refresh()

    def unregister(self, name: str) -> None:
        """移除已登记的角色节拍定义"""
        if self._entries.pop(name, None) is not None:
            self._refresh()

    def active_beats(self) -> tuple[BeatEntry, ...]:
        """按执行顺序返回全部已登记的节拍项"""
        return self._active

    def beat_names(self) -> tuple[str, ...]:
        """按执行顺序返回全部已登记的节拍名称"""
        return tuple(entry.name for entry in self._active)

    def run_character_beat(
        self, handle: contract.WriteHandle, beat: CharacterBeat
    ) -> None:
        for entry in self._active:
            entry.handler(handle.for_plugin(entry.owner), beat)

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的节拍登记项"""
        for entry in self.active_beats():
            if stale(entry.owner):
                self.unregister(entry.name)


_REGISTRY = BeatRegistry()

register_beat = _REGISTRY.register
unregister_beat = _REGISTRY.unregister
active_beats = _REGISTRY.active_beats
beat_names = _REGISTRY.beat_names
run_character_beat = _REGISTRY.run_character_beat
discard_owners = _REGISTRY.discard_owners

__all__ = (
    "BeatEntry",
    "BeatHandler",
    "BeatRegistry",
    "CharacterBeat",
    "active_beats",
    "beat_names",
    "discard_owners",
    "overlap_minutes",
    "register_beat",
    "run_character_beat",
    "unregister_beat",
)
