"""文本样式注册：把字体配置中的每个样式及其加粗、下划线、斜体组合样式经 io_init.frame_style_def 发往协议端口。"""

from itertools import combinations

from Script.Config import game_config, normal_config
from Script.Core import io_init

MODIFIERS = ("bold", "underline", "italic")
""" 可单独使用或接在基础样式名后组合的字形修饰符。 """


def init_style() -> None:
    """
    注册全部文本样式。先为每个字体配置补齐标准样式的缺省字段与默认字体，再按配置字号注册。
    随后注册只带字形属性的 bold、underline、italic 三个修饰符样式。
    最后为每个基础样式注册 base_mod1_mod2 形式的全部非空修饰符组合样式。

    参数：无

    返回值类型：None
    """
    fonts = game_config.config_font
    standard = fonts[0]
    normal = normal_config.config_normal
    size = normal.font_size
    for style in fonts.values():
        for key, value in standard.__dict__.items():
            style.__dict__.setdefault(key, value)
        if style.__dict__.get("font", "") == "":
            style.font = normal.font
        io_init.frame_style_def(
            style.name,
            style.foreground,
            style.background,
            style.font,
            size,
            bool(style.bold),
            bool(style.underline),
            bool(style.italic),
        )
    for name in MODIFIERS:
        io_init.frame_style_def(
            name,
            "",
            "",
            normal.font,
            size,
            name == "bold",
            name == "underline",
            name == "italic",
        )
    for base, base_id in game_config.config_font_data.items():
        look = fonts.get(base_id, standard)
        for count in range(1, len(MODIFIERS) + 1):
            for combo in combinations(MODIFIERS, count):
                io_init.frame_style_def(
                    "_".join((base, *combo)),
                    look.foreground,
                    look.background,
                    getattr(look, "font", "") or normal.font,
                    size,
                    "bold" in combo,
                    "underline" in combo,
                    "italic" in combo,
                )
