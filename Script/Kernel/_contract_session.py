"""
契约与内核共享的会话活跃归属监听表
==================================
将 core.load / core.unload 的模块级加载顺序与 ContractRuntime 的插件挂载拓扑序
统一为单条活跃归属标识序列，供基础设施登记表按会话就地重建。
"""

from __future__ import annotations

from collections.abc import Callable


class SessionActivation:
    """统一转发模块加载与契约插件挂载变更的会话活跃归属表"""

    def __init__(self) -> None:
        self._listeners: list[Callable[[tuple[str, ...]], None]] = []
        self._mounted: tuple[str, ...] = ()
        self._hooked: bool = False

    def _ensure_hook(self) -> None:
        if self._hooked:
            return
        from Script.Kernel import core

        core.on_activate(self._on_core_activate)
        self._hooked = True

    def _combine(self, loaded: tuple[str, ...]) -> tuple[str, ...]:
        if not self._mounted:
            return loaded
        owners = list(loaded)
        seen = set(owners)
        for plugin_id in self._mounted:
            if plugin_id not in seen:
                seen.add(plugin_id)
                owners.append(plugin_id)
        return tuple(owners)

    def _notify(self, owners: tuple[str, ...]) -> None:
        for listener in tuple(self._listeners):
            listener(owners)

    def _on_core_activate(self, loaded: tuple[str, ...]) -> None:
        self._notify(self._combine(loaded))

    def active_owners(self) -> tuple[str, ...]:
        """返回当前会话全部活跃归属标识（已载入模块在前、挂载插件按拓扑序在后）"""
        from Script.Kernel import core

        return self._combine(core.loaded_plugins())

    def set_mounted(self, plugin_ids: tuple[str, ...]) -> None:
        """同步当前挂载的契约插件拓扑序并通知全部会话监听者"""
        self._mounted = plugin_ids
        if self._listeners:
            self._notify(self.active_owners())

    def on_activate(self, fn: Callable[[tuple[str, ...]], None]) -> None:
        """登记会话活跃归属变更回调：先以当前活跃归属立即调用，再保留监听"""
        self._ensure_hook()
        fn(self.active_owners())
        self._listeners.append(fn)


SESSION_ACTIVATION = SessionActivation()
