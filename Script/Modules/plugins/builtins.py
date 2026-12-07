"""
内置可选插件清单登记模块
========================
仅通过模块全名字符串向全局可选插件登记表注册随游戏提供的内置可选插件清单，
绝不在本模块中导入任何可选插件实现模块，确保未启用插件在启动与未勾选时零导入。
"""

from __future__ import annotations

from Script.Modules.plugins.manifest import register_discovered_plugins
from Script.Modules.plugins.registry import (
    REGISTRY,
    OptionalPluginSpec,
    register,
)

STATIC_CHECK_PLUGIN_ID = "static_check"
""" 内置游戏状态静态自检可选插件的唯一标识 """

STATIC_CHECK_MODULE = "Script.Test.Static_Check.plugin"
""" 内置游戏状态静态自检可选插件的延迟导入模块全名 """

PLAYER_REACTIONS_MODULE = "Script.Modules.gameplay_resolution.player_reactions"
""" 玩家待续强制转换拦截模块全名；静态自检排在其内侧以避免误检过渡中间态 """

STATIC_CHECK_SPEC = OptionalPluginSpec(
    plugin_id=STATIC_CHECK_PLUGIN_ID,
    display_name="游戏状态静态自检",
    description="后台增量校验逻辑契约，发现异常写入日志并弹出右下角提示",
    modules=(STATIC_CHECK_MODULE,),
    default_enabled=False,
    slot="before_outer",
    before=(PLAYER_REACTIONS_MODULE,),
)
""" 内置游戏状态静态自检可选插件的静态清单 """

BUILTIN_SPECS: tuple[OptionalPluginSpec, ...] = (STATIC_CHECK_SPEC,)
""" 所有随游戏内置登记的可选插件静态清单元组 """


def register_builtins() -> None:
    """幂等登记内置及 plugins/ 目录自动发现的可选插件清单，绝不触发实现导入。"""
    for spec in BUILTIN_SPECS:
        if REGISTRY.get(spec.plugin_id) is None:
            register(spec)
    register_discovered_plugins(strict=False)


register_builtins()
