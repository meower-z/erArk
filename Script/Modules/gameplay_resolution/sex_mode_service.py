"""
隐奸与露出模式选择服务（sex_mode_service）
==========================================
本模块构造隐奸与露出模式选项提示，并处理两种模式的状态写入、记录与指令结算。
公开入口包括 hidden_prompt、exhibitionism_prompt、start_hidden、start_exhibitionism、
ask_hidden、ask_exhibitionism 与 settle_instruct，以及提示标识与返回常量。
本模块不导入界面模块，仅在 settle_instruct 调用时按需导入 update 与 handle_instruct。
"""

import os

from Script.Core import constant, get_text
from Script.Design import handle_premise, instuct_judege, map_handle
from Script.Modules.domains import achievement, activity, flags, h_state
from Script.Modules.domains import modes, scene_state
from Script.Modules.gameplay_resolution import modal_hooks, narrative_hooks
from Script.Modules.gameplay_resolution import sex_position_prompt
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt

_ = get_text._
""" 文本翻译函数，指向 get_text._。 """
HIDDEN_PROMPT_ID = "hidden_sex_mode"
""" 隐奸模式选择使用的 ChoicePrompt 标识（"hidden_sex_mode"）。 """
EXHIBITIONISM_PROMPT_ID = "exhibitionism_sex_mode"
""" 露出H模式选择使用的 ChoicePrompt 标识（"exhibitionism_sex_mode"）。 """
BACK = "back"
""" 模式选择菜单返回项使用的 option_id 常量（"back"）。 """


def _mode_option(mode: int, label: str, allowed: bool) -> ChoiceOption:
    """
    按允许标志与调试模式构造单条模式 ChoiceOption。
    allowed 为真或调试模式开启时可用状态为 "open"，否则为 "blocked"。
    各项的 note 均保持为空字符串。
    Keyword arguments:
    mode -- int，模式编号，转为字符串作为 option_id
    label -- str，选项显示文本
    allowed -- bool，当前场景条件是否允许该模式
    Return arguments:
    ChoiceOption -- 构造完成的模式选项
    """
    if allowed or modes.debug():
        return ChoiceOption(str(mode), label)
    return ChoiceOption(str(mode), label, "blocked")


def _prompt(
    prompt_id: str, title: str, text: str, options: list[ChoiceOption]
) -> ChoicePrompt:
    """
    在模式选项列表末尾追加返回项，并组装对应的 ChoicePrompt。
    返回项使用 BACK 作为 option_id，使用 _("返回") 作为显示文本。
    Keyword arguments:
    prompt_id -- str，选项提示标识
    title -- str，提示标题文本
    text -- str，提示正文说明文本
    options -- list[ChoiceOption]，按顺序排列的模式选项列表
    Return arguments:
    ChoicePrompt -- 包含全部模式项与末尾返回项的选项提示
    """
    return ChoicePrompt(
        prompt_id,
        (*options, ChoiceOption(BACK, _("返回"))),
        text=text,
        title=title,
    )


def hidden_prompt() -> ChoicePrompt:
    """
    构造隐奸模式选择的 ChoicePrompt，包含模式 1 至 4 与末尾返回项。
    模式 1 始终为 "open"。
    模式 2 至 4 在场内仅两人、其余角色均无意识或睡眠，或开启调试模式时为 "open"，
    其余情况为 "blocked"。
    Return arguments:
    ChoicePrompt -- 标识为 HIDDEN_PROMPT_ID 的隐奸模式选项提示
    """
    alone = bool(
        handle_premise.handle_scene_only_two(0)
        or handle_premise.handle_scene_all_others_unconscious_or_sleep(0)
    )
    labels = (
        _(
            "[1]不隐藏：双方身体均暴露在外，仅靠视线遮挡来避免被发现，容易被察觉"
        ),
        _("[2]干员隐藏：博士不隐藏，干员藏起来不让别人看见，隐蔽程度中等"),
        _("[3]博士隐藏：干员不隐藏，博士藏起来不让别人看见，隐蔽程度中等"),
        _("[4]双方隐藏：博士和干员都藏起来不让别人看见，很难被察觉"),
    )
    text = _("\n请选择要进行的隐奸：\n")
    text += _(
        "○需要在没有其他人，或者其他人都无意识下才可以选择单方或者双方隐藏\n"
    )
    text += _(
        "  隐奸被发现的概率取决于隐奸模式、隐蔽技能等级、指令动作、在场人数、地点环境等\n"
    )
    text += "\n"
    options = [
        _mode_option(mode, label, mode == 1 or alone)
        for mode, label in enumerate(labels, 1)
    ]
    return _prompt(HIDDEN_PROMPT_ID, _("选择隐奸模式"), text, options)


