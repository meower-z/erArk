"""
角色状态标识登记表（plugins.status_tag_registry）
================================================
基础设施插件：维护按当前对局会话重建的角色状态标识贡献表，
供旧版状态栏与玩法插件以统一契约贡献角色头部状态标识，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass

from Script.Kernel import contract


@dataclass(frozen=True, slots=True)
class StatusTag:
    """
    角色信息头部的单条状态标识数据。
    属性 text 为显示文本，style 为绘制样式名，tooltip 为悬停提示文本。
    默认值分别为空字符串、"standard" 与空字符串。
    """

    text: str = ""
    style: str = "standard"
    tooltip: str = ""


type StatusTagHandler = Callable[[contract.BaseView, str], StatusTag | None]
""" 单个角色状态标识贡献函数签名：(view, who) -> StatusTag | None """


@dataclass(frozen=True, slots=True)
class StatusTagEntry:
    """单个角色状态标识登记项"""

    name: str
    owner: str
    handler: StatusTagHandler
    order: int = 0
    always_on: bool = False
    display_group: str | None = None


_EMPTY_GROUPS: frozenset[str] = frozenset()


def _check_display_group(group: object, name: str) -> str | None:
    if group is None:
        return None
    if not isinstance(group, str):
        raise TypeError(
            f"status tag display_group for {name!r} must be str | None, got {group!r}"
        )
    if not group:
        raise ValueError(
            f"status tag display_group for {name!r} must be non-empty str, got {group!r}"
        )
    return group


def _check_hidden_groups(hidden_groups: object) -> frozenset[str]:
    if hidden_groups is None:
        return _EMPTY_GROUPS
    if isinstance(hidden_groups, str | bytes) or not isinstance(
        hidden_groups, Collection
    ):
        raise TypeError(
            f"hidden_groups must be Collection[str] | None, got {hidden_groups!r}"
        )
    if not hidden_groups:
        return _EMPTY_GROUPS
    checked: set[str] = set()
    for group in hidden_groups:
        if not isinstance(group, str):
            raise TypeError(f"hidden_groups entries must be str, got {group!r}")
        if not group:
            raise ValueError(
                f"hidden_groups entries must be non-empty str, got {group!r}"
            )
        checked.add(group)
    return frozenset(checked)


def _check_who(who: object) -> str:
    if not isinstance(who, str) or not who:
        raise ValueError(f"who must be non-empty str, got {who!r}")
    return who


def _check_status_tag(result: object, name: str) -> StatusTag | None:
    if result is None:
        return None
    if not isinstance(result, StatusTag):
        raise TypeError(
            f"status_tag_registry {name!r} must return StatusTag | None, got {result!r}"
        )
    return result


class StatusTagRegistry:
    """按会话活跃归属与显式排序位就地重建的角色状态标识登记表"""

    def __init__(self) -> None:
        self._active: list[StatusTagEntry] = []
        self._defs: dict[str, tuple[int, StatusTagEntry]] = {}
        self._seq: int = 0
        self._active_owners: tuple[str, ...] = ()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按排序位、活跃归属顺序与登记顺序就地重建激活状态标识表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        owner_rank = {owner: idx for idx, owner in enumerate(deduped)}
        selected: list[tuple[int, int, int, StatusTagEntry]] = []
        for seq, entry in self._defs.values():
            if entry.always_on:
                rank = -1
            elif entry.owner in owner_rank:
                rank = owner_rank[entry.owner]
            else:
                continue
            selected.append((entry.order, rank, seq, entry))
        selected.sort(key=lambda item: (item[0], item[1], item[2]))
        self._active.clear()
        self._active.extend(item[3] for item in selected)

    def register(
        self,
        name: str,
        handler: StatusTagHandler,
        *,
        owner: str | None = None,
        order: int = 0,
        always_on: bool = False,
        display_group: str | None = None,
    ) -> None:
        """登记角色状态标识贡献函数；常驻或归属处于当前会话活跃列表时立即生效"""
        if not isinstance(name, str) or not name:
            raise ValueError(
                f"status tag name must be non-empty str, got {name!r}"
            )
        if not callable(handler):
            raise TypeError(
                f"status tag handler for {name!r} must be callable, got {handler!r}"
            )
        resolved_owner = handler.__module__ if owner is None else owner
        if not isinstance(resolved_owner, str) or not resolved_owner:
            raise ValueError(
                f"status tag owner must be non-empty str, got {resolved_owner!r}"
            )
        if type(order) is not int:
            raise TypeError(
                f"status tag order for {name!r} must be int, got {order!r}"
            )
        if not isinstance(always_on, bool):
            raise TypeError(
                f"status tag always_on for {name!r} must be bool, got {always_on!r}"
            )
        checked_group = _check_display_group(display_group, name)
        prev = self._defs.get(name)
        if prev is not None and prev[1].owner == resolved_owner:
            seq = prev[0]
        else:
            self._seq += 1
            seq = self._seq
        entry = StatusTagEntry(
            name=name,
            owner=resolved_owner,
            handler=handler,
            order=order,
            always_on=always_on,
            display_group=checked_group,
        )
        was_active = prev is not None and (
            prev[1].always_on or prev[1].owner in self._active_owners
        )
        self._defs[name] = (seq, entry)
        if always_on or resolved_owner in self._active_owners or was_active:
            self.rebuild(self._active_owners)

    def unregister(self, name: str) -> None:
        """移除已登记的状态标识贡献函数并在当前会话活跃时同步重建"""
        removed = self._defs.pop(name, None)
        if removed is None:
            return
        entry = removed[1]
        if entry.always_on or entry.owner in self._active_owners:
            self.rebuild(self._active_owners)

    def active_tags(self) -> tuple[StatusTagEntry, ...]:
        """按展示顺序返回当前会话已激活的全部状态标识登记项"""
        return tuple(self._active)

    def tag_names(self) -> tuple[str, ...]:
        """按展示顺序返回当前会话已激活的全部状态标识名称"""
        return tuple(entry.name for entry in self._active)

    def collect_tags(
        self,
        view: contract.BaseView,
        who: str,
        *,
        hidden_groups: Collection[str] | None = None,
    ) -> list[StatusTag]:
        """使用指定只读视图纯函数式收集单个角色的全部可见激活状态标识"""
        checked_who = _check_who(who)
        hidden = _check_hidden_groups(hidden_groups)
        collected: list[StatusTag] = []
        for entry in tuple(self._active):
            if hidden and entry.display_group in hidden:
                continue
            tag = _check_status_tag(
                entry.handler(view, checked_who), entry.name
            )
            if tag is not None:
                collected.append(tag)
        return collected

    def status_tags(
        self,
        who: str,
        *,
        hidden_groups: Collection[str] | None = None,
    ) -> list[StatusTag]:
        """按活跃展示顺序为单个角色依次求值全部可见激活状态标识"""
        checked_who = _check_who(who)
        hidden = _check_hidden_groups(hidden_groups)
        collected: list[StatusTag] = []
        for entry in tuple(self._active):
            if hidden and entry.display_group in hidden:
                continue
            view = contract.view(entry.owner)
            tag = _check_status_tag(
                entry.handler(view, checked_who), entry.name
            )
            if tag is not None:
                collected.append(tag)
        return collected


_REGISTRY = StatusTagRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_tag = _REGISTRY.register
unregister_tag = _REGISTRY.unregister
active_tags = _REGISTRY.active_tags
tag_names = _REGISTRY.tag_names
collect_tags = _REGISTRY.collect_tags
status_tags = _REGISTRY.status_tags

__all__ = (
    "StatusTag",
    "StatusTagEntry",
    "StatusTagHandler",
    "StatusTagRegistry",
    "active_tags",
    "collect_tags",
    "register_tag",
    "status_tags",
    "tag_names",
    "unregister_tag",
)
