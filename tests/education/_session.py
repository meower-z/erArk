"""
教育测试的插件会话载入辅助
==========================
供 tests/education/_bootstrap.py 通过 PluginSession 载入基础模块顺序并挂载常驻契约插件，
保持零配置载入副作用，便于快速层单元测试直接验证教育测试的会话装配与增量失效链路。
"""

from __future__ import annotations

from collections.abc import Sequence
from types import ModuleType


def enter_session(
    extra_modules: Sequence[ModuleType] = (),
    *,
    force: bool = False,
) -> tuple[str, ...]:
    """按基础顺序附加 extra_modules 后进入 PluginSession，已在预期状态且未强制时跳过重载"""
    from Script.Kernel import core
    from Script.Modules import load_order, plugins

    base_order = (*load_order.LOAD_ORDER, *extra_modules)
    selection = plugins.PluginSelection()
    expected = plugins.REGISTRY.plan_order(
        tuple(mod.__name__ for mod in base_order), selection
    )
    if (
        force
        or core.loaded_plugins() != expected
        or not plugins.SESSION.is_active
        or plugins.SESSION.active_selection != selection
    ):
        return plugins.SESSION.enter_session(base_order, selection)
    return plugins.SESSION.active_plugin_ids