def _exhibitionism_allowed(mode: int) -> bool:
    """
    判断角色 0 当前所在场景是否满足指定露出H模式的前提条件。
    模式 1 要求场内仅两人、未锁门且位于室内，模式 2 要求场内仅两人且位于室外。
    模式 3 要求场内超过两人且旁人清醒，其余分支要求场内超过两人且其余角色均无意识或睡眠。
    Keyword arguments:
    mode -- int，露出H模式编号（1 至 4）
    Return arguments:
    bool -- 当前场景满足对应模式前提时返回 True，否则返回 False
    """
    match mode:
        case 1:
            allowed = (
                handle_premise.handle_scene_only_two(0)
                and handle_premise.handle_place_door_open(0)
                and handle_premise.handle_place_indoor(0)
            )
        case 2:
            allowed = handle_premise.handle_scene_only_two(
                0
            ) and handle_premise.handle_place_outdoor(0)
        case 3:
            allowed = handle_premise.handle_scene_over_two(
                0
            ) and handle_premise.handle_scene_others_conscious(0)
        case _:
            allowed = handle_premise.handle_scene_over_two(
                0
            ) and handle_premise.handle_scene_all_others_unconscious_or_sleep(0)
    return bool(allowed)


def exhibitionism_prompt() -> ChoicePrompt:
    """
    构造露出H模式选择的 ChoicePrompt，包含模式 1 至 4 与末尾返回项。
    各模式的可用状态由 _exhibitionism_allowed 与调试模式共同决定。
    Return arguments:
    ChoicePrompt -- 标识为 EXHIBITIONISM_PROMPT_ID 的露出H模式选项提示
    """
    labels = (
        _("[1]无人室内露出：在场景内没有其他人，且没有锁门的室内进行露出H"),
        _("[2]无人室外露出：在场景内没有其他人的户外进行露出H"),
        _("[3]人前露出：在场景内有其他人的情况下，直接进行露出H"),
        _(
            "[4]无意识人前露出：在场景内有其他人，且其他人都在无意识的情况下进行露出H"
        ),
    )
    options = [
        _mode_option(mode, label, _exhibitionism_allowed(mode))
        for mode, label in enumerate(labels, 1)
    ]
    return _prompt(
        EXHIBITIONISM_PROMPT_ID,
        _("选择露出H模式"),
        _("\n请选择要进行的露出H模式：\n\n"),
        options,
    )


def settle_instruct(behavior_id: str, then: str = "", judge: str = "") -> None:
    """
    按当前运行阶段结算隐奸或露出指令。
    函数在调用时按需导入 update 与 handle_instruct。
    处于结算阶段时调用 plan_instruct_common_settle 排入主行为，并在 then 非空时以
    force_taget_wait=True 追加排入后续行为。
    处于选指令阶段时调用 chara_handle_instruct_common_settle 定下主行为与判定，并在 then
    非空时附带 THEN 参数。
    Keyword arguments:
    behavior_id -- str，主行为编号
    then -- str，可选后续行为编号，为空时不追加
    judge -- str，可选指令判定名称，仅在选指令阶段传入
    Return arguments:
    None -- 无返回值
    """
    from Script.Design import update
    from Script.System.Instruct_System import handle_instruct

    if update.in_resolution():
        handle_instruct.plan_instruct_common_settle(behavior_id)
        if then:
            handle_instruct.plan_instruct_common_settle(
                then, force_taget_wait=True, as_then=True
            )
    elif then:
        handle_instruct.chara_handle_instruct_common_settle(
            behavior_id,
            judge=judge,
            start=handle_instruct.THEN,
            args={handle_instruct.THEN: then},
        )
    else:
        handle_instruct.chara_handle_instruct_common_settle(
            behavior_id, judge=judge
        )


def _invite_refused(target_id: int, judge: str, text: str) -> bool:
    """
    对目标角色执行一次邀请判定，失败时发出不等待确认的通知。
    通过 calculation_instuct_judege 判定时返回 False。
    未通过时把 text 作为纯提示剧情包发出并返回 True。
    Keyword arguments:
    target_id -- int，受邀对象的角色编号
    judge -- str，传给指令判定的判定名称
    text -- str，邀请失败时展示的通知文本
    Return arguments:
    bool -- 邀请被拒绝时返回 True，通过时返回 False
    """
    if instuct_judege.calculation_instuct_judege(0, target_id, judge)[0]:
        return False
    narrative_hooks.emit_notice_text(text)
    return True


