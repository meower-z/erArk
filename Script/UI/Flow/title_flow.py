"""标题流程：绘制游戏标题菜单与logo，并注册标题面板"""

from types import FunctionType
from Script.Config import normal_config
from Script.UI.Moudle import panel, draw, view
from Script.UI.Panel import (
    mod_panel,
    plugin_panel,
    see_save_info_panel,
    system_setting,
)
from Script.Design import handle_panel
from Script.Core import constant, get_text, flow_handle, py_cmd, io_init

config_normal = normal_config.config_normal
_: FunctionType = get_text._
""" 翻译api """


def _base_module_names() -> tuple[str, ...]:
    """返回完整客户端基础加载顺序中的模块全名元组"""
    from Script.Modules import load_order

    return tuple(mod.__name__ for mod in load_order.LOAD_ORDER)


def _outer_module_names() -> tuple[str, ...]:
    """返回必须保持在可选插件外侧的外层后端模块全名元组"""
    from Script.Modules import load_order

    return tuple(mod.__name__ for mod in load_order.OUTER_BACKEND_ORDER)


@handle_panel.add_panel(constant.Panel.TITLE)
def title_panel() -> None:
    """绘制游戏标题菜单"""
    clear_screen = panel.ClearScreenPanel()
    clear_screen.draw()
    width = config_normal.text_width
    title_info = panel.TitleAndRightInfoListPanel()
    info_list = [
        config_normal.author,
        config_normal.verson_time,
        config_normal.verson,
    ]
    title_info.set(config_normal.game_name, info_list, width)
    title_info.draw()
    lineFeed = draw.NormalDraw()
    lineFeed.width = 1
    lineFeed.text = "\n"
    lineFeed.draw()
    draw_logo()
    info = _("正在尝试与Rhodes Island(if_h)取得神经连接")
    lineFeed.draw()
    info_draw = draw.CenterDraw()
    info_draw.text = info
    info_draw.width = width
    info_draw.draw()
    lineFeed.draw()
    lineFeed.draw()
    line = draw.LineDraw("=", width)
    line.draw()
    now_list = [
        _(" -【初次唤醒】-"),
        _(" -【神经重载】-"),
        _(" -【接入协议】-"),
        _(" -【插件管理】-"),
        _(" -【模组管理】-"),
        _(" -【断开连接】-"),
    ]
    button_panel = panel.OneMessageAndSingleColumnButton()
    button_panel.set(now_list, "", 0)
    button_panel.draw()
    return_list = button_panel.get_return_list()
    ans = flow_handle.askfor_all(list(return_list.keys()))
    py_cmd.clr_cmd()
    now_key = return_list[ans]
    if now_key == now_list[0]:
        view.now_panel_id = constant.Panel.CREATOR_CHARACTER
    elif now_key == now_list[1]:
        if plugin_panel.enter_session_or_abort(width):
            try:
                see_save_info_panel.SeeSaveListPanel(width, False).draw()
            finally:
                if view.now_panel_id == constant.Panel.TITLE:
                    plugin_panel.leave_session_after_failed_load()
    elif now_key == now_list[2]:
        system_setting.Game_Basic_Settings_Panel(width).draw()
    elif now_key == now_list[3]:
        plugin_panel.PluginManagePanel(
            width,
            base_modules=_base_module_names(),
            outer_modules=_outer_module_names(),
        ).draw()
    elif now_key == now_list[4]:
        mod_panel.ModManagePanel(width).draw()
    elif now_key == now_list[5]:
        io_init.end_session()


def draw_logo() -> None:
    """绘制logo"""
    logo_text = []
    logo_text.append("┌------------------------------┐")
    logo_text.append("|                              |")
    logo_text.append(_("|            服务器            |"))
    logo_text.append(_("|          泰拉(if_h)          |"))
    logo_text.append("|                              |")
    logo_text.append("|                              |")
    logo_text.append("|    #                         |")
    logo_text.append(r"|    |¯¯ |¯¯\   /\             |")
    logo_text.append(r"|    |-- |__/  /__\  |/¯ |/    |")
    logo_text.append(
        r"60%         |    |__ |  \ /    \ |   |\    |         60%"
    )
    logo_text.append(
        "------------------------------------------------------------         |                              |         "
        "------------------------------------------------------------"
    )
    logo_text.append("|                              |")
    logo_text.append("|                              |")
    logo_text.append("|                              |")
    logo_text.append("|                              |")
    logo_text.append("└------------------------------┘")
    for i in range(len(logo_text)):
        info_draw = draw.CenterDraw()
        info_draw.text = logo_text[i]
        info_draw.width = config_normal.text_width
        info_draw.draw()
        lineFeed = draw.NormalDraw()
        lineFeed.width = 1
        lineFeed.text = "\n"
        lineFeed.draw()
