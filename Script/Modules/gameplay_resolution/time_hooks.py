"""
gameplay_resolution 时钟：两步 TimeElapse 连续演化、0 点 NewDay 与边界夹紧钩子
==============================================================================
游戏只有一个时钟，就是内核的 clock（游戏日历上的分钟数，game_time.now() 读它）。
随时间变化的数值直接由两步时间流逝结算：
- ClampTimeElapse（stop_at_boundary）：无条件将单步时间推进夹紧至最多 5 分钟，同时夹紧到
  下一个 0 点、最早到期的进行中委托与已知 NPC 提前结束时刻，保证休息/睡觉/淋浴等中途检查
  至少每 5 分钟执行一次，且 NewDay、外勤委托与预约时刻准时触发。
- TimeElapse（evolve_time）：clock 更新后，将每个在编存活角色从 ticked 连续演化到此刻，
  到点该提前结束的干员发 Interrupt，刷新外勤委托，让被吵醒的角色（needs.sleep_noise）
  同一步醒来（_wake_the_woken），更新 ticked，以 CommitDelta.cause == "time_elapse" 提交；
  未推进时间（clock <= ticked）时不写任何值。数值按分钟精确累加，怎样切段合计都一样。
- 时停中玩家 0 分钟行动时钟不前进，收尾时经 settle_time_stop_action 按名义时长补结算；
  其余行动已由 time_elapse 结算到此刻，actions.wrap_up 不再重复结算。
本模块不在顶层导入 gameplay_resolution 的模块：actions 先导入本模块，NewDay 排在事件表最前面。
NewDay、ArtsBreak、OrphanClass 为全局事件；先后由条件写明：别的事件等跨日结算（clock_settled），
给玩家排结束的事件等 ArtsBreak（arts_settled）。
"""

from collections.abc import Mapping
from fractions import Fraction
import sys
from types import FunctionType
from typing import Any, cast

from Script.Core import constant
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    activity,
    chara_life,
    commission,
    dirty,
    first_record,
    flags,
    h_state,
    identity,
    modes,
    needs,
    playthrough,
    pregnancy,
    scene_state,
    status,
    wardrobe,
)
from plugins import (
    character_predicate_index,
    expr,
    working_buffer as working,
)

PERIODIC_STOP_MINUTES = 5
""" 单步时间流逝的最大分钟数：无论场上是否安静，至少每 5 分钟止钟一次做连续演化与中途提前结束检查 """
TICKED = "ticked"
""" GameState 的全局键：上一次连续时间演化结算到的时钟（同 actions.TICKED） """
SETTLED_DAY = "settled_day"
""" GameState 的全局键：已跑过新一天结算的游戏日（同 actions.SETTLED_DAY） """

_TIRED_PER_MINUTE_NPC = Fraction(7, 72)
_URINE_PER_MINUTE = Fraction(4, 5)
_HUNGER_PER_MINUTE = Fraction(3, 4)
_MILK_PER_MINUTE = Fraction(3, 8)

_BEH_START = expr.FormulaExpr.map_attr(
    "char.activity.behavior", ("start_time",), 0
)
_BEH_DURATION = expr.FormulaExpr.map_attr(
    "char.activity.behavior", ("duration",), 0
)
_TRUE_ADD_TIME = expr.FormulaExpr.max(
    expr.FormulaExpr.const(0),
    expr.FormulaExpr.sub(
        expr.FormulaExpr.min(
            expr.FormulaExpr.add(_BEH_START, _BEH_DURATION),
            expr.FormulaExpr.attr("end"),
        ),
        expr.FormulaExpr.max(_BEH_START, expr.FormulaExpr.attr("start")),
    ),
)

