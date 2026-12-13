"""
角色生命周期钩子登记表（plugins.character_lifecycle_registry）
==========================================================
基础设施插件：维护按当前对局会话重建的角色生命周期钩子处理表，
支持任意非空阶段标识与显式排序位，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from Script.Kernel import contract


@dataclass(frozen=True, slots=True)
class CharacterLifecycleContext:
    """单次角色生命周期阶段转换的不可变上下文"""

    who: str
    payload: object = None

    def __post_init__(self) -> None:
        if not isinstance(self.who, str) or not self.who:
            raise ValueError(f"who must be non-empty str, got {self.who!r}")


type CharacterLifecycleHandler = Callable[
    [contract.BaseView, CharacterLifecycleContext], contract.Changes
]
""" 单个角色生命周期钩子处理函数签名：(view, context) -> tuple[Change, ...] """


@dataclass(frozen=True, slots=True)
class CharacterLifecycleEntry:
    """已登记的单个角色生命周期钩子项"""

    name: str
    phase: str
    owner: str
    handler: CharacterLifecycleHandler
    order: int = 0
    always_on: bool = False


def wrap_step(
    fn: Callable[[CharacterLifecycleContext], object],
) -> CharacterLifecycleHandler:
    """将接收生命周期上下文的步骤包装为忽略只读视图并返回空变更的钩子函数"""
    if not callable(fn):
        raise TypeError(
            f"character-lifecycle step must be callable, got {fn!r}"
        )

    def _run(
        _view: contract.BaseView, context: CharacterLifecycleContext
    ) -> contract.Changes:
        fn(context)
        return ()

    return _run


def _check_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"character-lifecycle {label} must be non-empty str, got {value!r}"
        )
    return value


def _check_context(context: object) -> CharacterLifecycleContext:
    if not isinstance(context, CharacterLifecycleContext):
        raise TypeError(
            f"character-lifecycle context must be CharacterLifecycleContext, got {context!r}"
        )
    return context


def _check_changes(result: object, name: str) -> contract.Changes:
    if not isinstance(result, tuple) or not all(
        contract.is_change(c) for c in result
    ):
        raise TypeError(
            f"character_lifecycle_registry {name!r} must return tuple[Change, ...], got {result!r}"
        )
    return cast(contract.Changes, result)


class CharacterLifecycleRegistry:
    """按会话活跃归属与显式排序位就地重建的角色生命周期钩子登记表"""

    def __init__(self) -> None:
        self._active: dict[str, tuple[CharacterLifecycleEntry, ...]] = {}
        self._defs: dict[str, tuple[int, CharacterLifecycleEntry]] = {}
        self._seq: int = 0
        self._active_owners: tuple[str, ...] = ()
        self._active_run: (
            tuple[dict[str, contract.View], list[contract.Change]] | None
        ) = None

    def rebuild(self, active_owners: tuple[str, ...]) -> None:
        """按排序位、常驻优先、活跃归属顺序与登记顺序就地重建各阶段激活钩子表"""
        deduped = tuple(dict.fromkeys(active_owners))
        self._active_owners = deduped
        owner_rank = {owner: idx for idx, owner in enumerate(deduped)}
        selected: dict[
            str, list[tuple[int, int, int, CharacterLifecycleEntry]]
        ] = {}
        for seq, entry in self._defs.values():
            if entry.always_on:
                rank = -1
            elif entry.owner in owner_rank:
                rank = owner_rank[entry.owner]
            else:
                continue
            selected.setdefault(entry.phase, []).append(
                (entry.order, rank, seq, entry)
            )
        self._active.clear()
        for phase in sorted(selected):
            bucket = selected[phase]
            bucket.sort(key=lambda item: (item[0], item[1], item[2]))
            self._active[phase] = tuple(item[3] for item in bucket)

    def register(
        self,
        name: str,
        handler: CharacterLifecycleHandler,
        *,
        phase: str,
        owner: str | None = None,
        order: int = 0,
        always_on: bool = False,
    ) -> None:
        """登记角色生命周期钩子函数；跨归属重名拒绝，同归属覆盖更新，常驻或归属活跃时立即生效"""
        checked_name = _check_str(name, "hook name")
        checked_phase = _check_str(phase, "phase")
        if not callable(handler):
            raise TypeError(
                f"character-lifecycle handler for {checked_name!r} must be callable, got {handler!r}"
            )
        resolved_owner = _check_str(
            handler.__module__ if owner is None else owner, "owner"
        )
        if type(order) is not int:
            raise TypeError(
                f"character-lifecycle order for {checked_name!r} must be int, got {order!r}"
            )
        if not isinstance(always_on, bool):
            raise TypeError(
                f"character-lifecycle always_on for {checked_name!r} must be bool, got {always_on!r}"
            )
        prev = self._defs.get(checked_name)
        if prev is None:
            self._seq += 1
            seq = self._seq
        elif prev[1].owner != resolved_owner:
            raise ValueError(
                f"character-lifecycle hook {checked_name!r} already registered to "
                f"{prev[1].owner!r}, cannot register to {resolved_owner!r}"
            )
        else:
            seq = prev[0]
        entry = CharacterLifecycleEntry(
            checked_name,
            checked_phase,
            resolved_owner,
            handler,
            order,
            always_on,
        )
        was_always = prev is not None and prev[1].always_on
        self._defs[checked_name] = (seq, entry)
        if always_on or was_always or resolved_owner in self._active_owners:
            self.rebuild(self._active_owners)

    def unregister(self, name: str, *, owner: str | None = None) -> None:
        """移除已登记的角色生命周期钩子并在当前会话受影响时同步重建"""
        checked_name = _check_str(name, "hook name")
        checked_owner = None if owner is None else _check_str(owner, "owner")
        existing = self._defs.get(checked_name)
        if existing is None:
            return
        entry = existing[1]
        if checked_owner is not None and entry.owner != checked_owner:
            return
        self._defs.pop(checked_name, None)
        if entry.always_on or entry.owner in self._active_owners:
            self.rebuild(self._active_owners)

    def active_hooks(
        self, phase: str | None = None
    ) -> tuple[CharacterLifecycleEntry, ...]:
        """按执行顺序返回指定阶段或全部阶段当前会话已激活的角色生命周期钩子项"""
        if phase is None:
            return tuple(
                entry for bucket in self._active.values() for entry in bucket
            )
        return self._active.get(_check_str(phase, "phase"), ())

    def hook_names(self, phase: str | None = None) -> tuple[str, ...]:
        """按执行顺序返回指定阶段或全部阶段当前会话已激活的角色生命周期钩子名称"""
        return tuple(entry.name for entry in self.active_hooks(phase))

    def _collect(
        self,
        entries: tuple[CharacterLifecycleEntry, ...],
        view_for: Callable[[str], contract.BaseView],
        context: CharacterLifecycleContext,
        sink: list[contract.Change],
    ) -> None:
        for entry in entries:
            changes = _check_changes(
                entry.handler(view_for(entry.owner), context), entry.name
            )
            if changes:
                sink.extend(changes)

    def collect_phase(
        self,
        phase: str,
        view: contract.BaseView,
        context: CharacterLifecycleContext,
    ) -> contract.Changes:
        """使用指定只读视图纯函数式收集指定阶段全部激活钩子返回的变更，不提交内核"""
        entries = self._active.get(_check_str(phase, "phase"), ())
        checked_context = _check_context(context)
        collected: list[contract.Change] = []
        self._collect(entries, lambda _o: view, checked_context, collected)
        return tuple(collected)

    def run_phase(self, phase: str, context: CharacterLifecycleContext) -> None:
        """按活跃顺序执行指定阶段全部激活钩子，并在最外层阶段结束后统一提交契约变更"""
        entries = self._active.get(_check_str(phase, "phase"), ())
        checked_context = _check_context(context)
        if not entries:
            return
        active = self._active_run
        if active is None:
            owners = dict.fromkeys(
                e.owner for b in self._active.values() for e in b
            )
            views = {owner: contract.view(owner) for owner in owners}
            collected: list[contract.Change] = []
            self._active_run = (views, collected)
        else:
            views, collected = active
        try:
            self._collect(
                entries,
                lambda o: views[o] if o in views else contract.view(o),
                checked_context,
                collected,
            )
        finally:
            if active is None:
                self._active_run = None
        if active is None and collected:
            contract.submit(tuple(collected))


_REGISTRY = CharacterLifecycleRegistry()
contract.on_activate(_REGISTRY.rebuild)

register_hook = _REGISTRY.register
unregister_hook = _REGISTRY.unregister
active_hooks = _REGISTRY.active_hooks
hook_names = _REGISTRY.hook_names
collect_phase = _REGISTRY.collect_phase
run_phase = _REGISTRY.run_phase

__all__ = (
    "CharacterLifecycleContext",
    "CharacterLifecycleEntry",
    "CharacterLifecycleHandler",
    "CharacterLifecycleRegistry",
    "active_hooks",
    "collect_phase",
    "hook_names",
    "register_hook",
    "run_phase",
    "unregister_hook",
    "wrap_step",
)
