"""
指令界面钩子（instruct_hooks）
==============================
本模块不导入界面模块。
on_prompts 登记 select_condom，未登记时抛出 RuntimeError。
confirm_poor_music、ask_sex_class_ability、需询问的 ask_close_door、
有可选项的 ask_official_option 与 choose_sex_position 经 modal_hooks.ask 发送 ChoicePrompt。
未登记选择处理函数时，modal_hooks.ask 抛出 RuntimeError。
无可选项的 ask_official_option 与结果非 None 的 show_official_result 经 narrative_hooks 发出纯提示剧情包。
Script.Modules.tk_ui.instruct_callbacks 导入时调用 on_prompts 填入槽位。
"""

from collections.abc import Callable, Sequence
from typing import Any, NoReturn

from Script.Config import game_config
from Script.Core import get_text
from Script.Modules.gameplay_resolution import modal_hooks, pick_hooks
from Script.Modules.gameplay_resolution import normal_panel_service
from Script.Modules.gameplay_resolution import narrative_hooks, official_prompt
from Script.Modules.gameplay_resolution import sex_position_prompt
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt
from Script.Protocol.narrative_payloads import Divider, StoryPayload, Text

_ = get_text._
""" 文本翻译函数，指向 get_text._。 """
CLOSE_DOOR_PROMPT_ID = "close_door"
""" 关门询问使用的 ChoicePrompt 标识（"close_door"）。 """
POOR_MUSIC_PROMPT_ID = "poor_music"
""" 音乐能力偏低确认提问使用的 ChoicePrompt 标识（"poor_music"）。 """
SEX_CLASS_ABILITY_PROMPT_ID = "sex_class_ability"
""" 实操课主修科目提问使用的 ChoicePrompt 标识（"sex_class_ability"）。 """
OFFICIAL_OPTION_PROMPT_ID = "official_option"
""" 公务事件选项决断使用的 ChoicePrompt 标识（"official_option"）。 """
SEX_POSITION_PROMPT_ID = "sex_position"
""" 性交体位选择使用的 ChoicePrompt 标识（"sex_position"）。 """
type AskCondom = Callable[[str], dict[str, object] | None]
""" 打开避孕套选择面板的函数类型别名，接收操作类型并返回选择字典或 None。 """


def _unregistered(*args: Any, **kwargs: Any) -> NoReturn:
    """
    未登记指令询问实现时的默认槽位函数，直接抛出 RuntimeError。
    Keyword arguments:
    args -- Any，位置参数，此默认实现不使用
    kwargs -- Any，关键字参数，此默认实现不使用
    Return arguments:
    NoReturn -- 不正常返回，直接抛出 RuntimeError
    """
    raise RuntimeError(
        "no instruct prompt handler registered in instruct_hooks"
    )


_select_condom: AskCondom = _unregistered
""" 当前生效的避孕套选择询问槽位，默认为 _unregistered。 """


def on_prompts(select_condom: AskCondom) -> None:
    """
    登记避孕套选择询问槽位的处理函数。
    后续调用会替换先前登记的处理函数。
    Keyword arguments:
    select_condom -- AskCondom，打开避孕套选择面板的函数
    Return arguments:
    None -- 无返回值
    """
    global _select_condom
    _select_condom = select_condom


def ask_close_door() -> bool | None:
    """
    调用 normal_panel_service.door_ask 读取当前地点的关门询问结果。
    读取结果为 None 时直接返回 None，不调用 modal_hooks.ask。
    否则构造标识为 CLOSE_DOOR_PROMPT_ID、正文为该结果 prompt、选项依次为 "yes"（是）与 "no"（否）的 ChoicePrompt，
    并经 modal_hooks.ask 发起提问。
    未在 modal_hooks 登记选择处理函数时，modal_hooks.ask 抛出 RuntimeError。
    所选选项标识为 "yes" 时返回 True。
    所选选项标识为 "no" 且该结果 cancel_on_no 为真时调用 pick_hooks.back 取消选择。
    所选选项标识为 "no" 且该结果 cancel_on_no 为假时返回 False。
    Return arguments:
    bool | None -- 无需询问时返回 None，选 "yes" 返回 True，选 "no" 且不取消时返回 False
    """
    ask = normal_panel_service.door_ask()
    if ask is None:
        return None
    prompt = ChoicePrompt(
        CLOSE_DOOR_PROMPT_ID,
        (ChoiceOption("yes", _("是")), ChoiceOption("no", _("否"))),
        ask.prompt,
    )
    if modal_hooks.ask(prompt).selected_option_id == "yes":
        return True
    if ask.cancel_on_no:
        pick_hooks.back()
    return False


def ask_sex_class_ability(ability_ids: Sequence[int]) -> int:
    """
    构造标识为 SEX_CLASS_ABILITY_PROMPT_ID 的 ChoicePrompt，并经 modal_hooks.ask 询问实操课主修科目。
    提示选项依次包含 ability_ids 各能力编号对应的科目项与末尾的 back（返回）项。
    未在 modal_hooks 登记选择处理函数时抛出 RuntimeError。
    Keyword arguments:
    ability_ids -- Sequence[int]，可供选择的主修科目能力编号序列
    Return arguments:
    int -- 所选选项标识为 "back" 时返回 -1，否则返回该选项标识转换后的能力编号
    """
    subjects = tuple(
        ChoiceOption(
            str(ability_id), game_config.config_ability[ability_id].name
        )
        for ability_id in ability_ids
    )
    prompt = ChoicePrompt(
        SEX_CLASS_ABILITY_PROMPT_ID,
        (*subjects, ChoiceOption("back", _("返回"))),
        _(
            "\n这节实操课主要练哪一门？\n（其他动作照样可以做，只是不会有本门的加成）\n\n"
        ),
    )
    answer = modal_hooks.ask(prompt).selected_option_id
    return -1 if answer == "back" else int(answer)


