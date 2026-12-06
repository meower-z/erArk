"""
配置口上行门控拆解与桶指纹辅助（talk_pool_decompose）
===================================================
将配置口上行拆解为声明式门控与常权或驻留共享权重函数，
并提供用于检测嵌套桶原位改动的 O(buckets) 轻量指纹。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import cache
from typing import Protocol

from Script.Config import game_config
from Script.Modules.gameplay_resolution import talk_special_bonus
from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrContains,
    AttrEq,
    Gate,
    Pred,
    WeightFn,
)

_KNOWN_HIGH_WEIGHTS: dict[str, int] = {
    "high_1": 1,
    "high_2": 2,
    "high_5": 5,
    "high_10": 10,
    "high_999": 999,
}
SPECIAL_GROUP_BITS: dict[frozenset[str], int] = {
    group: 1 << idx
    for idx, group in enumerate(talk_special_bonus.SPECIAL_TALK_GROUPS)
}


class TalkWeightSnapshot(Protocol):
    """配置口上权重函数所需的只读快照协议。"""

    @property
    def premise_cache(self) -> dict[str, float]: ...

    @property
    def chara_talk_mult(self) -> float: ...

    @property
    def special_mult(self) -> float: ...

    def active_special_mask(self) -> int: ...


def _apply_multipliers(
    snapshot: TalkWeightSnapshot, w: float, is_chara: bool, special_mask: int
) -> float:
    """按专属倍率与生效特殊加成组掩码累乘配置口上权重。"""
    if is_chara:
        w *= snapshot.chara_talk_mult
    if special_mask and w:
        hits = (snapshot.active_special_mask() & special_mask).bit_count()
        if hits:
            mult = snapshot.special_mult
            for _ in range(hits):
                w *= mult
    return w


@cache
def _intern_talk_weight(
    base_weight: float, is_chara: bool, special_mask: int
) -> WeightFn[TalkWeightSnapshot]:
    """按参数驻留共享的配置口上动态权重闭包，复用同一对象身份以合并等权子组。"""
    return lambda s: _apply_multipliers(s, base_weight, is_chara, special_mask)


@cache
def _intern_dynamic_high_weight(
    base_weight: int,
    fixed_weight: int,
    dynamic_highs: tuple[str, ...],
    is_chara: bool,
    special_mask: int,
) -> WeightFn[TalkWeightSnapshot]:
    """按参数驻留含未内置 high_* 前提的共享动态权重闭包。"""

    def _weight(snapshot: TalkWeightSnapshot) -> float:
        cache_map = snapshot.premise_cache
        w: float = base_weight + sum(cache_map[name] for name in dynamic_highs)
        if w > 0 and fixed_weight > 0:
            w = float(fixed_weight)
        return (
            0.0
            if w <= 0
            else _apply_multipliers(snapshot, w, is_chara, special_mask)
        )

    return _weight


def _deferred_bad_fixed_weight(raw_value: str) -> WeightFn[TalkWeightSnapshot]:
    """延后解析非法固定权重字面量，仅在条目实际通过门控时才触发原有 ValueError。"""

    def _weight(_snapshot: TalkWeightSnapshot) -> float:
        int(raw_value)
        return 0.0

    return _weight


def decompose_config_talk(
    adv_id: int, ver_key: int, premises: frozenset[str]
) -> tuple[list[Gate], WeightFn[TalkWeightSnapshot] | float]:
    """将配置口上行拆解为声明式门控列表与常权或驻留共享权重函数。"""
    is_generic = adv_id == 0 and ver_key == 1
    gates: list[Gate] = [
        (
            AttrEq("use_generic_talk", True)
            if is_generic
            else AttrContains("active_adv_versions", (adv_id, ver_key))
        )
    ]
    if not any("unconscious" in p for p in premises):
        gates.append(AttrEq("need_unconscious_premise", False))
    if "self_now_gag" not in premises:
        gates.append(AttrEq("need_self_gag_premise", False))
    if "target_now_gag" not in premises:
        gates.append(AttrEq("need_target_gag_premise", False))

    base = 0
    fixed = 0
    bad_fixed: str | None = None
    dyn: list[str] = []
    for p in sorted(premises):
        if p[:5] == "high_":
            if (known := _KNOWN_HIGH_WEIGHTS.get(p)) is not None:
                base += known
            else:
                gates.append(Pred(p))
                dyn.append(p)
        elif (
            "CVP" in p
            and len(parts := p.split("_")[1:]) >= 2
            and parts[1] == "Weight|0"
        ):
            try:
                fixed = max(1, min(int(parts[-1]), 999))
            except ValueError:
                if bad_fixed is None:
                    bad_fixed = parts[-1]
        else:
            gates.append(Pred(p))
            base += 1

    if bad_fixed is not None:
        return gates, _deferred_bad_fixed_weight(bad_fixed)

    smask = sum(
        1 << idx
        for idx, group in enumerate(talk_special_bonus.SPECIAL_TALK_GROUPS)
        if not group.isdisjoint(premises)
    )
    is_chara = not is_generic
    if dyn:
        return gates, _intern_dynamic_high_weight(
            base, fixed, tuple(dyn), is_chara, smask
        )
    eff = fixed if base > 0 and fixed > 0 else base
    if eff <= 0:
        return gates, 0.0
    if not is_chara and smask == 0:
        return gates, float(eff)
    return gates, _intern_talk_weight(float(eff), is_chara, smask)


def behavior_fingerprint(
    adv_map: Mapping[int, Mapping[int, Sequence[str]]],
) -> tuple[object, ...]:
    """计算单个行为口上桶结构的 O(buckets) 轻量指纹，用于检测嵌套原位改动。"""
    cfg = game_config.config_talk
    prem = game_config.config_talk_premise_data
    buckets: list[tuple[object, ...]] = []
    for adv_key, ver_map in adv_map.items():
        sigs: list[tuple[object, ...]] = []
        for ver_key, cids in ver_map.items():
            n = len(cids)
            if not n:
                sigs.append((ver_key, id(cids), 0))
                continue
            c0, cm, c1 = cids[0], cids[n // 2], cids[-1]
            sigs.append(
                (
                    ver_key,
                    id(cids),
                    n,
                    c0,
                    cm,
                    c1,
                    id(cfg.get(c0)),
                    id(cfg.get(c1)),
                    len(prem.get(c0, ())),
                    len(prem.get(c1, ())),
                )
            )
        buckets.append((adv_key, id(ver_map), tuple(sigs)))
    return (id(cfg), len(cfg), id(prem), len(prem), tuple(buckets))
