"""
特殊自动素质稀疏谓词索引（talent_index）
========================================
为 handle_talent.gain_talent(cid, 0) 的自动特殊素质检查提供独立稀疏谓词索引，
由内核按变更键增量维护，避免每次行动结束重复扫描能力、经验、精液与妊娠数据。
"""

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import abilities, dirty, pregnancy
from plugins import character_predicate_index, working_buffer as working

PRED_SPECIAL_TALENT_DUE = "talent_index.special_talent_due"
""" 稀疏谓词：可能触发精液膨腹、饮精绝顶或酒量素质变化的在编角色 """
PRED_LACTATING_CANDIDATE = "talent_index.lactating_candidate"
""" 稀疏谓词：具备泌乳素质或处于涨奶标记的在编角色 """

_CUMFLATION_PARTS = ("6", "7", "8", "15")


def _pred_special_talent_due(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_data = ch.data
    talent_raw = ch_data.get(abilities.TALENT)
    talent: Mapping[str, Any] = (
        talent_raw if kernel_state.is_mapping(talent_raw) else {}
    )
    exp_raw = ch_data.get(abilities.EXPERIENCE)
    exp: Mapping[str, Any] = exp_raw if kernel_state.is_mapping(exp_raw) else {}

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
    if kernel_state.is_mapping(ch_dirty):
        bs = ch_dirty.get("body_semen")
        if kernel_state.is_mapping(bs):
            for part_key in _CUMFLATION_PARTS:
                entry = bs.get(part_key)
                if (
                    isinstance(entry, (tuple, list))
                    and entry
                    and isinstance(entry[0], (int, Fraction))
                ):
                    abdomen_semen += entry[0]
    return (abdomen_semen >= 6000) != has_cumflation


def _pred_lactating_candidate(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_data = ch.data
    talent_raw = ch_data.get(abilities.TALENT)
    if kernel_state.is_mapping(talent_raw) and talent_raw.get("27"):
        return True
    preg_raw = ch_data.get(pregnancy.KEY)
    return kernel_state.is_mapping(preg_raw) and bool(
        preg_raw.get("lactation_flag", False)
    )


character_predicate_index.register_group(
    (
        character_predicate_index.PredicateSpec(
            name=PRED_SPECIAL_TALENT_DUE,
            predicate=_pred_special_talent_due,
            char_keys=(abilities.TALENT, abilities.EXPERIENCE, dirty.KEY),
            order_key=int,
        ),
        character_predicate_index.PredicateSpec(
            name=PRED_LACTATING_CANDIDATE,
            predicate=_pred_lactating_candidate,
            char_keys=(abilities.TALENT, pregnancy.KEY),
            order_key=int,
        ),
    )
)


def special_talent_due(cid: int) -> bool:
    """结合稀疏谓词索引与当前缓冲区脏键，以 O(1) 判断是否可能触发精液膨腹、饮精绝顶或酒量素质变更。"""
    if dirty.has_open_edits():
        return True
    keys = (abilities.TALENT, abilities.EXPERIENCE, dirty.KEY)
    _, base, revs = working.revision(*keys)
    if type(base) is not core.GameState:
        return True
    who = str(cid)
    if who not in base.characters:
        return True
    if any(revs):
        for idx, key in enumerate(keys):
            if revs[idx] and who in working.pending_values(key):
                return True
    due = character_predicate_index.members(base, PRED_SPECIAL_TALENT_DUE)
    if due is None:
        return True
    return who in due


def lactating_candidate(cid: int) -> bool:
    """结合稀疏谓词索引与当前缓冲区脏键，以 O(1) 判断是否需要执行涨奶罩杯变更检查。"""
    if pregnancy.has_open_edits():
        return True
    keys = (abilities.TALENT, pregnancy.KEY)
    _, base, revs = working.revision(*keys)
    if type(base) is not core.GameState:
        return True
    who = str(cid)
    if who not in base.characters:
        return True
    if any(revs):
        for idx, key in enumerate(keys):
            if revs[idx] and who in working.pending_values(key):
                return True
    lactating = character_predicate_index.members(
        base, PRED_LACTATING_CANDIDATE
    )
    if lactating is None:
        return True
    return who in lactating
