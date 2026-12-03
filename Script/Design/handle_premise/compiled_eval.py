"""预编译前提的快速求值与循环外不变量提升：供口上、事件、目标搜索与指令过滤复用。"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from Script.Config import game_config
from Script.Core import constant, constant_promise
from Script.Core.premise_compile import (
    PREMISE_KIND_NORMAL,
    PREMISE_KIND_WEIGHT,
    CompiledPremises,
    compile_premises,
)
from Script.Design.handle_premise.handle_premise_H import handle_self_now_gag
from Script.Design.handle_premise.handle_premise_sp_flag import (
    handle_unconscious_flag_4,
    handle_unconscious_flag_ge_1,
)
from Script.Modules.domains import activity

_GAG_EXEMPT_BEHAVIORS: frozenset[str] = frozenset(
    (
        constant.Behavior.GAG_ON,
        constant.Behavior.GAG_OFF,
        constant.SecondBehavior.GAG,
    )
)
""" 豁免口球拦截的行为集合 """

CvpEvaluator = Callable[[int, Sequence[str]], int]
""" 综合数值前提求值函数类型 """


@dataclass(frozen=True, slots=True)
class PremiseEvalContext:
    """单次扫描循环内不变的角色状态快照，避免在候选循环内重复读取口球与无意识状态。"""

    character_id: int
    target_id: int
    behavior_id: str
    unconscious_blocked: bool
    self_gagged: bool
    target_gagged: bool


def _behavior_has_arts_tag(behavior_id: str) -> bool:
    """判断行为是否带技艺标签，优先查预拆分的不可变标签集。"""
    tag_set = game_config.config_behavior_tags.get(behavior_id)
    if tag_set is not None:
        return "技艺" in tag_set
    return "技艺" in game_config.config_behavior[behavior_id].tag


def build_eval_context(
    character_id: int,
    target_id: int | None = None,
    behavior_id: str | None = None,
    *,
    unconscious_pass_flag: bool = False,
) -> PremiseEvalContext:
    """一次性计算单次前提扫描期间不变的目标、行为、无意识拦截与口球状态。"""
    resolved_target = (
        activity.target(character_id) if target_id is None else target_id
    )
    resolved_behavior = (
        activity.behavior(character_id).behavior_id
        if behavior_id is None
        else behavior_id
    )
    unconscious_blocked = False
    if (
        not unconscious_pass_flag
        and handle_unconscious_flag_ge_1(resolved_target)
        and not handle_unconscious_flag_4(resolved_target)
        and not _behavior_has_arts_tag(resolved_behavior)
    ):
        unconscious_blocked = True
    if resolved_behavior in _GAG_EXEMPT_BEHAVIORS:
        self_gagged = False
        target_gagged = False
    else:
        self_gagged = bool(handle_self_now_gag(character_id))
        target_gagged = (
            self_gagged
            if resolved_target == character_id
            else bool(handle_self_now_gag(resolved_target))
        )
    return PremiseEvalContext(
        character_id=character_id,
        target_id=resolved_target,
        behavior_id=resolved_behavior,
        unconscious_blocked=unconscious_blocked,
        self_gagged=self_gagged,
        target_gagged=target_gagged,
    )


def _has_unconscious_premise(compiled: CompiledPremises) -> bool:
    """判断前提集是否显式包含无意识相关前提。"""
    for item in compiled.items:
        if "unconscious" in item.name:
            return True
    return False


def eval_weight_from_premises(
    premises: Collection[str],
    character_id: int,
    calculated_premise_dict: dict[str, float],
    cvp_evaluator: CvpEvaluator,
    *,
    weight_all_to_1_flag: bool = False,
    unconscious_pass_flag: bool = False,
    eval_ctx: PremiseEvalContext | None = None,
) -> tuple[float, dict[str, float]]:
    """按预排序、预解析前提描述符计算总权重并更新前提缓存，保持随机消耗顺序一致。"""
    compiled = (
        premises
        if type(premises) is CompiledPremises
        else compile_premises(premises)
    )
    now_premise_data = (
        calculated_premise_dict if calculated_premise_dict else {}
    )
    if eval_ctx is None:
        target_id = activity.target(character_id)
        behavior_id = activity.behavior(character_id).behavior_id
        if (
            not unconscious_pass_flag
            and handle_unconscious_flag_ge_1(target_id)
            and not handle_unconscious_flag_4(target_id)
            and not _behavior_has_arts_tag(behavior_id)
            and not _has_unconscious_premise(compiled)
        ):
            return 0, now_premise_data
        if behavior_id not in _GAG_EXEMPT_BEHAVIORS:
            if "self_now_gag" not in compiled and handle_self_now_gag(
                character_id
            ):
                return 0, now_premise_data
            if "target_now_gag" not in compiled and handle_self_now_gag(
                target_id
            ):
                return 0, now_premise_data
    else:
        if eval_ctx.unconscious_blocked and not _has_unconscious_premise(
            compiled
        ):
            return 0, now_premise_data
        if (eval_ctx.self_gagged and "self_now_gag" not in compiled) or (
            eval_ctx.target_gagged and "target_now_gag" not in compiled
        ):
            return 0, now_premise_data

    now_weight: float = 0
    fixed_weight = 0
    registry = constant.handle_premise_data
    reg_version = getattr(registry, "version", -1)
    items = (
        compiled._bound_items
        if reg_version >= 0 and compiled._bound_version == reg_version
        else compiled.resolve(registry)
    )
    for item in items:
        name = item.name
        if name in now_premise_data:
            cached_weight = now_premise_data[name]
            if not cached_weight:
                return 0, now_premise_data
            now_weight += (
                1
                if (weight_all_to_1_flag and not item.is_high)
                else cached_weight
            )
            continue
        if item.kind == PREMISE_KIND_NORMAL:
            handler = item.handler
            if handler is not None:
                now_add_weight = handler(character_id)
                now_premise_data[name] = now_add_weight
            else:
                now_add_weight = 0
                now_premise_data[name] = 0
                print(f"\ndebug 前提{name}不存在，请检查前提是否正确\n")
        elif item.kind == PREMISE_KIND_WEIGHT:
            fixed_weight = item.fixed_weight
            continue
        else:
            now_add_weight = cvp_evaluator(character_id, item.cvp_parts)
            now_premise_data[name] = now_add_weight
        if now_add_weight:
            now_weight += (
                1
                if (weight_all_to_1_flag and not item.is_high)
                else now_add_weight
            )
        else:
            return 0, now_premise_data
    if now_weight > 0 and fixed_weight > 0:
        now_weight = fixed_weight
    return now_weight, now_premise_data


_SPECIAL_TALK_SPECS: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    (
        (
            constant_promise.Premise.SELF_TIME_STOP_ORGASM_RELAESE,
            constant_promise.Premise.TARGET_TIME_STOP_ORGASM_RELAESE,
        ),
        frozenset(
            (
                constant_promise.Premise.SELF_TIME_STOP_ORGASM_RELAESE,
                constant_promise.Premise.TARGET_TIME_STOP_ORGASM_RELAESE,
            )
        ),
    ),
    (
        (
            constant_promise.Premise.SELF_IS_PLAYER_DAUGHTER,
            constant_promise.Premise.TARGET_IS_PLAYER_DAUGHTER,
        ),
        frozenset(
            (
                constant_promise.Premise.SELF_IS_PLAYER_DAUGHTER,
                constant_promise.Premise.SELF_NOT_PLAYER_DAUGHTER,
            )
        ),
    ),
    (
        (constant_promise.Premise.H_IN_LOVE_HOTEL,),
        frozenset((constant_promise.Premise.H_IN_LOVE_HOTEL,)),
    ),
    (
        (constant_promise.Premise.H_IN_BATHROOM,),
        frozenset((constant_promise.Premise.H_IN_BATHROOM,)),
    ),
    (
        (
            constant_promise.Premise.NPC_ACTIVE_H,
            constant_promise.Premise.T_NPC_ACTIVE_H,
        ),
        frozenset(
            (
                constant_promise.Premise.NPC_ACTIVE_H,
                constant_promise.Premise.T_NPC_ACTIVE_H,
            )
        ),
    ),
    (
        (
            constant_promise.Premise.HIDDEN_SEX_MODE_GE_1,
            constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_GE_1,
        ),
        frozenset(
            (
                constant_promise.Premise.HIDDEN_SEX_MODE_GE_1,
                constant_promise.Premise.HIDDEN_SEX_MODE_1,
                constant_promise.Premise.HIDDEN_SEX_MODE_2,
                constant_promise.Premise.HIDDEN_SEX_MODE_3,
                constant_promise.Premise.HIDDEN_SEX_MODE_4,
                constant_promise.Premise.HIDDEN_SEX_MODE_1_OR_2,
                constant_promise.Premise.HIDDEN_SEX_MODE_3_OR_4,
                constant_promise.Premise.HIDDEN_SEX_MODE_1_OR_3,
                constant_promise.Premise.HIDDEN_SEX_MODE_2_OR_4,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_GE_1,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_1,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_2,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_3,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_4,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_1_OR_2,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_3_OR_4,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_1_OR_3,
                constant_promise.Premise.TARGET_HIDDEN_SEX_MODE_2_OR_4,
            )
        ),
    ),
    (
        (constant_promise.Premise.EXHIBITIONISM_SEX_MODE_GE_1,),
        frozenset(
            (
                constant_promise.Premise.EXHIBITIONISM_SEX_MODE_GE_1,
                constant_promise.Premise.EXHIBITIONISM_SEX_MODE_1,
                constant_promise.Premise.EXHIBITIONISM_SEX_MODE_2,
                constant_promise.Premise.EXHIBITIONISM_SEX_MODE_3,
                constant_promise.Premise.EXHIBITIONISM_SEX_MODE_4,
                constant_promise.Premise.TARGET_EXHIBITIONISM_SEX_MODE_GE_1,
                constant_promise.Premise.TARGET_EXHIBITIONISM_SEX_MODE_1,
                constant_promise.Premise.TARGET_EXHIBITIONISM_SEX_MODE_2,
                constant_promise.Premise.TARGET_EXHIBITIONISM_SEX_MODE_3,
                constant_promise.Premise.TARGET_EXHIBITIONISM_SEX_MODE_4,
            )
        ),
    ),
    (
        (constant_promise.Premise.GROUP_SEX_MODE_ON,),
        frozenset((constant_promise.Premise.GROUP_SEX_MODE_ON,)),
    ),
    (
        (
            constant_promise.Premise.IMPRISONMENT_1,
            constant_promise.Premise.T_IMPRISONMENT_1,
        ),
        frozenset(
            (
                constant_promise.Premise.IMPRISONMENT_1,
                constant_promise.Premise.T_IMPRISONMENT_1,
            )
        ),
    ),
)
""" 特殊口上权重加成的静态分组表：(触发前提名元组, 匹配前提不可变集合) """


def active_special_talk_groups(
    character_id: int,
) -> tuple[frozenset[str], ...]:
    """按当前角色状态收集生效的特殊权重前提组，供口上扫描循环复用。"""
    registry = constant.handle_premise_data
    active: list[frozenset[str]] = []
    for trigger_names, premise_group in _SPECIAL_TALK_SPECS:
        for name in trigger_names:
            handler = registry.get(name)
            if handler is not None and handler(character_id):
                active.append(premise_group)
                break
    return tuple(active)
