"""二段行为提示：为绝顶、刻印、初次体验等二段行为生成带样式的提示片段"""

from types import FunctionType

from Script.Core import get_text
from Script.Modules.domains import identity
from Script.Protocol.narrative_payloads import Text

_: FunctionType = get_text._
""" 翻译api """


def second_behavior_notice(
    character_id: int, second_behavior_id: str
) -> Text | None:
    """
    二段行为结算的提示片段，如绝顶、刻印与初次体验
    Keyword arguments:
    character_id -- 角色id
    second_behavior_id -- 二段行为id
    Return arguments:
    Text | None -- 带样式的提示片段，该二段行为没有提示时为 None
    """
    character_data: identity.Identity = identity.of(character_id)
    chara_name = character_data.name
    info_text = ""
    style = "standard"
    if "plural_orgasm" in second_behavior_id:
        count_name_list = [
            _("双重"),
            _("三重"),
            _("四重"),
            _("五重"),
            _("六重"),
            _("七重"),
            _("八重"),
            _("九重"),
            _("十重"),
        ]
        count_int = int(second_behavior_id.split("plural_orgasm_")[-1])
        count_name = count_name_list[count_int - 2]
        info_text = _("\n{0}{1}绝顶\n").format(chara_name, count_name)
    elif second_behavior_id == "semen_drinking_climax":
        info_text = _("\n{0}饮精绝顶\n").format(chara_name)
    elif second_behavior_id == "extra_orgasm":
        info_text = _("\n{0}额外绝顶\n").format(chara_name)
    elif "orgasm" in second_behavior_id:
        if character_id == 0:
            if "normal" in second_behavior_id:
                orgasm_degree = _("大量射精")
            elif "strong" in second_behavior_id:
                orgasm_degree = _("超大量射精")
            else:
                orgasm_degree = _("射精")
            info_text = f"\n{chara_name}{orgasm_degree}\n"
            style = "semen"
        else:
            orgasm_name = {
                "n": _("通用"),
                "b": _("胸部"),
                "c": _("阴蒂"),
                "v": _("阴道"),
                "a": _("肛肠"),
                "u": _("尿道"),
                "w": _("子宫"),
                "s": _("皮肤"),
                "m": _("口喉"),
                "f": _("兽部"),
                "h": _("心理"),
            }[second_behavior_id[0]]
            if "normal" in second_behavior_id:
                orgasm_degree = _("绝顶")
            elif "strong" in second_behavior_id:
                orgasm_degree = _("强绝顶")
            elif "super" in second_behavior_id:
                orgasm_degree = _("超强绝顶")
            elif "edge" in second_behavior_id:
                orgasm_degree = _("绝顶寸止")
            else:
                orgasm_degree = _("小绝顶")
            info_text = _("\n{0}{1}{2}\n").format(
                chara_name, orgasm_name, orgasm_degree
            )
    elif "mark" in second_behavior_id:
        mark_name = {
            "happy": _("快乐"),
            "yield": _("屈服"),
            "pain": _("苦痛"),
            "time": _("时姦"),
            "terror": _("恐怖"),
            "hate": _("反发"),
            "unconscious": _("无觉"),
        }[second_behavior_id.split("_")[0]]
        mark_degree = second_behavior_id[-1]
        info_text = _("\n{0}获得了{1}刻印{2}\n").format(
            chara_name, mark_name, mark_degree
        )
        if mark_name == _("恐怖") or mark_name == _("反发"):
            style = "crimson"
    elif second_behavior_id == "b_orgasm_to_milk":
        info_text = _("\n{0}因B绝顶而被迫喷乳\n").format(chara_name)
        style = "semen"
    elif second_behavior_id == "u_orgasm_to_pee":
        info_text = _("\n{0}因U绝顶而被迫漏尿\n").format(chara_name)
        style = "khaki"
    elif second_behavior_id == "first_kiss":
        info_text = _("\n{0}失去了【初吻】\n").format(chara_name)
        style = "gold_enrod"
    elif second_behavior_id == "first_sex":
        info_text = _("\n{0}失去了【阴道处女】\n").format(chara_name)
        style = "gold_enrod"
    elif second_behavior_id == "first_a_sex":
        info_text = _("\n{0}失去了【肛门处女】\n").format(chara_name)
        style = "gold_enrod"
    elif second_behavior_id == "first_u_sex":
        info_text = _("\n{0}失去了【尿道处女】\n").format(chara_name)
        style = "gold_enrod"
    elif second_behavior_id == "first_w_sex":
        info_text = _("\n{0}失去了【子宫处女】\n").format(chara_name)
        style = "gold_enrod"

    if info_text == "":
        return None
    if style == "standard":
        style = "gold_enrod"
    return Text(info_text + "\n", style=style)