def start_hidden(mode: int, discovered: bool, carry_part: int = 0) -> bool:
    """
    按所选模式写入隐奸状态与记录，并结算对应行为。
    discovered 为真时先判定 _("隐奸") 邀请，被拒时发出失败通知并返回 True，不写入状态。
    否则写入双方 hidden_sex_mode、对象 is_follow=0 与 hidden_sex_record。
    模式 1、2 将角色 0 的 is_h 设为 False。
    模式为 CARRY_MODE 时设 is_h 为 True、current_sex_position 为 -1，并按 carry_part
    取对面抱位行为。
    最后调用 settle_instruct 并返回 False。
    Keyword arguments:
    mode -- int，隐奸模式编号（1 至 4 或 CARRY_MODE）
    discovered -- bool，是否由H中被发现流程触发
    carry_part -- int，携带模式插入部位编号，仅 CARRY_MODE 使用
    Return arguments:
    bool -- 被发现路径邀请失败时返回 True，否则返回 False
    """
    target_id = activity.target(0)
    if discovered and _invite_refused(
        target_id, _("隐奸"), _("\n邀请隐奸失败\n")
    ):
        return True
    flags.set(0, hidden_sex_mode=mode)
    flags.set(target_id, hidden_sex_mode=mode)
    flags.set(target_id, is_follow=0)
    scene_path = map_handle.get_map_system_path_str_for_list(
        activity.position(0)
    )
    others = len(scene_state.occupants(scene_path)) - 2
    achievement.put("hidden_sex_record", {1: mode, 2: others, 3: 0, 4: 0})
    if mode in {1, 2}:
        flags.set(0, is_h=False)
    carry_behavior_id = ""
    if mode == sex_position_prompt.CARRY_MODE:
        flags.set(0, is_h=True)
        h_state.set(0, current_sex_position=-1)
        carry_behavior_id = sex_position_prompt.behavior(
            sex_position_prompt.CARRY_POSITION, carry_part
        )[0]
    if discovered:
        settle_instruct(
            constant.Behavior.OTHER_SEX_BE_FOUND_TO_HIDDEN_SEX,
            carry_behavior_id,
        )
    else:
        settle_instruct(
            constant.Behavior.ASK_HIDDEN_SEX,
            carry_behavior_id,
            judge=_("隐奸"),
        )
    return False


def start_exhibitionism(mode: int, discovered: bool) -> bool:
    """
    按所选模式写入露出H状态与记录，并结算对应行为。
    discovered 为真时先判定 _("露出") 邀请，被拒时发出失败通知并返回 True，不写入状态。
    否则写入双方 exhibitionism_sex_mode、对象 is_follow=0 与 exhibitionism_sex_record。
    最后按 discovered 调用 settle_instruct 结算露出行为，并返回 False。
    Keyword arguments:
    mode -- int，露出H模式编号（1 至 4）
    discovered -- bool，是否由H中被发现流程触发
    Return arguments:
    bool -- 被发现路径邀请失败时返回 True，否则返回 False
    """
    target_id = activity.target(0)
    if discovered and _invite_refused(
        target_id, _("露出"), _("\n邀请露出失败\n")
    ):
        return True
    flags.set(0, exhibitionism_sex_mode=mode)
    flags.set(target_id, exhibitionism_sex_mode=mode)
    flags.set(target_id, is_follow=0)
    others = (
        len(scene_state.occupants(os.sep.join(activity.position_tuple(0)))) - 2
    )
    achievement.put(
        "exhibitionism_sex_record", {1: mode, 2: others, 3: 0, 4: 0}
    )
    if discovered:
        settle_instruct(
            constant.Behavior.OTHER_SEX_BE_FOUND_TO_EXHIBITIONISM_SEX
        )
    else:
        settle_instruct(
            constant.Behavior.ASK_EXHIBITIONISM_SEX, judge=_("露出")
        )
    return False


def ask_hidden(discovered: bool) -> bool:
    """
    经 modal_hooks.ask 发起隐奸模式选择提示，并按应答执行启动流程。
    应答为 BACK 时不写入状态并直接返回 False。
    其余应答转为整数模式编号后交由 start_hidden 处理。
    Keyword arguments:
    discovered -- bool，是否由H中被发现流程触发
    Return arguments:
    bool -- 邀请被拒绝时返回 True，返回菜单或启动成功时返回 False
    """
    answer = modal_hooks.ask(hidden_prompt()).selected_option_id
    if answer == BACK:
        return False
    return start_hidden(int(answer), discovered)


def ask_exhibitionism(discovered: bool) -> bool:
    """
    经 modal_hooks.ask 发起露出H模式选择提示，并按应答执行启动流程。
    应答为 BACK 时不写入状态并直接返回 False。
    其余应答转为整数模式编号后交由 start_exhibitionism 处理。
    Keyword arguments:
    discovered -- bool，是否由H中被发现流程触发
    Return arguments:
    bool -- 邀请被拒绝时返回 True，返回菜单或启动成功时返回 False
    """
    answer = modal_hooks.ask(exhibitionism_prompt()).selected_option_id
    if answer == BACK:
        return False
    return start_exhibitionism(int(answer), discovered)
