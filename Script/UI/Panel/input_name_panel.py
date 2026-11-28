"""角色取名输入框，负责询问并循环校验角色名"""

from collections.abc import Callable

from Script.Config import normal_config
from Script.Design import character
from Script.UI.Moudle import draw, panel

line_feed = draw.NormalDraw()
""" 换行绘制对象 """
line_feed.text = "\n"
line_feed.width = 1
window_width: int = normal_config.config_normal.text_width
""" 窗体宽度 """


def input_name_func(
    ask_text: str, validator: Callable[[str], str | None] | None = None
) -> str:
    """
    绘制换行与等号分隔线后，经 panel.AskForOneMessage（上限 10）循环读取并校验角色名。
    validator 为 None 时默认使用 character.validate_character_name。
    校验返回 None 时返回该名称，返回非空提示时经 draw.NormalDraw 绘制并重问。
    校验返回空串时不绘制提示，直接重新询问。
    Keyword arguments:
    ask_text -- str，向玩家展示的取名询问文本
    validator -- Callable[[str], str | None] | None，名称校验函数，默认为 None
    Return arguments:
    str -- 通过校验的角色名
    """
    validate = validator or character.validate_character_name
    ask_name_panel = panel.AskForOneMessage()
    ask_name_panel.set(ask_text, 10)
    line_feed.draw()
    line = draw.LineDraw("=", width=window_width)
    line.draw()
    while True:
        now_name = ask_name_panel.draw()
        error = validate(now_name)
        if error is None:
            return now_name
        if error:
            error_draw = draw.NormalDraw()
            error_draw.text = error
            error_draw.draw()
