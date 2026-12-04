"""
Tk 界面向后端登记的回调函数
===========================
load_order 导入本模块时完成以下登记，本模块不登记内核钩子：
- save_load.reset：panel 界面实现。
- save_load.style_hooks：文本样式初始化（io_style.init_style）。
- ui_hooks：图片、清理按钮、面板切换、
  隐奸非H开关查询、文本AI处理与主角寻路首段选定。
- choice_prompts：确认提示、忍耐提问、H中被发现选择、普通子事件与多层嵌套子事件的选项渲染。
图片回调在 io_init.channel("narrative") 作用域内绘制。
"""

from collections.abc import Mapping

from Script.Config import normal_config
from Script.Core import constant, flow_handle, io_init, io_style, py_cmd
from Script.Kernel import core
from Script.Modules.gameplay_resolution import ejaculation_service
from Script.Modules.gameplay_resolution import hidden_sex_discovered
from Script.Modules.gameplay_resolution import narrative_hooks, settle_hooks
from Script.Modules.gameplay_resolution import ui_hooks
from Script.Modules.save_load import reset, style_hooks
from Script.Modules.tk_ui import (
    choice_prompts,
    narrative_callbacks,
    player_pick,
)
from Script.Protocol.modal_prompts import ChoicePrompt
from Script.Protocol.narrative_payloads import Piece, RichText, Text
from Script.UI.Moudle import draw, view


@reset.frontend("panel")
def back_to_scene(
    new: core.GameState, why: Mapping[str, core.JSON]
) -> core.GameState:
    """回到场景面板，关掉隐奸中显示非H指令的开关"""
    view.now_panel_id = constant.Panel.IN_SCENE
    view.show_non_h_in_hidden_sex = False
    return new


@ui_hooks.on_image
@io_init.channel("narrative")
def draw_image(img_name: str) -> None:
    """
    在 io_init.channel("narrative") 叙事输出作用域内使用 draw.ImageDraw 绘制指定图片。
    Keyword arguments:
    img_name -- str，要绘制的图片名
    Return arguments:
    None -- 无返回值
    """
    draw.ImageDraw(img_name).draw()


style_hooks.on_styles_changed(io_style.init_style)


@ui_hooks.on_clear_buttons
def clear_buttons() -> None:
    """
    调用 py_cmd.clr_cmd 清理全部已绑定命令与默认流程处理函数。
    Return arguments:
    None -- 无返回值
    """
    py_cmd.clr_cmd()


@ui_hooks.on_route_leg
def pick_route_leg(
    behavior_id: str,
    minutes: int,
    state: int,
    fields: dict[str, object],
    args: dict[str, object] | None,
) -> None:
    """
    将主角寻路首段参数转发给 player_pick.choose 以选定行动。
    Keyword arguments:
    behavior_id -- str，本段移动使用的行为编号
    minutes -- int，本段移动所需的分钟数
    state -- int，本段移动开始时写入的角色状态编号
    fields -- dict[str, object]，本段移动开始时写入主角数据的字段映射
    args -- dict[str, object] | None，行动附加参数字典，无附加参数时为 None
    Return arguments:
    None -- 无返回值（player_pick.choose 抛出 player_pick.Chosen 时不返回）
    """
    player_pick.choose(
        behavior_id, minutes, state=state, fields=fields, args=args
    )


@ui_hooks.on_panel_switch
def set_panel(panel_id: int) -> None:
    """
    将 view 记录的当前面板编号设为 panel_id。
    Keyword arguments:
    panel_id -- int，目标面板编号
    Return arguments:
    None -- 无返回值
    """
    view.now_panel_id = panel_id


@ui_hooks.on_hidden_sex_show_non_h
def show_non_h_in_hidden_sex() -> bool:
    """
    读取 view 记录的隐奸中显示非H指令的开关并以布尔值返回。
    Return arguments:
    bool -- 当前开关状态对应的布尔值
    """
    return bool(view.show_non_h_in_hidden_sex)


