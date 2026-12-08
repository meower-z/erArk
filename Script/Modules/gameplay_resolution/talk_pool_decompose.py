"""
配置口上行门控拆解与桶指纹辅助（talk_pool_decompose）
===================================================
将配置口上行拆解为声明式门控、纯叶基础权重、优先级分层与语义标签，
提供纸娃娃条目登记、全局标签倍率注册及 O(buckets) 嵌套桶指纹。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Protocol

from Script.Config import game_config
from Script.Modules.gameplay_resolution import talk_special_bonus
from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrContains,
    AttrEq,
    Condition,
    DialoguePool,
    DialogueRegistry,
    Pred,
    PriorityLayer,
    RenderFn,
    TagWeightFn,
    WeightFn,
)

CONFIG_TALK_SOURCE = "config_talk"
PAPER_DOLL_SOURCE = "paper_doll"
EXCLUSIVE_TAG = "exclusive"
PAPER_DOLL_TAG = "paper_doll"
SPECIAL_TALK_TAGS: tuple[str, ...] = (
    "special:time_stop",
    "special:daughter",
    "special:love_hotel",
    "special:bathroom",
    "special:npc_active_h",
    "special:hidden_sex",
    "special:exhibitionism",
    "special:group_sex",
    "special:imprisonment",
)
INTERCEPT_WEIGHT_THRESHOLD = 999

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
    """配置口上动态基础权重函数所需的只读快照协议。"""

    @property
    def premise_cache(self) -> dict[str, float]: ...


class TalkTagSnapshot(Protocol):
    """全局口上标签倍率函数所需的只读快照协议。"""

    @property
    def chara_talk_mult(self) -> float: ...

    @property
    def special_mult(self) -> float: ...

    @property
    def paper_doll_rate(self) -> int: ...

    def active_special_mask(self) -> int: ...


@dataclass(frozen=True, slots=True)
class DecomposedTalk:
    """配置口上行拆解结果：声明式门控、纯叶基础权重、优先级分层与语义标签。"""

    gates: tuple[Condition, ...]
    weight: WeightFn[TalkWeightSnapshot] | float
    layer: PriorityLayer
    tags: frozenset[str]


def paper_doll_tag_weight(rate: int) -> float:
    """将 0~10 的纸娃娃地文出现档位换算为多标签桶的目标权重倍率。"""
    if rate <= 0:
        return 0.0
    if rate >= 10:
        return 1000.0
    return rate / (10.0 - rate)


def _make_special_tag_fn[S: TalkTagSnapshot](bit: int) -> TagWeightFn[S]:
    """构造按 9 位特殊情境掩码判定激活态的标签权重函数。"""
    return lambda s: (
        float(s.special_mult) if (s.active_special_mask() & bit) else None
    )


def register_talk_tags[S: TalkTagSnapshot, R](
    registry: DialogueRegistry[S, R],
) -> None:
    """向口上池注册表登记专属、纸娃娃与九类特殊情境标签权重函数。"""
    registry.register_tag(EXCLUSIVE_TAG, lambda s: float(s.chara_talk_mult))
    registry.register_tag(
        PAPER_DOLL_TAG, lambda s: paper_doll_tag_weight(s.paper_doll_rate)
    )
    for idx, tag_name in enumerate(SPECIAL_TALK_TAGS):
        registry.register_tag(tag_name, _make_special_tag_fn(1 << idx))


def static_render[S](text: str) -> RenderFn[S, str]:
    """构造仅在条目中选时返回固定口上文本的纯渲染闭包。"""
    return lambda _snapshot: text


def register_paper_doll_entries[S](
    action_pool: DialoguePool[S, str], behavior_id: str
) -> None:
    """在指定行为池中刷新纸娃娃地文的常态层与回退层条目。"""
    action_pool.unregister_source(PAPER_DOLL_SOURCE)
    render: RenderFn[S, str] = static_render("{" + behavior_id + "}")
    gates = (AttrEq("use_generic_talk", True),)
    action_pool.register(
        1.0,
        render,
        entry_id="",
        source=PAPER_DOLL_SOURCE,
        gates=gates,
        layer=PriorityLayer.NORMAL,
        tags=(PAPER_DOLL_TAG,),
        full_saturation=True,
    )
    action_pool.register(
        1.0,
        render,
        entry_id="",
        source=PAPER_DOLL_SOURCE,
        gates=gates,
        layer=PriorityLayer.FALLBACK,
        tags=(),
        full_saturation=True,
    )


@cache
def _intern_dynamic_high_weight(
    base_weight: int,
    fixed_weight: int,
    dynamic_highs: tuple[str, ...],
) -> WeightFn[TalkWeightSnapshot]:
    """按参数驻留含未内置 high_* 前提的共享动态纯叶权重闭包。"""

    def _weight(snapshot: TalkWeightSnapshot) -> float:
        cache_map = snapshot.premise_cache
        w: float = base_weight + sum(cache_map[name] for name in dynamic_highs)
        if w > 0 and fixed_weight > 0:
            w = float(fixed_weight)
        return 0.0 if w <= 0 else float(w)

    return _weight


def _deferred_bad_fixed_weight(raw_value: str) -> WeightFn[TalkWeightSnapshot]:
    """延后解析非法固定权重字面量，仅在条目实际通过门控时才触发原有 ValueError。"""

    def _weight(_snapshot: TalkWeightSnapshot) -> float:
        int(raw_value)
        return 0.0

    return _weight


def decompose_config_talk(
    adv_id: int, ver_key: int, premises: frozenset[str]
) -> DecomposedTalk:
    """将配置口上行拆解为声明式门控、纯叶权重、优先级分层与语义标签集合。"""
    is_generic = adv_id == 0 and ver_key == 1
    gates: list[Condition] = [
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

    tag_list: list[str] = []
    if not is_generic:
        tag_list.append(EXCLUSIVE_TAG)
    for tag_name, group in zip(
        SPECIAL_TALK_TAGS, talk_special_bonus.SPECIAL_TALK_GROUPS, strict=True
    ):
        if not group.isdisjoint(premises):
            tag_list.append(tag_name)
    tags = frozenset(tag_list)
    is_intercept = (
        fixed >= INTERCEPT_WEIGHT_THRESHOLD
        if fixed > 0
        else "high_999" in premises
    )
    layer = PriorityLayer.INTERCEPT if is_intercept else PriorityLayer.NORMAL

    if bad_fixed is not None:
        return DecomposedTalk(
            tuple(gates), _deferred_bad_fixed_weight(bad_fixed), layer, tags
        )
    if dyn:
        return DecomposedTalk(
            tuple(gates),
            _intern_dynamic_high_weight(base, fixed, tuple(dyn)),
            layer,
            tags,
        )
    eff = fixed if base > 0 and fixed > 0 else base
    return DecomposedTalk(
        tuple(gates), float(eff) if eff > 0 else 0.0, layer, tags
    )


def iter_decomposed_behavior_talks(
    adv_map: Mapping[int, Mapping[int, Sequence[str]]],
) -> Iterator[tuple[str, str, DecomposedTalk]]:
    """按通用与各角色版本顺序去重迭代并拆解单个行为的全部配置口上行。"""
    config_talk = game_config.config_talk
    premise_table = game_config.config_talk_premise_data
    seen: set[str] = set()

    def _yield_bucket(
        ver_key: int, cid_list: Sequence[str]
    ) -> Iterator[tuple[str, str, DecomposedTalk]]:
        for cid in cid_list:
            if cid in seen:
                continue
            seen.add(cid)
            talk_cfg = config_talk[cid]
            dec = decompose_config_talk(
                int(talk_cfg.adv_id), ver_key, frozenset(premise_table[cid])
            )
            yield cid, talk_cfg.context, dec

    if generic_list := adv_map.get(0, {}).get(1):
        yield from _yield_bucket(1, generic_list)
    for adv_key, version_map in adv_map.items():
        if adv_key:
            for ver_key, cid_list in version_map.items():
                if ver_key > 0 and cid_list:
                    yield from _yield_bucket(int(ver_key), cid_list)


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
