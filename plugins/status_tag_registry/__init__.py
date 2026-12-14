"""
角色状态标识登记表（plugins.status_tag_registry）
================================================
基础设施插件：维护启动期登记的角色状态标识贡献表，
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


@dataclass(frozen=True, slots=True)
class StatusTagContext:
    """单次角色状态标识收集的不可变上下文"""

    who: str
    is_player: bool = False
    action_start: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.who, str) or not self.who:
            raise ValueError(f"who must be non-empty str, got {self.who!r}")
        if type(self.is_player) is not bool:
            raise TypeError(f"is_player must be bool, got {self.is_player!r}")
        if self.action_start is not None:
            if type(self.action_start) is not int:
                raise TypeError(
                    f"action_start must be int | None, got {self.action_start!r}"
                )
            if self.action_start < 0:
                raise ValueError(
                    f"action_start must be non-negative int, got {self.action_start!r}"
                )


type StatusTagHandler = Callable[
    [contract.ReadView, StatusTagContext], StatusTag | None
]
""" 单个角色状态标识贡献函数签名：(view, context) -> StatusTag | None """


@dataclass(frozen=True, slots=True)
class StatusTagEntry:
    """单个角色状态标识登记项"""

    name: str
    owner: str
    handler: StatusTagHandler
    order: int = 0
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


def _check_context(context: object) -> StatusTagContext:
    if not isinstance(context, StatusTagContext):
        raise TypeError(
            f"status tag context must be StatusTagContext, got {context!r}"
        )
    return context


def _check_status_tag(result: object, name: str) -> StatusTag | None:
    if result is None:
        return None
    if not isinstance(result, StatusTag):
        raise TypeError(
            f"status_tag_registry {name!r} must return StatusTag | None, got {result!r}"
        )
    return result


class StatusTagRegistry:
    """按显式排序位与登记顺序排列的角色状态标识登记表"""

    def __init__(self) -> None:
        self._active: tuple[StatusTagEntry, ...] = ()
        self._defs: dict[str, tuple[int, StatusTagEntry]] = {}
        self._seq: int = 0

    def _refresh(self) -> None:
        ordered = sorted(
            self._defs.values(), key=lambda item: (item[1].order, item[0])
        )
        self._active = tuple(entry for _seq, entry in ordered)

    def register(
        self,
        name: str,
        handler: StatusTagHandler,
        *,
        owner: str | None = None,
        order: int = 0,
        display_group: str | None = None,
    ) -> None:
        """登记角色状态标识贡献函数"""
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
            display_group=checked_group,
        )
        self._defs[name] = (seq, entry)
        self._refresh()

    def unregister(self, name: str) -> None:
        """移除已登记的状态标识贡献函数"""
        if self._defs.pop(name, None) is not None:
            self._refresh()

    def active_tags(self) -> tuple[StatusTagEntry, ...]:
        """按展示顺序返回全部已登记的状态标识项"""
        return self._active

    def tag_names(self) -> tuple[str, ...]:
        """按展示顺序返回全部已登记的状态标识名称"""
        return tuple(entry.name for entry in self._active)

    def collect_tags(
        self,
        view: contract.ReadView,
        context: StatusTagContext,
        *,
        hidden_groups: Collection[str] | None = None,
    ) -> list[StatusTag]:
        """使用指定只读视图与角色上下文纯函数式收集单个角色的全部可见状态标识"""
        checked_context = _check_context(context)
        hidden = _check_hidden_groups(hidden_groups)
        collected: list[StatusTag] = []
        views: dict[str, contract.ReadView] = {}
        for entry in self._active:
            if hidden and entry.display_group in hidden:
                continue
            if entry.owner not in views:
                views[entry.owner] = view.read_for_plugin(entry.owner)
            tag = _check_status_tag(
                entry.handler(views[entry.owner], checked_context), entry.name
            )
            if tag is not None:
                collected.append(tag)
        return collected

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的状态标签登记项"""
        for entry in self.active_tags():
            if stale(entry.owner):
                self.unregister(entry.name)


_REGISTRY = StatusTagRegistry()

register_tag = _REGISTRY.register
unregister_tag = _REGISTRY.unregister
active_tags = _REGISTRY.active_tags
tag_names = _REGISTRY.tag_names
collect_tags = _REGISTRY.collect_tags
discard_owners = _REGISTRY.discard_owners

__all__ = (
    "StatusTag",
    "StatusTagContext",
    "StatusTagEntry",
    "StatusTagHandler",
    "StatusTagRegistry",
    "active_tags",
    "collect_tags",
    "discard_owners",
    "register_tag",
    "tag_names",
    "unregister_tag",
)
