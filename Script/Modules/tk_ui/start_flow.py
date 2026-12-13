# -*- coding: UTF-8 -*-
"""游戏主流程：唯一的循环，启动时一次装载全部插件，标题与建角色面板在这里显示，进了游戏就一步一步推进内核"""

from types import FunctionType

from Script.Config import normal_config
from Script.Core import constant, flow_handle, get_text, io_init, py_cmd
from Script.UI.Moudle import draw, view

_: FunctionType = get_text._
""" 翻译api """


def start_frame() -> None:
    """
    游戏主流程：启动时按 plugins.json 一次性装载基础模块、已启用可选插件与契约插件，
    若可选插件启动失败则回退到基础模式并提示玩家前往插件管理关闭异常插件，
    之后在标题/建角色面板与内核步进之间循环，不做运行期动态卸载或重挂
    """
    from Script.Kernel import core
    from Script.Modules import load_order, plugins
    from Script.Modules.tk_ui import player_pick

    try:
        plugins.SESSION.ensure_session_loaded(
            load_order.LOAD_ORDER,
            outer_order=load_order.OUTER_BACKEND_ORDER,
        )
    except Exception as exc:
        plugins.SESSION.enter_base_session(
            load_order.LOAD_ORDER,
            outer_order=load_order.OUTER_BACKEND_ORDER,
        )
        with io_init.channel("panel"):
            py_cmd.clr_cmd()
            io_init.begin_panel_frame()
            width = normal_config.config_normal.text_width
            err_draw = draw.NormalDraw()
            err_draw.text = _(
                "\n可选插件启动失败，已按基础模式进入主菜单，可在插件管理中关闭异常插件：{reason}\n\n"
            ).format(reason=exc)
            err_draw.width = width
            err_draw.style = "warning"
            err_draw.draw()
            draw.CenterButton(_("[进入主菜单]"), "continue", width).draw()
            flow_handle.askfor_all(["continue"])
            py_cmd.clr_cmd()
    while True:
        if view.now_panel_id in player_pick.PRE_GAME_PANELS:
            py_cmd.clr_cmd()
            io_init.begin_panel_frame()
            constant.panel_data[view.now_panel_id]()
            continue
        try:
            core.step()
        except player_pick.LeftGame:
            continue
