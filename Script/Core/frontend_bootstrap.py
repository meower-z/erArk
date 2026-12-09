"""后端启动阶段构建前端引导数据的纯逻辑模块，集中读取配置、本地化文案与预热样本。"""

from collections.abc import Iterable

from Script.Config import game_config
from Script.Core import constant, get_text
from Script.Protocol import FrontendBootstrap, InputBoxStyle

MAP_LINE_QUOTA = 40
GLYPHS_PER_LINE = 60
FIXED_GLYPHS = (
    "场景当前位置的角色一览:收起展开状态栏服装身体图片详细污浊(锁)预热样本："
    "体力气力理智熟练欲望快感绝顶0123456789ABCabc[]（），。！？→○◆·—/%+-|"
)


def _map_lines(glyphs: set[str]) -> list[str]:
    """收集地图绘制文本中的字形并返回不超过配额的非空地图行。"""
    lines: list[str] = []
    for map_data in constant.map_data.values():
        map_draw = getattr(map_data, "map_draw", None)
        if map_draw is None:
            continue
        for draw_line in map_draw.draw_text:
            text = "".join(
                getattr(item, "text", "") for item in draw_line.draw_list
            )
            if not text.strip():
                continue
            glyphs.update(text)
            if len(lines) < MAP_LINE_QUOTA:
                lines.append(text)
    return lines


def _config_names() -> Iterable[str]:
    """迭代基础配置与指令处理名称的本地化文本。"""
    for source in (
        game_config.config_character_state,
        game_config.config_clothing_type,
        game_config.config_organ,
        game_config.config_body_part,
        game_config.config_instruct_type,
        game_config.config_instruct_sex_type,
    ):
        for item in source.values():
            name = getattr(item, "name", "")
            if name:
                yield get_text._(name)
    for name in constant.handle_instruct_name_data.values():
        yield get_text._(name)


def collect_warmup_lines() -> tuple[str, ...]:
    """收集地图行、固定字符集与配置译名中的去重字形并返回预热样本行元组。"""
    glyphs: set[str] = set()
    try:
        lines = _map_lines(glyphs)
    except Exception:
        lines = []
    glyphs.update(FIXED_GLYPHS)
    try:
        for name in _config_names():
            glyphs.update(name)
    except Exception:
        pass
    glyphs.difference_update("\n\r\t\x00 ")
    ordered = sorted(glyphs)
    lines.extend(
        "".join(ordered[i : i + GLYPHS_PER_LINE])
        for i in range(0, len(ordered), GLYPHS_PER_LINE)
    )
    return tuple(lines)


def build_input_box_style() -> InputBoxStyle:
    """合并标准字体与指令栏字体配置，构造前端输入框样式。"""
    standard = game_config.config_font.get(0)
    order = game_config.config_font.get(1)
    std_d = standard.__dict__ if standard is not None else {}
    ord_d = order.__dict__ if order is not None else {}
    merged = {**std_d, **ord_d}
    d = InputBoxStyle()
    raw_size = ord_d.get("font_size") if "font_size" in ord_d else None
    return InputBoxStyle(
        foreground=str(merged.get("foreground") or d.foreground),
        background=str(merged.get("background") or d.background),
        selectbackground=str(
            merged.get("selectbackground") or d.selectbackground
        ),
        font=str(ord_d.get("font") or ""),
        font_size=int(raw_size) if raw_size not in (None, "") else None,
    )


def build_frontend_bootstrap() -> FrontendBootstrap:
    """汇总输入框样式、本地化界面标签与预热样本行，构建前端启动引导数据。"""
    return FrontendBootstrap(
        input_style=build_input_box_style(),
        scroll_bottom_label=get_text._("↓最新"),
        continue_label=get_text._("▼继续"),
        warmup_lines=collect_warmup_lines(),
    )