@choice_prompts.renderer(ui_hooks.CONFIRM_PROMPT_ID)
def draw_confirm(prompt: ChoicePrompt) -> str:
    """
    依次使用 NormalDraw 绘制 prompt.text 与两次换行，再绘制 prompt.options 对应的居中按钮及一次换行。
    每个按钮显示 "[{option.label}]"，响应文本为 option.label，宽度为 int(normal_config.config_normal.text_width / 2)。
    绘制完成后调用 flow_handle.askfor_all 等待玩家选择，并返回选中按钮对应的 option_id。
    Keyword arguments:
    prompt -- ChoicePrompt，待绘制的确认选项提示
    Return arguments:
    str -- 玩家所选选项的 option_id
    """
    line_feed = draw.NormalDraw()
    line_feed.text = "\n"
    line_feed.width = 1
    ask_draw = draw.NormalDraw()
    ask_draw.text = prompt.text
    ask_draw.draw()
    line_feed.draw()
    line_feed.draw()
    width = int(normal_config.config_normal.text_width / 2)
    option_ids = {}
    for option in prompt.options:
        button = draw.CenterButton(f"[{option.label}]", option.label, width)
        button.draw()
        option_ids[button.return_text] = option.option_id
    line_feed.draw()
    return option_ids[flow_handle.askfor_all(list(option_ids))]


@ui_hooks.on_text_ai
def use_text_ai(
    character_id: int,
    behavior_id: str,
    original_text: str,
    *,
    translator: bool,
    prefix: tuple[Piece, ...] = (),
    base_style: str = "standard",
) -> str | None:
    """
    每次调用构造 chat_ai_panel.DrawOutput，并与参数转发给 handle_chat_ai.judge_use_text_ai。
    在调用时按需导入两模块，避免启动时加载两个客户端库或在配置就绪前读取文本宽度。
    若输出对象在调用期间已向叙事通道直接输出，则在首次输出前刷出前置片段并在结束后补齐正文或原文本，返回 None。
    Keyword arguments:
    character_id -- int，角色编号
    behavior_id -- str，行为编号
    original_text -- str，待处理的文本
    translator -- bool，为真时以翻译模式处理，为假时以生成模式处理
    prefix -- tuple[Piece, ...]，首次即时输出前需先刷出的前置叙事片段元组，默认为空
    base_style -- str，正文与流式输出使用的基础样式名，默认为 "standard"
    Return arguments:
    str | None -- 未直接输出时返回 judge_use_text_ai 的最终文本，已直接输出时返回 None
    """
    from Script.Design import handle_chat_ai
    from Script.UI.Panel import chat_ai_panel

    def flush_prefix() -> None:
        """首次即时输出前将分组内前序片段与前置片段刷出到叙事通道，末尾非换行文本时补一个换行。"""
        combined = (*narrative_hooks.drain_group(), *prefix)
        if not combined:
            return
        last = combined[-1]
        pieces = (
            combined
            if isinstance(last, Text) and last.text.endswith("\n")
            else (*combined, Text("\n"))
        )
        narrative_callbacks.emit_narrative_pieces(pieces)

    output = chat_ai_panel.DrawOutput(
        base_style=base_style, on_first_output=flush_prefix
    )
    result = handle_chat_ai.judge_use_text_ai(
        character_id,
        behavior_id,
        original_text,
        output,
        translator=translator,
    )
    if not output.emitted:
        return result
    if output.streamed:
        if (
            normal_config.ai_setting.ai_chat_setting.get(4, 1) == 0
            and original_text
        ):
            narrative_callbacks.emit_narrative_pieces(
                (
                    Text("\n(原文本)"),
                    RichText(original_text, base_style=base_style),
                    Text("\n"),
                )
            )
        return None
    if result:
        narrative_callbacks.emit_narrative_pieces(
            (Text("\n"), RichText(result, base_style=base_style))
        )
    return None


