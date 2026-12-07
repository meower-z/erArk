"""
内置可选插件清单登记模块
========================
仅通过模块全名字符串向全局可选插件登记表注册随游戏提供的内置可选插件清单，
绝不在本模块中导入任何可选插件实现模块，确保未启用插件在启动与未勾选时零导入。
"""

from __future__ import annotations

from Script.Modules.plugins.registry import OptionalPluginSpec, register

STATIC_CHECK_PLUGIN_ID = "static_check"
""" 内置游戏状态静态自检可选插件的唯一标识 """

STATIC_CHECK_MODULE = "Script.Test.Static_Check.plugin"
""" 内置游戏状态静态自检可选插件的延迟导入模块全名 """

STATIC_CHECK_SPEC = OptionalPluginSpec(
    plugin_id=STATIC_CHECK_PLUGIN_ID,
    display_name="游戏状态静态自检",
    description="后台增量校验逻辑契约，发现异常写入日志并弹出右下角提示",
    modules=(STATIC_CHECK_MODULE,),
    default_enabled=False,
    slot="outermost",
)
""" 内置游戏状态静态自检可选插件的静态清单 """

register(STATIC_CHECK_SPEC)
