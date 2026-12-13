# -*- coding: UTF-8 -*-
"""游戏主流程：唯一的循环，启动时一次装载全部插件，标题与建角色面板在这里显示，进了游戏就一步一步推进内核"""

from Script.Core import constant, io_init, py_cmd
from Script.UI.Moudle import view


def start_frame() -> None:
    """
    游戏主流程：启动时按 plugins.json 一次性装载基础模块、已启用可选插件与契约插件，
    之后在标题/建角色面板与内核步进之间循环，不做运行期动态卸载或重挂
    """
    from Script.Kernel import core
    from Script.Modules import load_order, plugins
    from Script.Modules.tk_ui import player_pick

    plugins.SESSION.ensure_session_loaded(
        load_order.LOAD_ORDER,
        outer_order=load_order.OUTER_BACKEND_ORDER,
    )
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
