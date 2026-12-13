"""
前提判定登记表（plugins.premise_registry）
==========================================
基础设施插件：维护启动期登记的前提判定处理表，
统一承接旧版前提与玩法插件前提登记，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from Script.Kernel import contract

TARGET_PREFIX = "target:"
""" 交互对象组合器前缀 """

type PremiseHandler = Callable[[contract.BaseView, str], float]
""" 单个前提判定处理函数签名：(view, who) -> float """


@dataclass(frozen=True, slots=True)
class PremiseEntry:
    """已登记的单个前提项"""

    name: str
    owner: str
    handler: PremiseHandler


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError(f"premise name must be non-empty str, got {name!r}")
    return name


def _check_who(who: object) -> str:
    if not isinstance(who, str) or not who:
        raise ValueError(f"who must be non-empty str, got {who!r}")
    return who


def _check_premise_weight(result: object, name: str) -> float:
    if isinstance(result, bool):
        return int(result)
    if isinstance(result, (int, float)):
        return result
    raise TypeError(
        f"premise_registry {name!r} must return int | float | bool, got {result!r}"
    )


def _handler_label(handler: object) -> str:
    mod = getattr(handler, "__module__", type(handler).__module__)
    qual = getattr(handler, "__qualname__", type(handler).__qualname__)
    return f"{mod}.{qual}"


class PremiseRegistry:
    """启动期登记的前提判定表"""

    def __init__(self) -> None:
        self._active: dict[str, PremiseEntry] = {}
        self._listeners: list[
            tuple[Callable[[], None], Callable[[PremiseEntry], None] | None]
        ] = []

    def _notify_change(self) -> None:
        for fn, _on_put in tuple(self._listeners):
            fn()

    def _notify_put(self, entry: PremiseEntry) -> None:
        for fn, on_put in tuple(self._listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def on_change(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[PremiseEntry], None] | None = None,
    ) -> None:
        """登记变更同步回调（去重），先立即调用一次并在后续变更时通知"""
        if not callable(fn):
            raise TypeError(f"change listener must be callable, got {fn!r}")
        if on_put is not None and not callable(on_put):
            raise TypeError(f"put listener must be callable, got {on_put!r}")
        for idx, (existing_fn, _existing_put) in enumerate(self._listeners):
            if existing_fn == fn:
                self._listeners[idx] = (fn, on_put)
                break
        else:
            self._listeners.append((fn, on_put))
        fn()

    def register(
        self,
        name: str,
        handler: PremiseHandler,
        *,
        owner: str | None = None,
    ) -> None:
        """登记前提判定处理函数；同名重复登记抛 ValueError"""
        checked_name = _check_name(name)
        if not callable(handler):
            raise TypeError(
                f"premise handler for {checked_name!r} must be callable, got {handler!r}"
            )
        resolved_owner = handler.__module__ if owner is None else owner
        if not isinstance(resolved_owner, str) or not resolved_owner:
            raise ValueError(
                f"premise owner must be non-empty str, got {resolved_owner!r}"
            )
        existing = self._active.get(checked_name)
        if existing is not None:
            raise ValueError(
                f"前提id {checked_name} 已注册给 {_handler_label(existing.handler)}，"
                f"不能再注册给 {_handler_label(handler)}"
            )
        entry = PremiseEntry(
            name=checked_name,
            owner=resolved_owner,
            handler=handler,
        )
        self._active[checked_name] = entry
        self._notify_put(entry)

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        """移除已登记的前提"""
        existing = self._active.get(name)
        if existing is None:
            return
        if owner is not None and existing.owner != owner:
            return
        self._active.pop(name, None)
        self._notify_change()

    def get(self, name: str) -> PremiseEntry | None:
        """按前提名查询已登记的前提项"""
        return self._active.get(name)

    def has(self, name: str) -> bool:
        """判断指定前提名是否已登记"""
        return name in self._active

    def active_premises(self) -> tuple[PremiseEntry, ...]:
        """按登记顺序返回全部已登记的前提项"""
        return tuple(self._active.values())

    def premise_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记的前提名称"""
        return tuple(self._active)

    def collect_premise(
        self, name: str, view: contract.BaseView, who: str
    ) -> float:
        """使用指定只读视图纯函数式求值单条前提"""
        checked_who = _check_who(who)
        entry = self._active.get(name)
        if entry is None:
            raise KeyError(name)
        return _check_premise_weight(
            entry.handler(view, checked_who), entry.name
        )

    def eval_premise(self, name: str, who: str) -> float:
        """获取归属只读视图并求值单条前提"""
        checked_who = _check_who(who)
        entry = self._active.get(name)
        if entry is None:
            raise KeyError(name)
        view = contract.view(entry.owner)
        return _check_premise_weight(
            entry.handler(view, checked_who), entry.name
        )


_REGISTRY = PremiseRegistry()

register_premise = _REGISTRY.register
unregister_premise = _REGISTRY.unregister
get_premise = _REGISTRY.get
has_premise = _REGISTRY.has
active_premises = _REGISTRY.active_premises
premise_names = _REGISTRY.premise_names
collect_premise = _REGISTRY.collect_premise
eval_premise = _REGISTRY.eval_premise
on_change = _REGISTRY.on_change

__all__ = (
    "PremiseEntry",
    "PremiseHandler",
    "PremiseRegistry",
    "TARGET_PREFIX",
    "active_premises",
    "collect_premise",
    "eval_premise",
    "get_premise",
    "has_premise",
    "on_change",
    "premise_names",
    "register_premise",
    "unregister_premise",
)