def confirm_poor_music() -> bool:
    """
    构造标识为 POOR_MUSIC_PROMPT_ID、包含 cancel（取消）与 confirm（确定）两项的 ChoicePrompt，
    并经 modal_hooks.ask 发起音乐能力偏低时的继续确认提问。
    未在 modal_hooks 登记选择处理函数时抛出 RuntimeError。
    Return arguments:
    bool -- 所选选项标识为 "confirm" 时返回 True，否则返回 False
    """
    prompt = ChoicePrompt(
        POOR_MUSIC_PROMPT_ID,
        (ChoiceOption("cancel", _("取消")), ChoiceOption("confirm", _("确定"))),
        _("\n当前音乐能力小于等于2，可能会让对方感觉不适，确认要继续吗\n\n"),
    )
    return modal_hooks.ask(prompt).selected_option_id == "confirm"


def select_condom(mode: str) -> dict[str, object] | None:
    """
    在调用时读取当前 _select_condom 槽位，打开避孕套选择面板。
    未登记时抛出 RuntimeError。
    Keyword arguments:
    mode -- str，面板操作类型，可选 hang、take_back、drink 或 squeeze
    Return arguments:
    dict[str, object] | None -- 玩家确认的选择字典，取消时为 None
    """
    return _select_condom(mode)


def ask_official_option(queue_data: dict[str, Any]) -> int:
    """
    向玩家展示单条公务事件并获取所选选项配置序号。
    调用 official_prompt.event_title、event_text 与 event_options 拼装抬头、正文与选项。
    存在 availability 为 "open" 的选项时，构造标识为 OFFICIAL_OPTION_PROMPT_ID 的 ChoicePrompt，
    经 modal_hooks.ask 发起提问并返回所选配置序号。
    未登记选择处理函数时，modal_hooks.ask 抛出 RuntimeError。
    无可选选项时，把换行与 sontitle 抬头装入提示段，把正文、deep_gray 跳过提示与分隔线装入剧情段，合并为一个剧情包发出并返回 0。
    Keyword arguments:
    queue_data -- dict[str, Any]，公务事件队列项
    Return arguments:
    int -- 所选选项配置序号，无可选选项时返回 0
    """
    title = _("【公务事件】{0}").format(official_prompt.event_title(queue_data))
    text = official_prompt.event_text(queue_data)
    options = official_prompt.event_options(queue_data)
    if any(option.availability == "open" for option in options):
        prompt = ChoicePrompt(OFFICIAL_OPTION_PROMPT_ID, options, text, title)
        return int(modal_hooks.ask(prompt).selected_option_id)
    skipped = _("  （这件事已经不需要你来决定了）\n")
    narrative_hooks.emit_story(
        StoryPayload(
            notice=(
                Text("\n"),
                Text(title + "\n", style="sontitle", use_text_width=True),
            ),
            story=(
                Text(text, use_text_width=True),
                Text(skipped, style="deep_gray", use_text_width=True),
                Divider(),
            ),
        )
    )
    return 0


def show_official_result(
    uid: str, character_id: int, partner_id: int, option_index: int
) -> None:
    """
    调用 official_prompt.result_text 构造公务事件选项的结算结果文本。
    文本非 None 时，经 narrative_hooks.emit_notice_text 以 use_text_width=True 发出纯提示剧情包。
    文本为 None 时不发出提示。
    Keyword arguments:
    uid -- str，公务事件 uid
    character_id -- int，主体角色编号
    partner_id -- int，互动对象角色编号
    option_index -- int，已结算的选项配置序号
    Return arguments:
    None -- 无返回值
    """
    text = official_prompt.result_text(
        uid, character_id, partner_id, option_index
    )
    if text is not None:
        narrative_hooks.emit_notice_text(text, use_text_width=True)


def choose_sex_position(sex_type: int, change_position: bool) -> None:
    """
    构造标识为 SEX_POSITION_PROMPT_ID、标题为 _("性交体位") 的 ChoicePrompt，
    经 modal_hooks.ask 询问性交体位。
    选项由 position_options 结果与末尾 "back"（返回）项组成。
    未登记选择处理器时抛出 RuntimeError。
    选 "back" 时直接返回 None。
    选定体位时按需导入 handle_instruct 以避开循环导入。
    随后查出行为标识与判定名并调用 chara_handle_instruct_common_settle，
    定下行动时抛出 player_pick.Chosen。
    Keyword arguments:
    sex_type -- int，性交类型（1 阴道、2 子宫口、3 子宫、4 肛门、5 尿道）
    change_position -- bool，是否切换体位
    Return arguments:
    None -- 选 "back" 返回 None，定下行动时不正常返回
    """
    prompt = ChoicePrompt(
        SEX_POSITION_PROMPT_ID,
        (
            *sex_position_prompt.position_options(),
            ChoiceOption("back", _("返回")),
        ),
        title=_("性交体位"),
    )
    answer = modal_hooks.ask(prompt).selected_option_id
    if answer == "back":
        return
    from Script.System.Instruct_System import handle_instruct

    behavior_id, judge = sex_position_prompt.behavior(int(answer), sex_type)
    handle_instruct.chara_handle_instruct_common_settle(
        behavior_id,
        judge=judge,
        force_taget_wait=True,
        start="sex_position",
        args={"change_position": change_position},
    )
