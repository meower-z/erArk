"""
行为与事件口上池桥接（talk_pools）
==================================
持有归属各行为与事件钩子的全局 DialogueRegistry（ACTION_POOLS），
通过向 game_config 登记口上载入监听钩子，将口上配置行拆解为声明式门控与
常权或驻留共享权重函数接入三级自适应索引；运行期以 O(1) 同步校验与
只读 TalkSnapshot 完成抽样和纸娃娃地文回退，同时允许外部插件并存登记条目。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
import random
from typing import Protocol

from Script.Config import game_config, normal_config
from Script.Core import constant
from Script.Design import handle_premise
from Script.Modules.domains import activity, identity
from Script.Modules.gameplay_resolution import talk_special_bonus
from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrContains,
    AttrEq,
    DialogueEntry,
    DialoguePool,
    DialogueRegistry,
    Gate,
    Pred,
    RenderFn,
    WeightedRng,
    WeightFn,
)

CONFIG_TALK_SOURCE = "config_talk"
""" 内置配置表口上条目的登记来源标识，重载配置时仅替换该来源条目。 """

_GAG_EXEMPT_BEHAVIORS: frozenset[str] = frozenset(
    (
        constant.Behavior.GAG_ON,
        constant.Behavior.GAG_OFF,
        constant.SecondBehavior.GAG,
    )
)
_KNOWN_HIGH_WEIGHTS: dict[str, int] = {
    "high_1": 1,
    "high_2": 2,
    "high_5": 5,
    "high_10": 10,
    "high_999": 999,
}
_SPECIAL_GROUP_BITS: dict[frozenset[str], int] = {
    group: 1 << idx
    for idx, group in enumerate(talk_special_bonus.SPECIAL_TALK_GROUPS)
}


class TalkRng(WeightedRng, Protocol):
    """支持口上池抽样与纸娃娃概率判定的随机源协议。"""

    def randint(self, a: int, b: int) -> int: ...


@dataclass(frozen=True, slots=True)
class TalkSnapshot:
    """运行期传给口上权重与渲染函数的只读状态快照，含单次抽样内的纯前提求值记忆表。"""

    character_id: int
    target_id: int
    behavior_id: str
    action_behavior_id: str
    character_adv: int
    target_adv: int
    character_version: int
    target_version: int
    use_generic_talk: bool
    chara_talk_mult: float
    special_mult: float
    unconscious_pass_flag: bool
    _premise_cache_box: list[dict[str, float]]
    _special_groups_box: list[tuple[frozenset[str], ...]]
    _special_mask_box: list[int] = field(default_factory=list)

    @property
    def premise_cache(self) -> dict[str, float]:
        """返回本次抽样更新后的前提求值记忆表。"""
        return self._premise_cache_box[0]

    @property
    def active_adv_versions(self) -> frozenset[tuple[int, int]]:
        """返回当前角色与交互目标的 (adv_id, version) 集合。"""
        return frozenset(
            (
                (self.character_adv, self.character_version),
                (self.target_adv, self.target_version),
            )
        )

    @property
    def need_unconscious_premise(self) -> bool:
        """目标处于非平然催眠无意识状态且当前行为无技艺标签时返回 True。"""
        if (
            self.unconscious_pass_flag
            or not handle_premise.handle_unconscious_flag_ge_1(self.target_id)
            or handle_premise.handle_unconscious_flag_4(self.target_id)
        ):
            return False
        bdata = game_config.config_behavior.get(self.action_behavior_id)
        return bdata is None or "技艺" not in bdata.tag

    @property
    def need_self_gag_premise(self) -> bool:
        """自身戴口球且当前行为不在口球豁免集合内时返回 True。"""
        return self.action_behavior_id not in _GAG_EXEMPT_BEHAVIORS and bool(
            handle_premise.handle_self_now_gag(self.character_id)
        )

    @property
    def need_target_gag_premise(self) -> bool:
        """目标戴口球且当前行为不在口球豁免集合内时返回 True。"""
        return self.action_behavior_id not in _GAG_EXEMPT_BEHAVIORS and bool(
            handle_premise.handle_self_now_gag(self.target_id)
        )

    def eval_predicate(self, name: str) -> bool:
        """求值单条命名口上前提并写入记忆表，语义与 get_weight_from_premise_dict 一致。"""
        cache_map = self._premise_cache_box[0]
        if name in cache_map:
            return bool(cache_map[name])
        val: float
        if "CVP" in name:
            val = handle_premise.handle_comprehensive_value_premise(
                self.character_id, name.split("_")[1:]
            )
        elif (handler := constant.handle_premise_data.get(name)) is not None:
            val = handler(self.character_id)
        else:
            val = 0
            print(f"\ndebug 前提{name}不存在，请检查前提是否正确\n")
        cache_map[name] = val
        return bool(val)

    def eval_premises(
        self, premises: Collection[str], *, presorted: bool = False
    ) -> float:
        """基于本快照与前提记忆表求值前提集合的权重，不修改任何游戏状态。"""
        weight, updated = handle_premise.get_weight_from_premise_dict(
            premises,
            self.character_id,
            self._premise_cache_box[0],
            weight_all_to_1_flag=True,
            unconscious_pass_flag=self.unconscious_pass_flag,
            presorted=presorted,
        )
        self._premise_cache_box[0] = updated
        return weight

    def active_special_groups(self) -> tuple[frozenset[str], ...]:
        """惰性计算并复用当前角色生效的特殊口上权重加成组。"""
        if not self._special_groups_box:
            self._special_groups_box.append(
                talk_special_bonus.active_special_talk_groups(self.character_id)
            )
        return self._special_groups_box[0]

    def active_special_mask(self) -> int:
        """惰性计算并复用当前角色生效的特殊口上加成组 9 位掩码。"""
        if not self._special_mask_box:
            mask = 0
            for group in self.active_special_groups():
                mask |= _SPECIAL_GROUP_BITS.get(group, 0)
            self._special_mask_box.append(mask)
        return self._special_mask_box[0]

    def apply_special_bonus(
        self, weight: float, premises: frozenset[str]
    ) -> float:
        """按当前角色生效的特殊口上加成组累乘权重倍率。"""
        return talk_special_bonus.apply_special_talk_bonus(
            weight, premises, self.active_special_groups(), self.special_mult
        )


ACTION_POOLS: DialogueRegistry[TalkSnapshot, str] = DialogueRegistry(
    predicate_eval=TalkSnapshot.eval_predicate
)
""" 按行为或事件钩子标识索引的全局口上池注册表。 """

_synced_adv_maps: dict[str, object] = {}


def _apply_multipliers(
    snapshot: TalkSnapshot, w: float, is_chara: bool, special_mask: int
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
) -> WeightFn[TalkSnapshot]:
    """按参数驻留共享的配置口上动态权重闭包，复用同一对象身份以合并等权子组。"""
    return lambda s: _apply_multipliers(s, base_weight, is_chara, special_mask)


@cache
def _intern_dynamic_high_weight(
    base_weight: int,
    fixed_weight: int,
    dynamic_highs: tuple[str, ...],
    is_chara: bool,
    special_mask: int,
) -> WeightFn[TalkSnapshot]:
    """按参数驻留含未内置 high_* 前提的共享动态权重闭包。"""

    def _weight(snapshot: TalkSnapshot) -> float:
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


def _static_render(text: str) -> RenderFn[TalkSnapshot, str]:
    """构造仅在条目中选时返回固定口上文本的纯渲染闭包。"""
    return lambda _snapshot: text


def _decompose_config_talk(
    adv_id: int, ver_key: int, premises: frozenset[str]
) -> tuple[list[Gate], WeightFn[TalkSnapshot] | float]:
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
            fixed = max(1, min(int(parts[-1]), 999))
        else:
            gates.append(Pred(p))
            base += 1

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


def pool(hook_id: str) -> DialoguePool[TalkSnapshot, str]:
    """获取绑定到指定行为或事件钩子的口上池，不存在时按需创建并返回。"""
    return ACTION_POOLS.pool(hook_id)


def get_pool(hook_id: str) -> DialoguePool[TalkSnapshot, str] | None:
    """只读查找指定行为或事件钩子的口上池，不存在时返回 None。"""
    return ACTION_POOLS.get(hook_id)


def register(
    hook_id: str,
    weight: WeightFn[TalkSnapshot] | float | int,
    render: RenderFn[TalkSnapshot, str],
    *,
    entry_id: str = "",
    source: str = "",
    gates: Iterable[Gate] = (),
) -> DialogueEntry[TalkSnapshot, str]:
    """向指定行为或事件钩子的口上池登记一条条目（支持常权、纯函数与门控）并返回句柄。"""
    return ACTION_POOLS.pool(hook_id).register(
        weight, render, entry_id=entry_id, source=source, gates=gates
    )


def invalidate(behavior_id: str | None = None) -> None:
    """使配置口上同步缓存失效并移除对应配置条目，保留外部插件条目。"""
    if behavior_id is None:
        ACTION_POOLS.unregister_source(CONFIG_TALK_SOURCE)
        _synced_adv_maps.clear()
        return
    _synced_adv_maps.pop(behavior_id, None)
    if (existing := ACTION_POOLS.get(behavior_id)) is not None:
        existing.unregister_source(CONFIG_TALK_SOURCE)


def _sync_single_behavior(
    behavior_id: str,
    adv_map: Mapping[int, Mapping[int, Sequence[str]]],
) -> int:
    """用 game_config 中单个行为的口上行刷新该行为池内的配置条目，保留外部插件条目。"""
    action_pool = ACTION_POOLS.pool(behavior_id)
    action_pool.unregister_source(CONFIG_TALK_SOURCE)
    config_talk = game_config.config_talk
    premise_table = game_config.config_talk_premise_data
    seen: set[str] = set()
    added = 0

    def _register_bucket(ver_key: int, cid_list: Sequence[str]) -> None:
        nonlocal added
        for cid in cid_list:
            if cid in seen:
                continue
            seen.add(cid)
            talk_cfg = config_talk[cid]
            gates, weight = _decompose_config_talk(
                int(talk_cfg.adv_id), ver_key, frozenset(premise_table[cid])
            )
            action_pool.register(
                weight,
                _static_render(talk_cfg.context),
                entry_id=cid,
                source=CONFIG_TALK_SOURCE,
                gates=gates,
            )
            added += 1

    if generic_list := adv_map.get(0, {}).get(1):
        _register_bucket(1, generic_list)
    for adv_key, version_map in adv_map.items():
        if adv_key:
            for ver_key, cid_list in version_map.items():
                if ver_key > 0 and cid_list:
                    _register_bucket(int(ver_key), cid_list)

    _synced_adv_maps[behavior_id] = adv_map
    return added


def register_config_talks() -> int:
    """启动或重载口上配置后，将 game_config 口上行按行为登记到对应口上池并返回总数。"""
    invalidate()
    by_adv = game_config.config_talk_data_by_chara_adv
    return sum(_sync_single_behavior(bid, am) for bid, am in by_adv.items())


def _ensure_behavior_synced(behavior_id: str) -> None:
    """以 O(1) 对象身份校验确保 behavior_id 的配置口上条目与当前 game_config 同步。"""
    adv_map = game_config.config_talk_data_by_chara_adv.get(behavior_id)
    if adv_map is None:
        if behavior_id in _synced_adv_maps:
            invalidate(behavior_id)
        return
    if _synced_adv_maps.get(behavior_id) is adv_map:
        return
    _sync_single_behavior(behavior_id, adv_map)


def build_talk_snapshot(
    character_id: int,
    behavior_id: str,
    calculated_premise_dict: dict[str, float] | None = None,
    *,
    unconscious_pass_flag: bool = False,
) -> TalkSnapshot:
    """从角色、目标与显示设置构造一次抽样使用的只读 TalkSnapshot。"""
    target_id = activity.target(character_id)
    c_adv = identity.of(character_id).adv
    t_adv = identity.of(target_id).adv
    ss = normal_config.system_setting
    ds, vers = ss.draw_setting, ss.character_text_version
    cache = {} if calculated_premise_dict is None else calculated_premise_dict
    return TalkSnapshot(
        character_id,
        target_id,
        behavior_id,
        activity.behavior(character_id).behavior_id,
        c_adv,
        t_adv,
        vers.get(c_adv, 0) if c_adv else 0,
        vers.get(t_adv, 0) if t_adv else 0,
        ds.get(2, 1) != 0,
        ds.get(14, 10),
        ds.get(15, 5),
        unconscious_pass_flag,
        [cache],
        [],
    )


def _fallback_common_talk(behavior_id: str) -> tuple[str, str, str | None]:
    """无命中口上时，按通用纸娃娃地文配置返回回退文本或空结果。"""
    if (
        behavior_id in game_config.config_talk_common_cid_list_by_type
        and normal_config.system_setting.draw_setting.get(2, 1) == 1
    ):
        return "{" + behavior_id + "}", "", behavior_id
    return "", "", None


def sample_talk(
    character_id: int,
    behavior_id: str,
    calculated_premise_dict: dict[str, float] | None = None,
    *,
    unconscious_pass_flag: bool = False,
    rng: TalkRng | None = None,
) -> tuple[str, str, str | None, dict[str, float]]:
    """从行为或事件专属口上池抽样一句口上并按需回退纸娃娃地文，返回文本、ID、地文ID与缓存。"""
    _ensure_behavior_synced(behavior_id)
    cache = {} if calculated_premise_dict is None else calculated_premise_dict
    action_pool = ACTION_POOLS.get(behavior_id)
    if action_pool is None or len(action_pool) == 0:
        return (*_fallback_common_talk(behavior_id), cache)

    snapshot = build_talk_snapshot(
        character_id,
        behavior_id,
        cache,
        unconscious_pass_flag=unconscious_pass_flag,
    )
    match = action_pool.sample_match(snapshot, rng=rng, tiered=True)
    if match is None:
        return (*_fallback_common_talk(behavior_id), snapshot.premise_cache)

    talk_text, now_talk_id = match.text, match.entry_id
    common_behavior_id: str | None = None
    if match.source == CONFIG_TALK_SOURCE:
        talk_cfg = game_config.config_talk.get(now_talk_id)
        unusual = talk_cfg.adv_id if talk_cfg is not None else 0
        ds = normal_config.system_setting.draw_setting
        if (
            (not unusual or match.weight < 100)
            and behavior_id in game_config.config_talk_common_cid_list_by_type
            and ds.get(2, 1) == 1
        ):
            randint_fn = random.randint if rng is None else rng.randint
            if randint_fn(1, 100) <= ds.get(13, 3) * 10:
                talk_text, now_talk_id, common_behavior_id = (
                    "{" + behavior_id + "}",
                    "",
                    behavior_id,
                )
    return talk_text, now_talk_id, common_behavior_id, snapshot.premise_cache


game_config.register_talk_load_listener(register_config_talks)
if game_config.config_talk_data_by_chara_adv:
    register_config_talks()
