"""
指令过滤服务（instruct_filter）
===============================
提供单个指令的过滤开关、子类筛选、前提条件、调试覆盖与儿童阶段门禁判定。
提供共享的指令过滤默认项补全函数 fill_filter_defaults。
提供按指令类型汇总当前可用指令的查询函数 available_types。
不直接导入界面模块，供操作菜单面板、调教助手与相关行为筛选逻辑调用。
"""

from Script.Config import game_config, normal_config
from Script.Core import constant
from Script.Core.premise_compile import (
    PREMISE_KIND_CVP,
    PREMISE_KIND_NORMAL,
    CompiledPremises,
    compile_premises,
)
from Script.Design import child_stage_gate, handle_premise
from Script.Modules.domains import modes


def judge_single_instruct_filter(
    instruct_id: str,
    now_premise_data: dict,
    now_type: int,
    use_type_filter_flag: bool = True,
    skip_h_judge: bool = False,
    skip_not_h_judge: bool = False,
) -> tuple:
    """
    判定单个指令是否通过过滤并更新前提缓存。
    先查 instruct_index_filter（缺项补写为 True），启用类型过滤、显示 H 指令且类型为 SEX 时再查子类开关。
    再按排序后的前提编号依次求值并写入 now_premise_data，排序使求值时的随机抽取不受集合遍历顺序影响。
    未开类型过滤且 t_npc_active_h 成立时跳过 t_npc_not_active_h，调试模式强制通过，但 child_stage_gate 拦截始终生效。
    Keyword arguments:
    instruct_id -- str，指令编号
    now_premise_data -- dict，前提缓存
    now_type -- int，指令类型
    use_type_filter_flag -- bool，是否启用类型过滤
    skip_h_judge -- bool，是否将 is_h 记为 1
    skip_not_h_judge -- bool，是否将 not_h 记为 1
    Return arguments:
    tuple -- (是否通过, now_premise_data)
    """
    filter_judge = True
    if instruct_id not in normal_config.system_setting.instruct_index_filter:
        normal_config.system_setting.instruct_index_filter[instruct_id] = True
    if not normal_config.system_setting.instruct_index_filter[instruct_id]:
        filter_judge = False
    if (
        use_type_filter_flag
        and handle_premise.handle_now_show_h_instruct(0)
        and now_type == constant.InstructType.SEX
    ):
        now_sub_type = constant.instruct_sub_type_data[instruct_id]
        if (
            normal_config.system_setting.instruct_sex_type_filter[now_sub_type]
            == 0
        ):
            filter_judge = False
    if filter_judge:
        premise_judge = True
        raw_premises = constant.instruct_premise_data.get(instruct_id)
        if raw_premises:
            compiled = (
                raw_premises
                if type(raw_premises) is CompiledPremises
                else compile_premises(raw_premises)
            )
            registry = constant.handle_premise_data
            reg_version = getattr(registry, "version", -1)
            cvp_eval = handle_premise.handle_comprehensive_value_premise
            items = (
                compiled._bound_items
                if reg_version >= 0 and compiled._bound_version == reg_version
                else compiled.resolve(registry)
            )
            for item in items:
                premise = item.name
                if (
                    premise == "t_npc_not_active_h"
                    and not use_type_filter_flag
                    and handle_premise.handle_t_npc_active_h(0)
                ):
                    continue
                if premise in now_premise_data:
                    if now_premise_data[premise]:
                        continue
                    premise_judge = False
                    break
                if skip_h_judge and premise == "is_h":
                    now_premise_data[premise] = 1
                elif skip_not_h_judge and premise == "not_h":
                    now_premise_data[premise] = 1
                else:
                    if item.kind == PREMISE_KIND_NORMAL:
                        handler = item.handler
                        now_premise_value = (
                            handler(0) if handler is not None else 0
                        )
                    elif item.kind == PREMISE_KIND_CVP:
                        now_premise_value = cvp_eval(0, item.cvp_parts)
                    else:
                        now_premise_value = 0
                    now_premise_data[premise] = now_premise_value
                    if not now_premise_value:
                        premise_judge = False
                        break
        if not premise_judge:
            filter_judge = False
    if modes.debug():
        filter_judge = True
    if child_stage_gate.blocks_instruct(instruct_id):
        filter_judge = False

    return filter_judge, now_premise_data


