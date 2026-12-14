"""
指令处理登记表核心实现（plugins.instruct_registry._registry）
===========================================================
维护启动期登记的指令处理表与行动开始阶段钩子表，
提供归属校验、变更同步通知与作用域化派发。
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from plugins.instruct_registry._models import (
    InstructContext,
    InstructEntry,
    InstructHandler,
    InstructResult,
    InstructStartContext,
    StartPartEntry,
    StartPartHandler,
    build_instruct_entry,
    build_start_part_entry,
    check_context,
    check_optional_non_empty_str,
    check_result,
    check_start_context,
)
from Script.Kernel import contract


class InstructRegistry:
    """启动期登记的指令处理与行动开始阶段钩子表"""

    def __init__(self) -> None:
        self._active: dict[str, InstructEntry] = {}
        self._listeners: list[
            tuple[Callable[[], None], Callable[[InstructEntry], None] | None]
        ] = []
        self._start_parts: dict[str, StartPartEntry] = {}
        self._start_listeners: list[
            tuple[Callable[[], None], Callable[[StartPartEntry], None] | None]
        ] = []

    def _notify_change(self) -> None:
        for fn, _on_put in tuple(self._listeners):
            fn()

    def _notify_put(self, entry: InstructEntry) -> None:
        for fn, on_put in tuple(self._listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def _notify_start_change(self) -> None:
        for fn, _on_put in tuple(self._start_listeners):
            fn()

    def _notify_start_put(self, entry: StartPartEntry) -> None:
        for fn, on_put in tuple(self._start_listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def on_change(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[InstructEntry], None] | None = None,
    ) -> None:
        """登记指令变更同步回调（去重），先立即调用一次并在后续变更时通知"""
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

    def on_start_change(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[StartPartEntry], None] | None = None,
    ) -> None:
        """登记开始阶段钩子变更同步回调（去重），先立即调用一次并在后续变更时通知"""
        if not callable(fn):
            raise TypeError(
                f"start change listener must be callable, got {fn!r}"
            )
        if on_put is not None and not callable(on_put):
            raise TypeError(
                f"start put listener must be callable, got {on_put!r}"
            )
        for idx, (existing_fn, _existing_put) in enumerate(
            self._start_listeners
        ):
            if existing_fn == fn:
                self._start_listeners[idx] = (fn, on_put)
                break
        else:
            self._start_listeners.append((fn, on_put))
        fn()

    def register(
        self,
        instruct_id: str,
        handler: InstructHandler,
        *,
        owner: str | None = None,
        instruct_type: int | None = None,
        name: str | None = None,
        premises: Collection[str] | None = None,
        behavior_id: str | None = None,
        sub_type: int | None = None,
        cid: int | None = None,
    ) -> None:
        """登记指令处理函数及可选元数据；跨归属重名拒绝，同归属覆盖更新"""
        entry = build_instruct_entry(
            instruct_id,
            handler,
            owner=owner,
            instruct_type=instruct_type,
            name=name,
            premises=premises,
            behavior_id=behavior_id,
            sub_type=sub_type,
            cid=cid,
        )
        existing = self._active.get(entry.instruct_id)
        if existing is not None and existing.owner != entry.owner:
            raise ValueError(
                f"instruct {entry.instruct_id!r} already registered to "
                f"{existing.owner!r}, cannot register to {entry.owner!r}"
            )
        self._active[entry.instruct_id] = entry
        self._notify_put(entry)

    def unregister(self, instruct_id: str, *, owner: str | None = None) -> None:
        """移除已登记的指令处理项"""
        checked_owner = check_optional_non_empty_str(owner, "instruct owner")
        existing = self._active.get(instruct_id)
        if existing is None:
            return
        if checked_owner is not None and existing.owner != checked_owner:
            return
        self._active.pop(instruct_id, None)
        self._notify_change()

    def get(self, instruct_id: str) -> InstructEntry | None:
        """按指令标识查询已登记的指令项"""
        return self._active.get(instruct_id)

    def has(self, instruct_id: str) -> bool:
        """判断指定指令标识是否已登记"""
        return instruct_id in self._active

    def active_instructs(self) -> tuple[InstructEntry, ...]:
        """按登记顺序返回全部已登记的指令项"""
        return tuple(self._active.values())

    def instruct_ids(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记的指令标识"""
        return tuple(self._active)

    def run_instruct(
        self,
        instruct_id: str,
        handle: contract.WriteHandle,
        context: InstructContext | None = None,
    ) -> InstructResult:
        """在归属插件作用域下派发指定指令处理函数并校验返回值"""
        entry = self._active[instruct_id]
        checked_context = (
            InstructContext() if context is None else check_context(context)
        )
        result = entry.handler(handle.for_plugin(entry.owner), checked_context)
        return check_result(result, entry.instruct_id)

    def register_start_part(
        self,
        name: str,
        handler: StartPartHandler,
        *,
        owner: str | None = None,
    ) -> None:
        """登记指令行动开始阶段钩子；重名拒绝"""
        entry = build_start_part_entry(name, handler, owner=owner)
        existing = self._start_parts.get(entry.name)
        if existing is not None:
            raise ValueError(
                f"instruct start part {entry.name!r} already registered to "
                f"{existing.owner!r}, cannot register to {entry.owner!r}"
            )
        self._start_parts[entry.name] = entry
        self._notify_start_put(entry)

    def unregister_start_part(
        self, name: str, *, owner: str | None = None
    ) -> None:
        """移除已登记的指令开始阶段钩子"""
        checked_owner = check_optional_non_empty_str(owner, "start part owner")
        existing = self._start_parts.get(name)
        if existing is None:
            return
        if checked_owner is not None and existing.owner != checked_owner:
            return
        self._start_parts.pop(name, None)
        self._notify_start_change()

    def get_start_part(self, name: str) -> StartPartEntry | None:
        """按名称查询已登记的指令开始阶段钩子项"""
        return self._start_parts.get(name)

    def has_start_part(self, name: str) -> bool:
        """判断指定指令开始阶段钩子是否已登记"""
        return name in self._start_parts

    def active_start_parts(self) -> tuple[StartPartEntry, ...]:
        """按登记顺序返回全部已登记的指令开始阶段钩子项"""
        return tuple(self._start_parts.values())

    def start_part_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记的指令开始阶段钩子名称"""
        return tuple(self._start_parts)

    def run_start_part(
        self,
        name: str,
        handle: contract.WriteHandle,
        context: InstructStartContext,
    ) -> None:
        """在归属插件作用域下派发指定指令开始阶段钩子"""
        entry = self._start_parts[name]
        checked_context = check_start_context(context)
        entry.handler(handle.for_plugin(entry.owner), checked_context)

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的指令与开始阶段钩子登记项"""
        removed_instructs = [
            entry.instruct_id
            for entry in self.active_instructs()
            if stale(entry.owner)
        ]
        for instruct_id in removed_instructs:
            self._active.pop(instruct_id, None)
        if removed_instructs:
            self._notify_change()

        removed_starts = [
            entry.name
            for entry in self.active_start_parts()
            if stale(entry.owner)
        ]
        for name in removed_starts:
            self._start_parts.pop(name, None)
        if removed_starts:
            self._notify_start_change()