@choice_prompts.renderer(ejaculation_service.ENDURE_PROMPT_ID)
def draw_endure_choice(prompt: ChoicePrompt) -> str:
    """
    依次绘制配置文本宽度的 "-" 分隔线、一次换行、同宽 NormalDraw 文本 prompt.text、一次换行、各选项居中按钮与一次换行。
    每个 CenterButton 的显示文本为 "[{option.label}]"，响应文本为 option.label，
    宽度为 int(normal_config.config_normal.text_width / 3)。
    绘制完成后调用 flow_handle.askfor_all 等待玩家选择，并返回选中按钮对应的 option_id。
    Keyword arguments:
    prompt -- ChoicePrompt，待绘制的忍耐射精选项提示
    Return arguments:
    str -- 玩家所选选项的 option_id
    """
    width = normal_config.config_normal.text_width
    line_feed = draw.NormalDraw()
    line_feed.text = "\n"
    line_feed.width = 1
    draw.LineDraw("-", width).draw()
    line_feed.draw()
    ask_draw = draw.NormalDraw()
    ask_draw.text = prompt.text
    ask_draw.width = width
    ask_draw.draw()
    line_feed.draw()
    option_ids = {}
    for option in prompt.options:
        button = draw.CenterButton(
            f"[{option.label}]", option.label, int(width / 3)
        )
        button.draw()
        option_ids[button.return_text] = option.option_id
    line_feed.draw()
    return option_ids[flow_handle.askfor_all(list(option_ids))]


@choice_prompts.renderer(hidden_sex_discovered.DISCOVERED_PROMPT_ID)
def draw_discovered_choice(prompt: ChoicePrompt) -> str:
    """
    按配置文本宽度绘制「H中被发现」标题栏、正文、换行及各选项左对齐按钮与换行。
    随后调用 flow_handle.askfor_all 读取并返回玩家选中的 option_id。
    Keyword arguments:
    prompt -- ChoicePrompt，待绘制的「H中被发现」选项提示
    Return arguments:
    str -- 玩家所选选项的 option_id
    """
    width = normal_config.config_normal.text_width
    line_feed = draw.NormalDraw()
    line_feed.text = "\n"
    line_feed.width = 1
    draw.TitleLineDraw(prompt.title, width).draw()
    info_draw = draw.NormalDraw()
    info_draw.text = prompt.text
    info_draw.draw()
    line_feed.draw()
    for option in prompt.options:
        draw.LeftButton(option.label, option.option_id, width).draw()
        line_feed.draw()
    return flow_handle.askfor_all(
        [option.option_id for option in prompt.options]
    )


@choice_prompts.renderer(settle_hooks.SON_EVENT_PROMPT_ID)
def ask_son_event(prompt: ChoicePrompt) -> str:
    """
    在调用时导入 event_option_panel，先绘制一次换行，再调用 ask_event_option 完成普通子事件选项询问。
    Keyword arguments:
    prompt -- ChoicePrompt，待绘制的普通子事件选项提示
    Return arguments:
    str -- 玩家所选选项的 option_id
    """
    from Script.UI.Panel import event_option_panel

    event_option_panel.line_feed.draw()
    return event_option_panel.ask_event_option(prompt)


@choice_prompts.renderer(settle_hooks.NESTED_EVENT_PROMPT_ID)
def ask_nested_event(prompt: ChoicePrompt) -> str:
    """
    在调用时导入 event_option_panel，并调用 ask_event_option 完成多层嵌套子事件选项询问。
    Keyword arguments:
    prompt -- ChoicePrompt，待绘制的多层嵌套子事件选项提示
    Return arguments:
    str -- 玩家所选选项的 option_id
    """
    from Script.UI.Panel import event_option_panel

    return event_option_panel.ask_event_option(prompt)
