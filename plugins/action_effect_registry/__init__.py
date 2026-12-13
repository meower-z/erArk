"""
行动结算效果登记表（plugins.action_effect_registry）
==================================================
基础设施插件：维护按当前对局会话重建的行动结算效果处理表，
统一承接旧版行为结算效果与玩法插件效果登记，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from Script.Kernel import contract

type EffectId = int | str
""" 行动结算效果标识：兼容旧版整数编号与插件命名空间字符串 """


@dataclass(frozen=True, slots=True)
class ActionEffectContext:
    """单次行动结算效果执行的不可变上下文"""

    who: str
    add_time: int = 0
    target: str | None = None
    payload: object = None

    def __post_init__(self) -> None:
        if not isinstance(self.who, str) or not self.who:
            raise ValueError(f"who must be non-empty str, got {self.who!r}")
        if type(self.add_time) is not int or self.add_time < 0:
            raise ValueError(
                f"add_time must be non-negative int, got {self.add_time!r}"
            )
        if self.target is not None and (
            not isinstance(self.target, str) or not self.target
        ):
            raise ValueError(
                f"target must be None or non-empty str, got {self.target!r}"
            )


type EffectHandler = Callable[
    [contract.BaseView, ActionEffectContext], contract.Changes
]
""" 单个行动结算效果处理函数签名：(view, context) -> tuple[Change, ...] """


@dataclass(frozen=True, slots=True)
class EffectEntry:
    """已登记的单个行动结算效果项"""

    effect_id: EffectId
    owner: str
    handler: EffectHandler
    always_on: bool = False


def _check_effect_id(effect_id: object) -> EffectId:
    if type(effect_id) is int:
        return effect_id
    if isinstance(effect_id, str) and effect_id:
        return effect_id
    raise ValueError(
        f"effect_id must be int or non-empty str, got {effect_id!r}"
    )


def _check_effect_changes(
    result: object, effect_id: EffectId
) -> contract.Changes:
    if not isinstance(result, tuple) or not all(
        contract.is_change(c) for c in result
    ):
        raise TypeError(
            f"action_effect_registry {effect_id!r} must return tuple[Change, ...], got {result!r}"
        )
    return cast(contract.Changes, result)


class ActionEffectRegistry:
    """按会话活跃归属顺序就地重建的行动结算效果登记表"""

    def __init__(self) -> None:
        self._active: dict[EffectId, EffectEntry] = {}
        self._always_on: dict[EffectId, EffectEntry] = {}
        self._by_owner: dict[str, dict[EffectId, EffectEntry]] = {}
        self._active_owners: tuple[str, ...] = ()
        self._listeners: list[
            tuple[Callable[[], None], Callable[[EffectEntry], None] | None]
        ] = []

    def _notify_rebuild(self) -> None:
        for fn, _on_put in tuple(self._listeners):
            fn()

    def _notify_put(self, entry: EffectEntry) -> None:
        for fn, on_put in tuple(self._listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def on_rebuild(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[EffectEntry], None] | None = None,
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
        """按常驻基线与当前会话活跃归属顺序就地重建激活效果表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        self._active.clear()
        self._active.update(self._always_on)
        for owner in deduped:
            bucket = self._by_owner.get(owner)
            if bucket is not None:
                self._active.update(bucket)
        self._notify_rebuild()

    def _is_overridden_by_active_owner(self, effect_id: EffectId) -> bool:
        for owner in self._active_owners:
            bucket = self._by_owner.get(owner)
            if bucket is not None and effect_id in bucket:
                return True
        return False

    def register(
        self,
        effect_id: EffectId,
        handler: EffectHandler,
        *,
        owner: str | None = None,
        always_on: bool = False,
    ) -> None:
        """登记行动结算效果处理函数；常驻或归属处于当前会话活跃列表时立即生效"""
        checked_id = _check_effect_id(effect_id)
        if not callable(handler):
            raise TypeError(
                f"effect handler for {checked_id!r} must be callable, got {handler!r}"
            )
        resolved_owner = handler.__module__ if owner is None else owner
        if not isinstance(resolved_owner, str) or not resolved_owner:
            raise ValueError(
                f"effect owner must be non-empty str, got {resolved_owner!r}"
            )
        if not isinstance(always_on, bool):
            raise TypeError(
                f"effect always_on for {checked_id!r} must be bool, got {always_on!r}"
            )
        entry = EffectEntry(
            effect_id=checked_id,
            owner=resolved_owner,
            handler=handler,
            always_on=always_on,
        )
        if always_on:
            removed_scoped = False
            bucket = self._by_owner.get(resolved_owner)
            if bucket is not None and bucket.pop(checked_id, None) is not None:
                removed_scoped = True
                if not bucket:
                    self._by_owner.pop(resolved_owner, None)
            self._always_on[checked_id] = entry
            if removed_scoped and resolved_owner in self._active_owners:
                self.rebuild(self._active_owners)
                return
            if not self._is_overridden_by_active_owner(checked_id):
                self._active[checked_id] = entry
                self._notify_put(entry)
            return
        removed_always = False
        prev_always = self._always_on.get(checked_id)
        if prev_always is not None and prev_always.owner == resolved_owner:
            self._always_on.pop(checked_id, None)
            removed_always = True
        self._by_owner.setdefault(resolved_owner, {})[checked_id] = entry
        if removed_always or resolved_owner in self._active_owners:
            self.rebuild(self._active_owners)

    def unregister(
        self, effect_id: EffectId, *, owner: str | None = None
    ) -> None:
        """移除已登记的行动效果并在当前会话受影响时同步重建"""
        changed = False
        if owner is None:
            if self._always_on.pop(effect_id, None) is not None:
                changed = True
            for own, bucket in list(self._by_owner.items()):
                if bucket.pop(effect_id, None) is not None:
                    if not bucket:
                        self._by_owner.pop(own, None)
                    if own in self._active_owners:
                        changed = True
        else:
            bucket = self._by_owner.get(owner)
            if bucket is not None and bucket.pop(effect_id, None) is not None:
                if not bucket:
                    self._by_owner.pop(owner, None)
                if owner in self._active_owners:
                    changed = True
            always = self._always_on.get(effect_id)
            if always is not None and always.owner == owner:
                self._always_on.pop(effect_id, None)
                changed = True
        if changed:
            self.rebuild(self._active_owners)

    def get(self, effect_id: EffectId) -> EffectEntry | None:
        """按效果标识查询当前会话已激活的效果登记项"""
        return self._active.get(effect_id)

    def has(self, effect_id: EffectId) -> bool:
        """判断指定效果标识在当前会话是否已激活"""
        return effect_id in self._active

    def active_effects(self) -> tuple[EffectEntry, ...]:
        """按激活顺序返回当前会话全部已激活的效果登记项"""
        return tuple(self._active.values())

    def effect_ids(self) -> tuple[EffectId, ...]:
        """按激活顺序返回当前会话全部已激活的效果标识"""
        return tuple(self._active)

    def collect_effect(
        self,
        effect_id: EffectId,
        view: contract.BaseView,
        context: ActionEffectContext,
    ) -> contract.Changes:
        """使用指定只读视图纯函数式收集单条激活效果返回的变更，不提交内核"""
        entry = self._active.get(effect_id)
        if entry is None:
            raise KeyError(effect_id)
        return _check_effect_changes(
            entry.handler(view, context), entry.effect_id
        )

    def run_effect(
        self, effect_id: EffectId, context: ActionEffectContext
    ) -> None:
        """执行单条激活效果并向契约运行时提交变更"""
        entry = self._active.get(effect_id)
        if entry is None:
            raise KeyError(effect_id)
        view = contract.view(entry.owner)
        changes = _check_effect_changes(
            entry.handler(view, context), entry.effect_id
        )
        if changes:
            contract.submit(changes)


_REGISTRY = ActionEffectRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_effect = _REGISTRY.register
unregister_effect = _REGISTRY.unregister
get_effect = _REGISTRY.get
has_effect = _REGISTRY.has
active_effects = _REGISTRY.active_effects
effect_ids = _REGISTRY.effect_ids
collect_effect = _REGISTRY.collect_effect
run_effect = _REGISTRY.run_effect
on_rebuild = _REGISTRY.on_rebuild

__all__ = (
    "ActionEffectContext",
    "ActionEffectRegistry",
    "EffectEntry",
    "EffectHandler",
    "EffectId",
    "active_effects",
    "collect_effect",
    "effect_ids",
    "get_effect",
    "has_effect",
    "on_rebuild",
    "register_effect",
    "run_effect",
    "unregister_effect",
)
