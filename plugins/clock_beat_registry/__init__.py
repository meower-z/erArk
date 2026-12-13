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
    """按会话活跃归属顺序就地重建的角色时间流逝节拍登记表"""

    def __init__(self) -> None:
        self._active: list[BeatEntry] = []
        self._by_owner: dict[str, dict[str, BeatHandler]] = {}
        self._owners: dict[str, str] = {}
        self._active_owners: tuple[str, ...] = ()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按当前会话活跃归属顺序就地重建激活节拍表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        self._active.clear()
        for owner in deduped:
            bucket = self._by_owner.get(owner)
            if bucket is None:
                continue
            for name, handler in bucket.items():
                self._active.append(BeatEntry(name, owner, handler))

    def register(
        self,
        name: str,
        handler: BeatHandler,
        *,
        owner: str | None = None,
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
        prev = self._owners.get(name)
        if prev is not None and prev != resolved_owner:
            old_bucket = self._by_owner.get(prev)
            if old_bucket is not None:
                old_bucket.pop(name, None)
        self._owners[name] = resolved_owner
        self._by_owner.setdefault(resolved_owner, {})[name] = handler
        if resolved_owner in self._active_owners or (
            prev is not None and prev in self._active_owners
        ):
            self.rebuild(self._active_owners)

    def unregister(self, name: str) -> None:
        """移除已登记的角色节拍定义并在当前会话活跃时同步重建"""
        owner = self._owners.pop(name, None)
        if owner is None:
            return
        bucket = self._by_owner.get(owner)
        if bucket is not None:
            bucket.pop(name, None)
            if not bucket:
                self._by_owner.pop(owner, None)
        if owner in self._active_owners:
            self.rebuild(self._active_owners)

    def active_beats(self) -> tuple[BeatEntry, ...]:
        """按执行顺序返回当前会话已激活的全部节拍登记项"""
        return tuple(self._active)

    def beat_names(self) -> tuple[str, ...]:
        """按执行顺序返回当前会话已激活的全部节拍名称"""
        return tuple(entry.name for entry in self._active)

    def collect_beat(
        self, view: contract.BaseView, beat: CharacterBeat
    ) -> contract.Changes:
        """使用指定只读视图纯函数式收集全部激活节拍返回的变更，不提交内核"""
        collected: list[contract.Change] = []
        for entry in tuple(self._active):
            changes = _check_beat_changes(entry.handler(view, beat), entry.name)
            if changes:
                collected.extend(changes)
        return tuple(collected)

    def run_character_beat(self, beat: CharacterBeat) -> None:
        """按活跃顺序为单个角色收集全部激活节拍变更，并在本轮结束后统一提交契约运行时"""
        entries = tuple(self._active)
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