def fill_filter_defaults() -> None:
    """
    就地补全 normal_config.system_setting 中缺失的指令过滤默认项。
    instruct_type_filter 为空时将 SYSTEM 至 ARTS（0 至 4）设为 True。
    instruct_type_filter 中缺失的 config_instruct_type 类型补写为 False。
    SEX 类型每次均设为 True，因操作菜单无该类开关且是否显示由 H 状态决定。
    instruct_sex_type_filter 中缺失的 config_instruct_sex_type 子类补写默认值。
    其中子类 0 补写为 True，其余补写为 False。
    instruct_index_filter 为空时，为 instruct_type_filter 各类型的已登记指令补写 True。
    在 instruct_type_data 中无登记项的类型会被跳过。
    除 SEX 类型外保留全部已存条目，再次调用不会改变这三项字典。
    Return arguments:
    None -- 无返回值
    """
    setting = normal_config.system_setting
    kinds = setting.instruct_type_filter
    if not kinds:
        shown = range(
            constant.InstructType.SYSTEM, constant.InstructType.ARTS + 1
        )
        kinds.update(dict.fromkeys(shown, True))
    for kind in game_config.config_instruct_type:
        kinds.setdefault(kind, False)
    kinds[constant.InstructType.SEX] = True
    for sub in game_config.config_instruct_sex_type:
        setting.instruct_sex_type_filter.setdefault(sub, sub == 0)
    if not setting.instruct_index_filter:
        for kind in kinds:
            for instruct in constant.instruct_type_data.get(kind, ()):
                setting.instruct_index_filter[instruct] = True


def available_types() -> dict[int, list[str]]:
    """
    按指令类型查询当前可用指令。
    开头先调用 fill_filter_defaults 补写缺失的过滤默认项，支持空配置或部分配置直接调用。
    玩家处于隐奸模式 3 或 4 且交互对象不在隐奸模式时返回空字典。
    其余情形按 instruct_type_filter 顺序遍历各类型。
    未通过 instruct_type_shown 检查的类型不计入结果。
    当前显示非H指令时，SEX 类型不计入结果。
    未在 instruct_type_data 登记的类型不计入结果。
    整次调用共用同一前提缓存，逐项调用 judge_single_instruct_filter 筛选指令。
    隐奸中显示非H开关开启时传入 skip_not_h_judge=True。
    Return arguments:
    dict[int, list[str]] -- 指令类型到可用指令编号列表的映射，该类型无通过项时值为空列表
    """
    fill_filter_defaults()
    if handle_premise.handle_hidden_sex_mode_3_or_4(
        0
    ) and handle_premise.handle_target_not_in_hidden_sex_mode(0):
        return {}
    hide_sex = handle_premise.handle_now_show_non_h_instruct(0)
    skip_not_h = bool(handle_premise.handle_show_non_h_in_hidden_sex(0))
    premise_data: dict[str, float] = {}
    shown: dict[int, list[str]] = {}
    for now_type in normal_config.system_setting.instruct_type_filter:
        if not handle_premise.instruct_type_shown(now_type):
            continue
        if hide_sex and now_type == constant.InstructType.SEX:
            continue
        if now_type not in constant.instruct_type_data:
            continue
        shown[now_type] = [
            instruct
            for instruct in constant.instruct_type_data[now_type]
            if judge_single_instruct_filter(
                instruct, premise_data, now_type, skip_not_h_judge=skip_not_h
            )[0]
        ]
    return shown
