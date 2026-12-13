"""
前提判定登记表（plugins.premise_registry）
==========================================
基础设施插件：维护按当前对局会话重建的前提判定处理表，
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
    always_on: bool = False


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
    """按会话活跃归属顺序就地重建的前提判定登记表"""

    def __init__(self) -> None:
        self._active: dict[str, PremiseEntry] = {}
        self._always_on: dict[str, PremiseEntry] = {}
        self._by_owner: dict[str, dict[str, PremiseEntry]] = {}
        self._owners: dict[str, str] = {}
        self._active_owners: tuple[str, ...] = ()
        self._active_owner_set: frozenset[str] = frozenset()
        self._listeners: list[
            tuple[Callable[[], None], Callable[[PremiseEntry], None] | None]
        ] = []

    def _notify_rebuild(self) -> None:
        for fn, _on_put in tuple(self._listeners):
            fn()

    def _notify_put(self, entry: PremiseEntry) -> None:
        for fn, on_put in tuple(self._listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def on_rebuild(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[PremiseEntry], None] | None = None,
    ) -> None:
        """登记重建同步回调（去重），先立即调用一次并在后续每次活跃表变更时通知"""
        if not callable(fn):
            raise TypeError(f"rebuild listener must be callable, got {fn!r}")
        if on_put is not None and not callable(on_put):
            raise TypeError(f"put listener must be callable, got {on_put!r}")
        for idx, (existing_fn, _existing_put) in enumerate(self._listeners):
            if existing_fn == fn:
                self._listeners[idx] = (fn, on_put)
                break
        else:
            self._listeners.append((fn, on_put))
        fn()

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按常驻基线与当前会话活跃归属顺序就地重建激活前提表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        self._active_owner_set = frozenset(deduped)
        self._active.clear()
        self._active.update(self._always_on)
        for owner in deduped:
            bucket = self._by_owner.get(owner)
            if bucket is not None:
                self._active.update(bucket)
        self._notify_rebuild()

    def register(
        self,
        name: str,
        handler: PremiseHandler,
        *,
        owner: str | None = None,
        always_on: bool = False,
    ) -> None:
        """登记前提判定处理函数；同名重复登记抛 ValueError，常驻或归属活跃时立即生效"""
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
        if not isinstance(always_on, bool):
            raise TypeError(
                f"premise always_on for {checked_name!r} must be bool, got {always_on!r}"
            )
        existing = self._always_on.get(checked_name)
        if existing is None:
            existing_owner = self._owners.get(checked_name)
            if existing_owner is not None:
                existing = self._by_owner[existing_owner].get(checked_name)
        if existing is not None:
            raise ValueError(
                f"前提id {checked_name} 已注册给 {_handler_label(existing.handler)}，"
                f"不能再注册给 {_handler_label(handler)}"
            )
        entry = PremiseEntry(
            name=checked_name,
            owner=resolved_owner,
            handler=handler,
            always_on=always_on,
        )
        if always_on:
            self._always_on[checked_name] = entry
            self._active[checked_name] = entry
            self._notify_put(entry)
            return
        self._owners[checked_name] = resolved_owner
        self._by_owner.setdefault(resolved_owner, {})[checked_name] = entry
        if resolved_owner in self._active_owner_set:
            self.rebuild(self._active_owners)

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        """移除已登记的前提并在当前会话受影响时同步重建"""
        changed = False
        if owner is None:
            if self._always_on.pop(name, None) is not None:
                changed = True
            registered_owner = self._owners.pop(name, None)
            if registered_owner is not None:
                bucket = self._by_owner.get(registered_owner)
                if bucket is not None:
                    bucket.pop(name, None)
                    if not bucket:
                        self._by_owner.pop(registered_owner, None)
                if registered_owner in self._active_owner_set:
                    changed = True
        else:
            always = self._always_on.get(name)
            if always is not None and always.owner == owner:
                self._always_on.pop(name, None)
                changed = True
            if self._owners.get(name) == owner:
                self._owners.pop(name, None)
                bucket = self._by_owner.get(owner)
                if bucket is not None:
                    bucket.pop(name, None)
                    if not bucket:
                        self._by_owner.pop(owner, None)
                if owner in self._active_owner_set:
                    changed = True
        if changed:
            self.rebuild(self._active_owners)

    def get(self, name: str) -> PremiseEntry | None:
        """按前提名查询当前会话已激活的前提登记项"""
        return self._active.get(name)

    def has(self, name: str) -> bool:
        """判断指定前提名在当前会话是否已激活"""
        return name in self._active

    def active_premises(self) -> tuple[PremiseEntry, ...]:
        """按激活顺序返回当前会话全部已激活的前提登记项"""
        return tuple(self._active.values())

    def premise_names(self) -> tuple[str, ...]:
        """按激活顺序返回当前会话全部已激活的前提名称"""
        return tuple(self._active)

    def active_owners(self) -> tuple[str, ...]:
        """返回当前会话全部活跃归属标识"""
        return self._active_owners

    def is_owner_active(self, owner: str) -> bool:
        """判断指定归属标识在当前会话是否活跃"""
        return owner in self._active_owner_set

    def collect_premise(
        self, name: str, view: contract.BaseView, who: str
    ) -> float:
        """使用指定只读视图纯函数式求值单条激活前提"""
        checked_who = _check_who(who)
        entry = self._active.get(name)
        if entry is None:
            raise KeyError(name)
        return _check_premise_weight(
            entry.handler(view, checked_who), entry.name
        )

    def eval_premise(self, name: str, who: str) -> float:
        """获取归属只读视图并求值单条激活前提"""
        checked_who = _check_who(who)
        entry = self._active.get(name)
        if entry is None:
            raise KeyError(name)
        view = contract.view(entry.owner)
        return _check_premise_weight(
            entry.handler(view, checked_who), entry.name
        )


_REGISTRY = PremiseRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_premise = _REGISTRY.register
unregister_premise = _REGISTRY.unregister
get_premise = _REGISTRY.get
has_premise = _REGISTRY.has
active_premises = _REGISTRY.active_premises
premise_names = _REGISTRY.premise_names
active_owners = _REGISTRY.active_owners
is_owner_active = _REGISTRY.is_owner_active
collect_premise = _REGISTRY.collect_premise
eval_premise = _REGISTRY.eval_premise
on_rebuild = _REGISTRY.on_rebuild
rebuild_premises = _REGISTRY.rebuild

__all__ = (
    "PremiseEntry",
    "PremiseHandler",
    "PremiseRegistry",
    "TARGET_PREFIX",
    "active_owners",
    "active_premises",
    "collect_premise",
    "eval_premise",
    "get_premise",
    "has_premise",
    "is_owner_active",
    "on_rebuild",
    "premise_names",
    "rebuild_premises",
    "register_premise",
    "unregister_premise",
)