FAST_NEEDS_COND = expr.BoolExpr.and_(
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("who", "0")),
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("global.ticked", None)),
    expr.BoolExpr.cmp(
        "eq",
        expr.FormulaExpr.attr("global.ticked"),
        expr.FormulaExpr.attr("start"),
    ),
    expr.BoolExpr.cmp(
        "eq",
        expr.FormulaExpr.attr("clock"),
        expr.FormulaExpr.attr("end"),
    ),
    expr.BoolExpr.map_has_attr_key("global.identity.characters", "who"),
    expr.BoolExpr.not_(expr.BoolExpr.attr_eq("char.activity.dead", True)),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_eq("char.activity.behavior", ("start_time",), None)
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_in(
            "char.activity.behavior",
            ("behavior_id",),
            (constant.Behavior.REST, constant.Behavior.SLEEP),
        )
    ),
    expr.BoolExpr.cmp(
        "le",
        expr.FormulaExpr.map_attr("char.body.needs", ("drunk",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.cmp(
        "gt",
        expr.FormulaExpr.map_attr("char.body.needs", ("hit_max",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.cmp(
        "gt",
        expr.FormulaExpr.map_attr("char.body.needs", ("mana_max",), 0),
        expr.FormulaExpr.const(0),
    ),
    expr.BoolExpr.not_(
        expr.BoolExpr.map_eq(
            "global.save.settings", (playthrough.DIFFICULTY, "11"), None
        )
    ),
    expr.BoolExpr.cmp("gt", _TRUE_ADD_TIME, expr.FormulaExpr.const(0)),
)
""" 干员连续生理需求编译快路径判定条件（与 evolve_time Python 慢路径严格互斥） """

_TIRED_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="tired",
    formula=expr.FormulaExpr.mul(
        _TRUE_ADD_TIME,
        expr.FormulaExpr.const(_TIRED_PER_MINUTE_NPC),
        expr.FormulaExpr.if_else(
            expr.BoolExpr.map_eq("char.chara.flags", ("aromatherapy",), 8),
            expr.FormulaExpr.const(Fraction(4, 5)),
            expr.FormulaExpr.const(1),
        ),
    ),
    condition=expr.BoolExpr.and_(
        FAST_NEEDS_COND,
        expr.BoolExpr.not_(
            expr.BoolExpr.attr_eq("global.mode.time_stop", True)
        ),
    ),
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=160,
    skip_unchanged=True,
    op="patch",
)

_URINE_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="urine",
    formula=expr.FormulaExpr.mul(
        expr.FormulaExpr.jitter(
            expr.FormulaExpr.mul(
                _TRUE_ADD_TIME, expr.FormulaExpr.const(_URINE_PER_MINUTE)
            ),
            80,
            120,
            "urine",
        ),
        expr.FormulaExpr.div(
            expr.FormulaExpr.map_attr(
                "global.save.settings", (playthrough.DIFFICULTY, "11"), 2
            ),
            expr.FormulaExpr.const(2),
        ),
    ),
    condition=FAST_NEEDS_COND,
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=300,
    skip_unchanged=True,
    op="patch",
)

_HIT_ADJUST = expr.FormulaExpr.sub(
    expr.FormulaExpr.const(2),
    expr.FormulaExpr.div(
        expr.FormulaExpr.floor(
            expr.FormulaExpr.map_attr("char.body.needs", ("hit",), 0)
        ),
        expr.FormulaExpr.map_attr("char.body.needs", ("hit_max",), 1),
    ),
)

_MANA_ADJUST = expr.FormulaExpr.sub(
    expr.FormulaExpr.const(2),
    expr.FormulaExpr.div(
        expr.FormulaExpr.floor(
            expr.FormulaExpr.map_attr("char.body.needs", ("mana",), 0)
        ),
        expr.FormulaExpr.map_attr("char.body.needs", ("mana_max",), 1),
    ),
)

_HUNGER_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="hunger",
    formula=expr.FormulaExpr.mul(
        expr.FormulaExpr.jitter(
            expr.FormulaExpr.mul(
                _TRUE_ADD_TIME, expr.FormulaExpr.const(_HUNGER_PER_MINUTE)
            ),
            80,
            120,
            "hunger",
        ),
        _HIT_ADJUST,
        _MANA_ADJUST,
    ),
    condition=FAST_NEEDS_COND,
    scope="character",
    mode="add",
    round_mode="exact",
    max_value=240,
    skip_unchanged=True,
    op="patch",
)

_MILK_RULE = expr.ChangeRule(
    key=needs.KEY,
    field="milk",
    formula=expr.FormulaExpr.min(
        expr.FormulaExpr.add(
            expr.FormulaExpr.map_attr("char.body.needs", ("milk",), 0),
            expr.FormulaExpr.jitter(
                expr.FormulaExpr.mul(
                    _TRUE_ADD_TIME, expr.FormulaExpr.const(_MILK_PER_MINUTE)
                ),
                80,
                120,
                "milk",
            ),
        ),
        expr.FormulaExpr.map_attr("char.body.pregnancy", ("milk_max",), 200),
    ),
    condition=expr.BoolExpr.and_(
        FAST_NEEDS_COND,
        expr.BoolExpr.map_present("char.abilities.talent", ("27",)),
    ),
    scope="character",
    mode="value",
    round_mode="exact",
    skip_unchanged=True,
    op="patch",
)

FAST_NEEDS_RULES: tuple[expr.ChangeRule, ...] = (
    _TIRED_RULE,
    _URINE_RULE,
    _HUNGER_RULE,
    _MILK_RULE,
)
""" 干员生理需求编译演化规则集（tired / urine / hunger / milk） """

_FAST_NEEDS_HOOK = expr.compile_time_elapse_hook(
    FAST_NEEDS_RULES,
    name="time_hooks.fast_needs",
)
""" 干员生理需求原生时间演化钩子句柄（紧随 evolve_time 注册） """

PRED_SLOW_NEEDS_BEH = "time_hooks.slow_needs_beh"
""" 稀疏谓词：处于休息/睡眠等需走 Python 慢路径行为的干员 """
PRED_SLOW_NEEDS_DRUNK = "time_hooks.slow_needs_drunk"
""" 稀疏谓词：处于醉酒或体力/气力上限异常需走 Python 慢路径的干员 """
PRED_ACTIVE_SEMEN = "time_hooks.active_semen"
""" 稀疏谓词：存在待结算精液流动，或口腔（8）/肠道（15）存在大于 0 待吸收精液的干员 """
PRED_CONSCIOUS = "time_hooks.conscious_candidate"
""" 稀疏谓词：静态满足有意识连续结算候选条件的干员 """
PRED_PERSISTENT = "time_hooks.persistent_state"
""" 稀疏谓词：存在已启用且带截止时间身体佩戴道具的角色 """
PRED_EARLY_END = "time_hooks.early_end_candidate"
""" 稀疏谓词：静态满足提前结束检查候选条件的干员 """
PRED_ORPHAN_TARGET = "time_hooks.orphan_target"
""" 稀疏谓词：当前交互对象不在角色身份表中的干员 """
PRED_SPECIAL_TALENT_DUE = "time_hooks.special_talent_due"
""" 稀疏谓词：满足任一项随时自动特殊素质结算条件的活跃角色 """
PRED_IS_H_NPC = "time_hooks.is_h_npc"
""" 稀疏谓词：当前处于 H 模式的非玩家干员 """
PRED_UNCONSCIOUS_NPC = "time_hooks.unconscious_npc"
""" 稀疏谓词：当前处于无意识状态的非玩家干员 """
PRED_SLEEPING_NPC = "time_hooks.sleeping_npc"
""" 稀疏谓词：当前正在睡眠的非玩家干员 """
PRED_MASTURBATING_NPC = "time_hooks.masturbating_npc"
""" 稀疏谓词：当前正在自慰的非玩家干员 """
PRED_NONZERO_STATUS = "time_hooks.nonzero_status"
""" 稀疏谓词：body.status 中存在任意非零状态值的非玩家干员 """
PRED_BECOME_TIRED_DUE = "time_hooks.become_tired_due"
""" 稀疏谓词：非死亡、体力不大于 1 且尚未标记疲劳的非玩家干员 """
PRED_SLEEP_PILLS = "time_hooks.sleep_pills"
""" 稀疏谓词：当前存在安眠药生效状态的非玩家干员 """

_TIME_HOOKS_PREDICATES: tuple[str, ...] = (
    PRED_SLOW_NEEDS_BEH,
    PRED_SLOW_NEEDS_DRUNK,
    PRED_ACTIVE_SEMEN,
    PRED_CONSCIOUS,
    PRED_PERSISTENT,
    PRED_EARLY_END,
    PRED_ORPHAN_TARGET,
    PRED_SPECIAL_TALENT_DUE,
    PRED_IS_H_NPC,
    PRED_UNCONSCIOUS_NPC,
    PRED_SLEEPING_NPC,
    PRED_MASTURBATING_NPC,
    PRED_NONZERO_STATUS,
    PRED_BECOME_TIRED_DUE,
    PRED_SLEEP_PILLS,
)
""" time_hooks 自身注册的全部稀疏谓词名，用于校验当前快照代次是否齐全 """

_FIRST_PART_SEX_KEYS_FALLBACK = ("6", "7", "8", "9")
""" UI-free 内核子进程无法导入 Script.Settle 时使用的破处部位键回退常量 """
_SHOWER_HOURS_FALLBACK = frozenset((20, 21, 22, 23))
""" UI-free 内核子进程无法导入 Script.Design 时使用的洗澡提前结束时段回退常量 """
_STUDENT_WORK_TYPE_FALLBACK = 152
""" UI-free 内核子进程无法导入 education_constant 时使用的学生工作类型回退常量 """
_work_or_ent_cache: tuple[int, frozenset[str]] | None = None


def _pred_slow_needs_beh(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    beh = ch.data.get(activity.BEHAVIOR)
    if not isinstance(beh, Mapping):
        return False
    bid = beh.get("behavior_id", "share_blankly")
    return bid == constant.Behavior.REST or bid == constant.Behavior.SLEEP


def _pred_slow_needs_drunk(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_needs_raw = ch.data.get(needs.KEY)
    if not isinstance(ch_needs_raw, Mapping):
        return True
    ch_needs = cast(Mapping[str, Any], ch_needs_raw)
    return (
        ch_needs.get("drunk", 0) > 0
        or ch_needs.get("hit_max", 0) <= 0
        or ch_needs.get("mana_max", 0) <= 0
    )


def _pred_active_semen(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_dirty = ch.data.get(dirty.KEY)
    if not isinstance(ch_dirty, Mapping):
        return False
    if ch_dirty.get("semen_flow"):
        return True
    bs = ch_dirty.get("body_semen")
    if not isinstance(bs, Mapping):
        return False
    e8 = bs.get("8")
    if (
        isinstance(e8, (tuple, list))
        and e8
        and isinstance(e8[0], (int, Fraction))
        and e8[0] > 0
    ):
        return True
    e15 = bs.get("15")
    return (
        isinstance(e15, (tuple, list))
        and bool(e15)
        and isinstance(e15[0], (int, Fraction))
        and e15[0] > 0
    )


def _pred_conscious(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    """UI-free 静态预筛：已载入 realtime_settle 时复用其部位键定义，未载入时使用回退常量。"""
    ch_data = ch.data
    ch_flags = ch_data.get(flags.KEY)
    if isinstance(ch_flags, Mapping):
        flags_map = cast(Mapping[str, Any], ch_flags)
        if (
            flags_map.get("exhibitionism_sex_mode", 0) > 0
            or flags_map.get("imprisonment")
            or flags_map.get("is_h")
            or flags_map.get("hidden_sex_mode", 0) > 0
        ):
            return True
    ch_dirty = ch_data.get(dirty.KEY)
    if isinstance(ch_dirty, Mapping) and ch_dirty.get("a_clean") in (1, 3):
        return True
    ch_h_state = ch_data.get(h_state.KEY)
    if isinstance(ch_h_state, Mapping):
        h_map = cast(Mapping[str, Any], ch_h_state)
        if h_map.get("bondage", 0) > 0 or h_map.get("h_in_bathroom"):
            return True
    ch_first = ch_data.get(first_record.KEY)
    if isinstance(ch_first, Mapping):
        fpsd = ch_first.get("first_part_sex_dict")
        if isinstance(fpsd, Mapping):
            rs_mod = sys.modules.get("Script.Settle.realtime_settle")
            part_keys = getattr(
                rs_mod, "_FIRST_PART_SEX_KEYS", _FIRST_PART_SEX_KEYS_FALLBACK
            )
            for part_k in part_keys:
                if fpsd.get(part_k) is not None:
                    return True
    ch_cloth = ch_data.get(wardrobe.KEY)
    if not isinstance(ch_cloth, Mapping):
        return True
    cw = ch_cloth.get("cloth_wear")
    return not isinstance(cw, Mapping) or not cw.get("6") or not cw.get("9")


def _pred_persistent(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_h = ch.data.get(h_state.KEY)
    if not isinstance(ch_h, Mapping):
        return False
    body_item = ch_h.get("body_item")
    if not isinstance(body_item, Mapping):
        return False
    return any(
        isinstance(entry, (tuple, list))
        and len(entry) >= 2
        and entry[0]
        and entry[1] is not None
        for entry in body_item.values()
    )


def _pred_early_end(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    """
    UI-free 静态预筛：优先复用已载入的 education_constant 与 handle_npc_ai 定义，
    仅在 UI-free 内核测试未载入上层模块时保守回退至本地常量与配置查询。
    """
    global _work_or_ent_cache
    ch_data = ch.data
    ec_mod = sys.modules.get(
        "Script.System.Education_System.education_constant"
    )
    student_work_type = getattr(
        ec_mod, "STUDENT_WORK_TYPE", _STUDENT_WORK_TYPE_FALLBACK
    )
    if ch_data.get(chara_life.work_type.key, 0) == student_work_type:
        return True
    beh_map = ch_data.get(activity.BEHAVIOR)
    if not isinstance(beh_map, Mapping):
        return False
    beh_id = beh_map.get("behavior_id", "share_blankly")
    if beh_id == constant.Behavior.REST or beh_id == constant.Behavior.SLEEP:
        return True
    ch_flags = ch_data.get(flags.KEY)
    if isinstance(ch_flags, Mapping) and ch_flags.get("shower"):
        return False
    ai_mod = sys.modules.get("Script.Design.handle_npc_ai")
    shower_hours = getattr(ai_mod, "_SHOWER_HOURS", _SHOWER_HOURS_FALLBACK)
    beh_start = beh_map.get("start_time")
    if (
        not isinstance(beh_start, int)
        or ((beh_start // 60) % 24) not in shower_hours
    ):
        return False
    get_work_or_ent = (
        getattr(ai_mod, "_get_work_or_ent_behaviors", None)
        if ai_mod is not None
        else None
    )
    if callable(get_work_or_ent):
        work_or_ent = cast(frozenset[str], get_work_or_ent())
        if work_or_ent:
            return beh_id in work_or_ent
    gc_mod = sys.modules.get("Script.Config.game_config")
    cfg_beh = (
        getattr(gc_mod, "config_behavior", None) if gc_mod is not None else None
    )
    if isinstance(cfg_beh, Mapping) and cfg_beh:
        cfg_len = len(cfg_beh)
        if _work_or_ent_cache is None or _work_or_ent_cache[0] != cfg_len:
            _work_or_ent_cache = (
                cfg_len,
                frozenset(
                    bid
                    for bid, bdata in cfg_beh.items()
                    if "工作" in bdata.tag or "娱乐" in bdata.tag
                ),
            )
        return beh_id in _work_or_ent_cache[1]
    return True


def _pred_orphan_target(
    _who: str, ch: core.Character, game: core.GameState
) -> bool:
    id_tbl = game.data.get(identity.KEY)
    if not isinstance(id_tbl, Mapping):
        return False
    target_id = ch.data.get(activity.TARGET, 0)
    return str(target_id) not in id_tbl


_CUMFLATION_PARTS = ("6", "7", "8", "15")


def _pred_special_talent_due(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    """UI-free 稀疏预筛：仅当精液膨腹、饮精绝顶、涨奶罩杯或酒量素质可能触发变化时返回 True。"""
    ch_data = ch.data
    talent_raw = ch_data.get(abilities.TALENT)
    talent: Mapping[str, Any] = (
        talent_raw if isinstance(talent_raw, Mapping) else {}
    )
    exp_raw = ch_data.get(abilities.EXPERIENCE)
    exp: Mapping[str, Any] = exp_raw if isinstance(exp_raw, Mapping) else {}

    if not talent.get("31") and exp.get("111", 0) >= 50:
        return True

    drink_exp = exp.get("94", 0)
    if drink_exp >= 30:
        if talent.get("360"):
            return True
        if drink_exp >= 100 and talent.get("353"):
            return True
        if drink_exp >= 300 and not talent.get("354"):
            return True

    has_cumflation = bool(talent.get("32"))
    abdomen_semen: int | Fraction = 0
    ch_dirty = ch_data.get(dirty.KEY)
    if isinstance(ch_dirty, Mapping):
        bs = ch_dirty.get("body_semen")
        if isinstance(bs, Mapping):
            for part_key in _CUMFLATION_PARTS:
                entry = bs.get(part_key)
                if (
                    isinstance(entry, (tuple, list))
                    and entry
                    and isinstance(entry[0], (int, Fraction))
                ):
                    abdomen_semen += entry[0]
    if (abdomen_semen >= 6000) != has_cumflation:
        return True

    lactating = bool(talent.get("27"))
    preg_raw = ch_data.get(pregnancy.KEY)
    preg: Mapping[str, Any] = preg_raw if isinstance(preg_raw, Mapping) else {}
    lact_flag = bool(preg.get("lactation_flag", False))
    if lactating or lact_flag:
        milk_max = preg.get("milk_max", 200)
        if not isinstance(milk_max, (int, Fraction)) or milk_max <= 0:
            milk_max = 200
        needs_raw = ch_data.get(needs.KEY)
        milk_raw = (
            needs_raw.get("milk", 0) if isinstance(needs_raw, Mapping) else 0
        )
        milk: int | Fraction = (
            milk_raw if isinstance(milk_raw, (int, Fraction)) else 0
        )
        if (
            lactating
            and not lact_flag
            and milk > 0
            and milk * 100 >= milk_max * 79
        ):
            return True
        if lact_flag and (not lactating or milk * 100 <= milk_max * 80):
            return True
    return False


def _pred_is_h_npc(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_flags = ch.data.get(flags.KEY)
    return isinstance(ch_flags, Mapping) and bool(ch_flags.get("is_h"))


def _pred_unconscious_npc(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_flags = ch.data.get(flags.KEY)
    return isinstance(ch_flags, Mapping) and bool(ch_flags.get("unconscious_h"))


def _pred_sleeping_npc(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    beh = ch.data.get(activity.BEHAVIOR)
    return (
        isinstance(beh, Mapping)
        and beh.get("behavior_id") == constant.Behavior.SLEEP
    )


def _pred_masturbating_npc(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    beh = ch.data.get(activity.BEHAVIOR)
    return (
        isinstance(beh, Mapping)
        and beh.get("behavior_id") == constant.Behavior.MASTUREBATE
    )


def _pred_nonzero_status(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    st_raw = ch.data.get(status.KEY)
    return isinstance(st_raw, Mapping) and any(bool(v) for v in st_raw.values())


def _pred_become_tired_due(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_data = ch.data
    if ch_data.get(activity.DEAD, False):
        return False
    raw_needs = ch_data.get(needs.KEY)
    hit = raw_needs.get("hit", 0) if isinstance(raw_needs, Mapping) else 0
    if isinstance(hit, (int, Fraction)) and hit > 1:
        return False
    raw_flags = ch_data.get(flags.KEY)
    return not (
        isinstance(raw_flags, Mapping) and bool(raw_flags.get("tired", False))
    )


def _pred_sleep_pills(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_h = ch.data.get(h_state.KEY)
    if not isinstance(ch_h, Mapping):
        return False
    bi = ch_h.get("body_item")
    if not isinstance(bi, Mapping):
        return False
    entry = bi.get("9")
    return isinstance(entry, (tuple, list)) and bool(entry) and bool(entry[0])


character_predicate_index.register_group(
    (
        character_predicate_index.PredicateSpec(
            name=PRED_SLOW_NEEDS_BEH,
            predicate=_pred_slow_needs_beh,
            char_keys=(activity.BEHAVIOR,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_SLOW_NEEDS_DRUNK,
            predicate=_pred_slow_needs_drunk,
            char_keys=(needs.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_ACTIVE_SEMEN,
            predicate=_pred_active_semen,
            char_keys=(dirty.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_CONSCIOUS,
            predicate=_pred_conscious,
            char_keys=(
                flags.KEY,
                dirty.KEY,
                h_state.KEY,
                first_record.KEY,
                wardrobe.KEY,
            ),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_PERSISTENT,
            predicate=_pred_persistent,
            char_keys=(h_state.KEY,),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_EARLY_END,
            predicate=_pred_early_end,
            char_keys=(chara_life.work_type.key, activity.BEHAVIOR, flags.KEY),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_ORPHAN_TARGET,
            predicate=_pred_orphan_target,
            char_keys=(activity.TARGET,),
            global_keys=(identity.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_SPECIAL_TALENT_DUE,
            predicate=_pred_special_talent_due,
            char_keys=(
                abilities.TALENT,
                abilities.EXPERIENCE,
                dirty.KEY,
                needs.KEY,
                pregnancy.KEY,
            ),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_IS_H_NPC,
            predicate=_pred_is_h_npc,
            char_keys=(flags.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_UNCONSCIOUS_NPC,
            predicate=_pred_unconscious_npc,
            char_keys=(flags.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_SLEEPING_NPC,
            predicate=_pred_sleeping_npc,
            char_keys=(activity.BEHAVIOR,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_MASTURBATING_NPC,
            predicate=_pred_masturbating_npc,
            char_keys=(activity.BEHAVIOR,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_NONZERO_STATUS,
            predicate=_pred_nonzero_status,
            char_keys=(status.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_BECOME_TIRED_DUE,
            predicate=_pred_become_tired_due,
            char_keys=(needs.KEY, flags.KEY, activity.DEAD),
            exclude_ids=("0",),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_SLEEP_PILLS,
            predicate=_pred_sleep_pills,
            char_keys=(h_state.KEY,),
            exclude_ids=("0",),
            order_key=int,
        ),
    )
)

_orig_aotu_change: Any = None
_orig_true_add_time: Any = None
_orig_persistent_state: Any = None
_orig_early_end: Any = None
_orig_student_leave: Any = None


def _is_orig_fn(fn: Any, module: str, qualname: str) -> bool:
    return (
        type(fn) is FunctionType
        and fn.__module__ == module
        and fn.__qualname__ == qualname
    )


def _has_urine_difficulty_setting(global_data: Mapping[str, Any]) -> bool:
    settings_tbl = global_data.get(playthrough.SETTINGS)
    if not isinstance(settings_tbl, Mapping):
        return False
    diff_tbl = settings_tbl.get(playthrough.DIFFICULTY)
    if not isinstance(diff_tbl, Mapping):
        return False
    return diff_tbl.get("11") is not None


@core.output_hook(core.reset)
def mark_clock(game: core.GameState) -> core.GameState:
    """
    kernel.Reset 的输出钩子：换进来的 GameState 没有 ticked / settled_day 时（没有这两项的旧内核状态），
    从它的时钟记起
    Keyword arguments:
    game -- 新的 GameState
    Return arguments:
    GameState -- 带上两项的 GameState
    """
    if TICKED in game.data and SETTLED_DAY in game.data:
        return game
    updates: dict[str, core.JSON] = {}
    if TICKED not in game.data:
        updates[TICKED] = game.clock
    if SETTLED_DAY not in game.data:
        updates[SETTLED_DAY] = game_time.day(game.clock)
    return core.with_data(game, updates)


def _ticked(game: core.GameState) -> int:
    """
    上一次连续时间演化结算到的时钟
    Keyword arguments:
    game -- GameState
    Return arguments:
    int -- 内核时钟上的分钟数
    """
    return cast(int, game.data[TICKED])


def _settled_day(game: core.GameState) -> int:
    """
    已跑过新一天结算的游戏日
    Keyword arguments:
    game -- GameState
    Return arguments:
    int -- 游戏日序号（game_time.day）
    """
    return cast(int, game.data[SETTLED_DAY])


def _wake_the_woken() -> None:
    """时间结算里被吵醒的角色（needs.sleep_noise）在这一步醒来：按角色id依次结算，取出各自的记录"""
    woken = needs.noise_woken()
    if not woken:
        return
    from Script.Design import handle_npc_ai_in_h

    for cid in sorted(woken):
        handle_npc_ai_in_h.wake_by_noise(needs.take_woken(cid), cid)


def settle_time_stop_action() -> None:
    """
    时停中玩家 0 分钟行动收尾时的名义时长结算：
    时钟未推进（未经过 time_elapse），按 activity.behavior 的名义分钟数结算玩家随时间变化的数值与持续状态，
    被吵醒的角色随即醒来
    """
    game = core.state()
    if not modes.time_stop(game):
        return
    character_data = identity.get(0, game)
    if character_data is None or activity.dead(character_data.cid):
        return
    behavior = activity.behavior(0)
    if (
        game_time.minutes(behavior.start_time) == game.clock
        and behavior.duration > 0
    ):
        from Script.Settle import realtime_settle

        since_dt = game_time.at(game.clock)
        until_dt = game_time.at(game.clock + behavior.duration)
        realtime_settle.character_aotu_change_value(0, until_dt, since_dt)
        realtime_settle.change_character_persistent_state(0)
        _wake_the_woken()


def _true_add_time_for_char(
    ch_data: Mapping[str, Any], since: int, clock: int
) -> int:
    beh_map = ch_data.get(activity.BEHAVIOR)
    if not isinstance(beh_map, Mapping):
        return 0
    beh_start = beh_map.get("start_time")
    if not isinstance(beh_start, int):
        return 0
    beh_dur = beh_map.get("duration", 0)
    t_start = beh_start if beh_start > since else since
    beh_end = beh_start + (beh_dur if isinstance(beh_dur, int) else 0)
    t_end = beh_end if beh_end < clock else clock
    return t_end - t_start if t_end > t_start else 0


@core.output_hook(core.time_elapse)
def evolve_time(effects: core.Effects) -> core.Effects:
    """
    kernel.TimeElapse 的输出钩子：时钟从 ticked 推进到当前 clock 后，
    把每个在编存活角色从 ticked 连续演化到此刻；常规清醒干员的生理需求交由紧随其后的
    原生编译钩子 time_hooks.fast_needs 批量结算，本钩子借助 character_predicate_index
    仅遍历稀疏激活桶中的慢路径角色、精液流动、有意识辅助、佩戴道具与提前结束候选，
    最后刷新外勤委托、结算吵醒并更新 ticked 水位。
    未推进时间（clock <= ticked）时不做任何写入，原样返回已有效果
    Keyword arguments:
    effects -- 内层 TimeElapse 钩子已产出的效果
    Return arguments:
    Effects -- 合并后的效果（原有效果、提前结束打断与 ticked 水位更新）
    """
    global _orig_aotu_change, _orig_true_add_time
    global _orig_persistent_state, _orig_early_end, _orig_student_leave

    game = core.state()
    since = _ticked(game)
    clock = game.clock
    if clock <= since:
        return effects
    from Script.Design import handle_npc_ai, handle_premise
    from Script.Settle import realtime_settle
    from Script.System.Education_System import class_ai
    from Script.System.Field_Commission_System import field_commission_function

    aotu_fn = realtime_settle.character_aotu_change_value
    true_add_fn = realtime_settle.get_true_add_time
    pers_fn = realtime_settle.change_character_persistent_state
    early_fn = handle_npc_ai.early_end
    student_leave_fn = class_ai.get_student_leave_time

    if _orig_aotu_change is None and _is_orig_fn(
        aotu_fn, "Script.Settle.realtime_settle", "character_aotu_change_value"
    ):
        _orig_aotu_change = aotu_fn
    if _orig_true_add_time is None and _is_orig_fn(
        true_add_fn, "Script.Settle.realtime_settle", "get_true_add_time"
    ):
        _orig_true_add_time = true_add_fn
    if _orig_persistent_state is None and _is_orig_fn(
        pers_fn,
        "Script.Settle.realtime_settle",
        "change_character_persistent_state",
    ):
        _orig_persistent_state = pers_fn
    if _orig_early_end is None and _is_orig_fn(
        early_fn, "Script.Design.handle_npc_ai", "early_end"
    ):
        _orig_early_end = early_fn
    if _orig_student_leave is None and _is_orig_fn(
        student_leave_fn,
        "Script.System.Education_System.class_ai",
        "get_student_leave_time",
    ):
        _orig_student_leave = student_leave_fn

    patched_settle = (
        aotu_fn is not _orig_aotu_change
        or true_add_fn is not _orig_true_add_time
    )
    patched_persistent = pers_fn is not _orig_persistent_state
    patched_early_end = (
        early_fn is not _orig_early_end
        or student_leave_fn is not _orig_student_leave
    )

    identity_table_raw = game.data.get(identity.KEY)
    identity_table: Mapping[str, Any] = (
        identity_table_raw if isinstance(identity_table_raw, Mapping) else {}
    )
    by_room_raw = core.index_value(game, scene_state.BY_ROOM)
    by_room: Mapping[str, Any] | None = (
        by_room_raw if isinstance(by_room_raw, Mapping) else None
    )

    window = core.current_time_window()
    indexed = all(
        character_predicate_index.is_indexed(game, name)
        for name in _TIME_HOOKS_PREDICATES
    )
    use_sparse_fast = (
        not patched_settle
        and indexed
        and window is not None
        and window[0] == since
        and window[1] == clock
        and _has_urine_difficulty_setting(game.data)
    )

    now_dt = game_time.at(clock)
    since_dt = game_time.at(since)
    stops: list[core.Effect] = []
    characters = game.characters

    slow_set: set[str] = set()
    if use_sparse_fast:
        slow_beh = (
            character_predicate_index.members(game, PRED_SLOW_NEEDS_BEH) or ()
        )
        slow_drunk = (
            character_predicate_index.members(game, PRED_SLOW_NEEDS_DRUNK) or ()
        )
        slow_set.update(slow_beh)
        slow_set.update(slow_drunk)
        active_semen_keys = (
            character_predicate_index.members(game, PRED_ACTIVE_SEMEN) or ()
        )
        if active_semen_keys:
            for key in active_semen_keys:
                if key in slow_set or key not in identity_table:
                    continue
                ch = characters.get(key)
                if ch is None:
                    continue
                if activity.dead(int(key)):
                    continue
                ch_data = cast(Mapping[str, Any], ch.data)
                if _true_add_time_for_char(ch_data, since, clock) > 0:
                    use_sparse_fast = False
                    break

    if not use_sparse_fast:
        if _FAST_NEEDS_HOOK.enabled:
            _FAST_NEEDS_HOOK.set_enabled(False)
        for key in sorted(characters, key=int):
            if key not in identity_table:
                continue
            ch = characters[key]
            character_id = int(key)
            if activity.dead(character_id):
                continue
            aotu_fn(character_id, now_dt, since_dt)
            ch_h_state = cast(
                Mapping[str, Any] | None, working.get(key, h_state.KEY)
            )
            if patched_persistent or realtime_settle.may_need_persistent_state(
                ch_h_state
            ):
                pers_fn(character_id)
            if character_id:
                act = ch.action
                if (
                    act.status is core.ActionStatus.IN_PROGRESS
                    and act.end_time > clock
                ):
                    if patched_early_end:
                        if early_fn(character_id):
                            stops.append(core.Interrupt(key))
                    else:
                        beh_map = cast(
                            Mapping[str, Any] | None,
                            working.get(key, activity.BEHAVIOR),
                        )
                        beh_start = (
                            beh_map.get("start_time")
                            if beh_map is not None
                            else None
                        )
                        beh_id = (
                            beh_map.get("behavior_id", "share_blankly")
                            if beh_map is not None
                            else "share_blankly"
                        )
                        ch_flags = cast(
                            Mapping[str, Any] | None,
                            working.get(key, flags.KEY),
                        )
                        if handle_npc_ai.may_need_early_end(
                            cast(Mapping[str, Any], ch.data),
                            beh_id,
                            beh_start,
                            ch_flags,
                            clock,
                        ) and early_fn(character_id):
                            stops.append(core.Interrupt(key))
        field_commission_function.update_field_commission()
        _wake_the_woken()
        return (*effects, *stops, core.StateChange(None, TICKED, since, clock))

    if not _FAST_NEEDS_HOOK.enabled:
        _FAST_NEEDS_HOOK.set_enabled(True)

    orphan_keys = (
        character_predicate_index.members(game, PRED_ORPHAN_TARGET) or ()
    )
    conscious_keys = (
        character_predicate_index.members(game, PRED_CONSCIOUS) or ()
    )
    pers_keys = character_predicate_index.members(game, PRED_PERSISTENT) or ()
    early_keys = character_predicate_index.members(game, PRED_EARLY_END) or ()

    pers_set: set[str] = set(pers_keys)
    early_set: set[str] = set(early_keys)

    if "0" in characters and "0" in identity_table:
        if not activity.dead(0):
            aotu_fn(0, now_dt, since_dt)
            ch0_h_state = cast(
                Mapping[str, Any] | None, working.get("0", h_state.KEY)
            )
            if patched_persistent or realtime_settle.may_need_persistent_state(
                ch0_h_state
            ):
                pers_fn(0)

    for key in orphan_keys:
        if key in slow_set or key not in identity_table:
            continue
        if key not in characters:
            continue
        cid = int(key)
        if not activity.dead(cid):
            activity.set_target(cid, cid)

    npc_work = (
        {k for k in characters if k != "0"}
        if (patched_persistent or patched_early_end)
        else (slow_set | (pers_set - {"0"}) | early_set)
    )
    if npc_work:
        for key in sorted(npc_work, key=int):
            if key not in identity_table:
                continue
            ch = characters.get(key)
            if ch is None:
                continue
            cid = int(key)
            if activity.dead(cid):
                continue
            ch_data = cast(Mapping[str, Any], ch.data)
            if key in slow_set:
                aotu_fn(cid, now_dt, since_dt)
            ch_h_state = cast(
                Mapping[str, Any] | None, working.get(key, h_state.KEY)
            )
            if patched_persistent or realtime_settle.may_need_persistent_state(
                ch_h_state
            ):
                pers_fn(cid)
            act = ch.action
            if (
                act.status is core.ActionStatus.IN_PROGRESS
                and act.end_time > clock
            ):
                if patched_early_end:
                    if early_fn(cid):
                        stops.append(core.Interrupt(key))
                else:
                    beh_map = cast(
                        Mapping[str, Any] | None,
                        working.get(key, activity.BEHAVIOR),
                    )
                    beh_start = (
                        beh_map.get("start_time")
                        if beh_map is not None
                        else None
                    )
                    beh_id = (
                        beh_map.get("behavior_id", "share_blankly")
                        if beh_map is not None
                        else "share_blankly"
                    )
                    ch_flags = cast(
                        Mapping[str, Any] | None,
                        working.get(key, flags.KEY),
                    )
                    if handle_npc_ai.may_need_early_end(
                        ch_data, beh_id, beh_start, ch_flags, clock
                    ) and early_fn(cid):
                        stops.append(core.Interrupt(key))

    field_commission_function.update_field_commission()
    _wake_the_woken()

    mutated_fast: set[str] = set()
    for watched_key in (
        needs.KEY,
        activity.BEHAVIOR,
        activity.DEAD,
        activity.POSITION,
        flags.KEY,
        pregnancy.KEY,
        abilities.TALENT,
        h_state.KEY,
        dirty.KEY,
        wardrobe.KEY,
        first_record.KEY,
    ):
        for k in working.pending_values(watched_key):
            if (
                k is not None
                and k != "0"
                and k not in slow_set
                and k in characters
                and k in identity_table
            ):
                mutated_fast.add(k)

    if mutated_fast:
        _FAST_NEEDS_HOOK.set_enabled(False)
        stopped_keys = {
            eff.who for eff in stops if isinstance(eff, core.Interrupt)
        }
        for key in sorted(characters, key=int):
            if key == "0" or key in slow_set or key not in identity_table:
                continue
            cid = int(key)
            if activity.dead(cid):
                continue
            aotu_fn(cid, now_dt, since_dt)
            if not patched_persistent:
                ch_h = cast(
                    Mapping[str, Any] | None, working.get(key, h_state.KEY)
                )
                if realtime_settle.may_need_persistent_state(ch_h):
                    pers_fn(cid)
            if not patched_early_end and key not in stopped_keys:
                act = characters[key].action
                if (
                    act.status is core.ActionStatus.IN_PROGRESS
                    and act.end_time > clock
                ):
                    beh_map = cast(
                        Mapping[str, Any] | None,
                        working.get(key, activity.BEHAVIOR),
                    )
                    beh_start = (
                        beh_map.get("start_time")
                        if beh_map is not None
                        else None
                    )
                    beh_id = (
                        beh_map.get("behavior_id", "share_blankly")
                        if beh_map is not None
                        else "share_blankly"
                    )
                    ch_flags = cast(
                        Mapping[str, Any] | None,
                        working.get(key, flags.KEY),
                    )
                    if handle_npc_ai.may_need_early_end(
                        cast(Mapping[str, Any], characters[key].data),
                        beh_id,
                        beh_start,
                        ch_flags,
                        clock,
                    ) and early_fn(cid):
                        stops.append(core.Interrupt(key))
    else:
        conscious_iter = (
            conscious_keys
            if by_room is not None
            else tuple(k for k in sorted(characters, key=int) if k != "0")
        )
        for key in conscious_iter:
            if key in slow_set or key not in identity_table:
                continue
            ch = characters.get(key)
            if ch is None:
                continue
            ch_data = cast(Mapping[str, Any], ch.data)
            if ch_data.get(activity.DEAD, False):
                continue
            true_add_time = _true_add_time_for_char(ch_data, since, clock)
            if true_add_time <= 0:
                continue
            ch_flags = cast(Mapping[str, Any] | None, ch_data.get(flags.KEY))
            ch_dirty = cast(Mapping[str, Any] | None, ch_data.get(dirty.KEY))
            ch_h_state = cast(
                Mapping[str, Any] | None, ch_data.get(h_state.KEY)
            )
            if realtime_settle.may_need_conscious_continuous(
                ch_data, ch_flags, ch_dirty, ch_h_state, clock, by_room
            ):
                cid = int(key)
                if (
                    handle_premise.handle_unconscious_flag_0(cid)
                    and handle_premise.handle_normal_1(cid)
                    and handle_premise.handle_normal_5(cid)
                    and handle_premise.handle_normal_6(cid)
                ):
                    realtime_settle.settle_conscious_continuous(
                        cid, true_add_time
                    )

    return (*effects, *stops, core.StateChange(None, TICKED, since, clock))


_FAST_NEEDS_HOOK.register_output(core.time_elapse)


def _new_day_due(game: core.GameState) -> int | None:
    """
    NewDay 的触发：时钟进了 settled_day 之后的一天
    Keyword arguments:
    game -- GameState
    Return arguments:
    int | None -- 该跑新一天的结算时为今天的游戏日，否则为 None
    """
    today = game_time.day(game.clock)
    if today > _settled_day(game):
        return today
    return None


@core.event("gameplay_resolution.time_hooks.NewDay", _new_day_due)
def new_day(today: int) -> core.Effects:
    """
    新一天的结算（past_day_settle.update_new_day），settled_day 记成今天
    Keyword arguments:
    today -- 今天的游戏日
    Return arguments:
    Effects -- settled_day 的变化
    """
    from Script.Settle import past_day_settle

    settled = _settled_day(core.state())
    past_day_settle.update_new_day()
    return (core.StateChange(None, SETTLED_DAY, settled, today),)


def clock_settled(game: core.GameState) -> bool:
    """
    这一分钟的跨日结算（NewDay）是否已跑完；别的事件以此为前提
    Keyword arguments:
    game -- GameState
    Return arguments:
    bool -- NewDay 不成立时为真
    """
    return _new_day_due(game) is None


@core.input_hook(core.clamp_time_elapse)
def stop_at_boundary(start: int, end: int) -> tuple[int, int]:
    """
    时钟单步最多推进 PERIODIC_STOP_MINUTES（5 分钟），并夹紧到下一个 0 点、
    最早到期的进行中外勤委托以及最早的已知 NPC 提前结束时刻（学生上课退场、助理早安问候），
    保证中途提前结束检查至少每 5 分钟执行一次，且 NewDay、外勤委托与已知时刻准时触发
    Keyword arguments:
    start -- 流逝前的时钟
    end -- 流逝到的时钟（内核里最早的行动结束）
    Return arguments:
    tuple -- 交给内层的 (start, 终点)
    """
    bound = min(
        end, start + PERIODIC_STOP_MINUTES, game_time.next_midnight(start)
    )
    due = commission.next_end_after(start)
    if due is not None and due < bound:
        bound = due
    if bound > start + 1:
        from Script.Design import handle_npc_ai

        early = handle_npc_ai.next_early_end_after(core.state(), start, bound)
        if early is not None and early < bound:
            bound = early
    return (start, bound)


def _arts_break_due(game: core.GameState) -> bool | None:
    """
    ArtsBreak 的触发：这一分钟跨日结算跑完了，玩家理智耗尽，还有源石技艺开着、解除还没排上
    Keyword arguments:
    game -- 当前的 GameState
    Return arguments:
    bool | None -- 该中断技艺时为 True，否则为 None
    """
    from Script.Settle import realtime_settle

    if realtime_settle.arts_break_due(game) and clock_settled(game):
        return True
    return None


def arts_settled(game: core.GameState) -> bool:
    """
    源石技艺中断是否已结算；给玩家排结束的事件以此为前提，玩家的解除技艺排在这些结束之前
    Keyword arguments:
    game -- 当前的 GameState
    Return arguments:
    bool -- ArtsBreak 不成立时为真
    """
    return _arts_break_due(game) is None


@core.event("gameplay_resolution.time_hooks.ArtsBreak", _arts_break_due)
def arts_break(_due: bool) -> core.Effects:
    """
    源石技艺中断：关透视，给玩家排上解除催眠与解除时停，在玩家接下来的选择里开始
    Keyword arguments:
    _due -- 触发交回的 True
    Return arguments:
    Effects -- 排行动时要交回内核的打断
    """
    from Script.Settle import realtime_settle

    return realtime_settle.break_arts()


def _orphan_class_due(game: core.GameState) -> bool | None:
    """
    OrphanClass 的触发：这一分钟跨日结算跑完了，课堂模式开着，玩家却已不在 H（课堂 H 以别的方式结束了）
    Keyword arguments:
    game -- 当前的 GameState
    Return arguments:
    bool | None -- 该下课时为 True，否则为 None
    """
    if not modes.sex_class(game):
        return None
    player = identity.get(0, game)
    if (
        player is not None
        and not flags.get(player.cid, "is_h", game)
        and clock_settled(game)
    ):
        return True
    return None


@core.event("gameplay_resolution.time_hooks.OrphanClass", _orphan_class_due)
def orphan_class(_due: bool) -> core.Effects:
    """
    幽灵课堂下课（sex_class_handle.settle_orphan_class）
    Keyword arguments:
    _due -- 触发交回的 True
    Return arguments:
    Effects -- 无
    """
    from Script.System.Education_System import sex_class_handle

    sex_class_handle.settle_orphan_class()
    return ()
