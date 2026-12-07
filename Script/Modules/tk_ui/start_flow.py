# -*- coding: UTF-8 -*-
"""游戏主流程：唯一的循环，标题与建角色面板在这里显示，进了游戏就一步一步推进内核"""

from Script.Core import constant, io_init, py_cmd
from Script.UI.Moudle import view


def start_frame() -> None:
    """
    游戏主流程：空闲菜单态加载基础插件，进入对局前按当前选择挂载可选插件，
    离开对局回到标题或退出主流程时退回基础插件集合并触发可选插件卸载钩子
    """
    from Script.Kernel import core
    from Script.Modules import load_order, plugins
    from Script.Modules.tk_ui import player_pick

    plugins.SESSION.leave_session(load_order.LOAD_ORDER)
    try:
        while True:
            if view.now_panel_id in player_pick.PRE_GAME_PANELS:
                if (
                    view.now_panel_id == constant.Panel.TITLE
                    and plugins.SESSION.is_active
                ):
                    plugins.SESSION.leave_session(load_order.LOAD_ORDER)
                py_cmd.clr_cmd()
                io_init.begin_panel_frame()
                constant.panel_data[view.now_panel_id]()
                continue
            plugins.SESSION.ensure_session_loaded(load_order.LOAD_ORDER)
            try:
                core.step()
            except player_pick.LeftGame:
                plugins.SESSION.leave_session(load_order.LOAD_ORDER)
    finally:
        plugins.SESSION.leave_session(load_order.LOAD_ORDER)
