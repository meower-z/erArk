"""
行为与事件口上池桥接（talk_pools）
==================================
持有归属各行为与事件钩子的全局 DialogueRegistry（ACTION_POOLS），
通过向 game_config 登记口上载入监听钩子，将口上配置行与纸娃娃地文统一拆解为
声明式门控、优先级分层与多标签条目；运行期以 O(buckets) 指纹校验与只读
TalkSnapshot 执行最小熵 50% 饱和上限平衡抽样，并允许外部插件并存登记。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from Script.Config import game_config, normal_config
from Script.Core import constant
from Script.Design import handle_premise
from Script.Modules.domains import activity, identity
from Script.Modules.gameplay_resolution import talk_special_bonus
from Script.Modules.gameplay_resolution.dialogue_pool import (
    DialogueEntry,
    DialoguePool,
    DialogueRegistry,
    Gate,
    PriorityLayer,
    RenderFn,
    WeightedRng,
    WeightFn,
)
from Script.Modules.gameplay_resolution.talk_pool_decompose import (
    CONFIG_TALK_SOURCE as CONFIG_TALK_SOURCE,
    PAPER_DOLL_SOURCE as PAPER_DOLL_SOURCE,
    SPECIAL_GROUP_BITS,
    behavior_fingerprint,
    iter_decomposed_behavior_talks,
    paper_doll_tag_weight as paper_doll_tag_weight,
    register_paper_doll_entries,
    register_talk_tags,
    static_render,
)

DEFAULT_MAX_SINGLE_PROB = 0.5
""" 平衡多标签抽样的默认单句硬饱和上限。 """

_GAG_EXEMPT_BEHAVIORS: frozenset[str] = frozenset(
    (
        constant.Behavior.GAG_ON,
        constant.Behavior.GAG_OFF,
        constant.SecondBehavior.GAG,
    )
)

type TalkRng = WeightedRng


@dataclass(frozen=True, slots=True)
class TalkSnapshot:
    """运行期传给口上权重、标签与渲染函数的只读状态快照，含单次抽样内前提缓存。"""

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
    paper_doll_rate: int = 3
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
                mask |= SPECIAL_GROUP_BITS.get(group, 0)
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

register_talk_tags(ACTION_POOLS)

_synced_behaviors: dict[str, tuple[object, tuple[object, ...]]] = {}
""" 已同步配置口上表的行为快照指纹：behavior_id -> (adv_map, fingerprint)。 """

_synced_paper_doll: dict[str, bool] = {}
""" 已同步纸娃娃地文条目的行为状态：behavior_id -> 是否已登记纸娃娃条目。 """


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
    layer: int = PriorityLayer.NORMAL,
    tags: Iterable[str] = (),
    full_saturation: bool = False,
) -> DialogueEntry[TalkSnapshot, str]:
    """向指定行为或事件钩子的口上池登记一条条目（支持门控、分层与标签）并返回句柄。"""
    return ACTION_POOLS.pool(hook_id).register(
        weight,
        render,
        entry_id=entry_id,
        source=source,
        gates=gates,
        layer=layer,
        tags=tags,
        full_saturation=full_saturation,
    )


def invalidate(behavior_id: str | None = None) -> None:
    """使配置口上与纸娃娃同步缓存失效并移除对应条目，保留外部插件条目。"""
    if behavior_id is None:
        ACTION_POOLS.unregister_source(CONFIG_TALK_SOURCE)
        ACTION_POOLS.unregister_source(PAPER_DOLL_SOURCE)
        _synced_behaviors.clear()
        _synced_paper_doll.clear()
        return
    _synced_behaviors.pop(behavior_id, None)
    _synced_paper_doll.pop(behavior_id, None)
    if (existing := ACTION_POOLS.get(behavior_id)) is not None:
        existing.unregister_source(CONFIG_TALK_SOURCE)
        existing.unregister_source(PAPER_DOLL_SOURCE)


def _sync_paper_doll(behavior_id: str) -> None:
    """按通用纸娃娃地文配置同步行为池中的常态与回退纸娃娃条目。"""
    has_common = behavior_id in game_config.config_talk_common_cid_list_by_type
    prev = _synced_paper_doll.get(behavior_id)
    existing = ACTION_POOLS.get(behavior_id)
    if prev is has_common and (not has_common or existing is not None):
        return
    if has_common:
        register_paper_doll_entries(ACTION_POOLS.pool(behavior_id), behavior_id)
        _synced_paper_doll[behavior_id] = True
    else:
        if existing is not None:
            existing.unregister_source(PAPER_DOLL_SOURCE)
        _synced_paper_doll[behavior_id] = False


def _sync_single_behavior(
    behavior_id: str,
    adv_map: Mapping[int, Mapping[int, Sequence[str]]],
) -> int:
    """用 game_config 中单个行为的口上行刷新该行为池内的配置条目，保留外部插件条目。"""
    action_pool = ACTION_POOLS.pool(behavior_id)
    action_pool.unregister_source(CONFIG_TALK_SOURCE)
    added = 0
    for cid, context, dec in iter_decomposed_behavior_talks(adv_map):
        action_pool.register(
            dec.weight,
            static_render(context),
            entry_id=cid,
            source=CONFIG_TALK_SOURCE,
            gates=dec.gates,
            layer=dec.layer,
            tags=dec.tags,
        )
        added += 1
    _synced_behaviors[behavior_id] = (adv_map, behavior_fingerprint(adv_map))
    return added


def register_config_talks() -> int:
    """启动或重载口上配置后，同步全部配置口上行与纸娃娃条目并返回配置口上总数。"""
    invalidate()
    by_adv = game_config.config_talk_data_by_chara_adv
    total = sum(_sync_single_behavior(bid, am) for bid, am in by_adv.items())
    for bid in set(by_adv.keys()) | set(
        game_config.config_talk_common_cid_list_by_type.keys()
    ):
        _sync_paper_doll(bid)
    return total


def _ensure_behavior_synced(behavior_id: str) -> None:
    """在 O(buckets) 指纹校验内确保 behavior_id 的配置口上与纸娃娃条目保持同步。"""
    adv_map = game_config.config_talk_data_by_chara_adv.get(behavior_id)
    prev = _synced_behaviors.get(behavior_id)
    if adv_map is None:
        if prev is not None:
            _synced_behaviors.pop(behavior_id, None)
            if (existing := ACTION_POOLS.get(behavior_id)) is not None:
                existing.unregister_source(CONFIG_TALK_SOURCE)
    elif not (
        prev is not None
        and prev[0] is adv_map
        and prev[1] == behavior_fingerprint(adv_map)
    ):
        _sync_single_behavior(behavior_id, adv_map)
    _sync_paper_doll(behavior_id)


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
        paper_doll_rate=ds.get(13, 3),
    )


def sample_talk(
    character_id: int,
    behavior_id: str,
    calculated_premise_dict: dict[str, float] | None = None,
    *,
    unconscious_pass_flag: bool = False,
    rng: TalkRng | None = None,
) -> tuple[str, str, str | None, dict[str, float]]:
    """按多标签最小熵平衡模型抽样一句口上或纸娃娃地文，返回文本、ID、地文ID与缓存。"""
    _ensure_behavior_synced(behavior_id)
    cache = {} if calculated_premise_dict is None else calculated_premise_dict
    action_pool = ACTION_POOLS.get(behavior_id)
    if action_pool is None or len(action_pool) == 0:
        return "", "", None, cache

    snapshot = build_talk_snapshot(
        character_id,
        behavior_id,
        cache,
        unconscious_pass_flag=unconscious_pass_flag,
    )
    match = action_pool.sample_balanced_match(
        snapshot, rng=rng, max_single_prob=DEFAULT_MAX_SINGLE_PROB
    )
    if match is None:
        return "", "", None, snapshot.premise_cache
    if match.source == PAPER_DOLL_SOURCE:
        return match.text, "", behavior_id, snapshot.premise_cache
    return match.text, match.entry_id, None, snapshot.premise_cache


game_config.register_talk_load_listener(register_config_talks)
if (
    game_config.config_talk_data_by_chara_adv
    or game_config.config_talk_common_cid_list_by_type
):
    register_config_talks()
