"""
行为与事件口上池桥接（talk_pools）
==================================
持有归属各行为与事件钩子的全局 DialogueRegistry（ACTION_POOLS），
通过向 game_config 登记通用口上载入监听钩子，把口上配置表登记为纯函数条目；
运行期构造只读 TalkSnapshot 完成按池抽样与纸娃娃地文回退，同时允许外部插件
向任意行为或事件池并存登记纯 Python 口上条目。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
import random
from typing import Protocol

from Script.Config import game_config, normal_config
from Script.Design import handle_premise
from Script.Modules.domains import activity, identity
from Script.Modules.gameplay_resolution import talk_special_bonus
from Script.Modules.gameplay_resolution.dialogue_pool import (
    DialogueEntry,
    DialoguePool,
    DialogueRegistry,
    RenderFn,
    WeightedRng,
    WeightFn,
)

CONFIG_TALK_SOURCE = "config_talk"
""" 内置配置表口上条目的登记来源标识，重载配置时仅替换该来源条目。 """

ACTION_POOLS: DialogueRegistry[TalkSnapshot, str] = DialogueRegistry()
""" 按行为或事件钩子标识索引的全局口上池注册表。 """

_synced_behaviors: dict[str, tuple[object, tuple[object, ...]]] = {}
""" 已同步配置口上表的行为快照指纹：behavior_id -> (adv_map, fingerprint)。 """


class TalkRng(WeightedRng, Protocol):
    """支持口上池抽样与纸娃娃概率判定的随机源协议。"""

    def randint(self, a: int, b: int) -> int:
        """返回闭区间 [a, b] 内的随机整数。"""
        ...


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

    @property
    def premise_cache(self) -> dict[str, float]:
        """返回本次抽样更新后的前提求值记忆表。"""
        return self._premise_cache_box[0]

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

    def apply_special_bonus(
        self, weight: float, premises: frozenset[str]
    ) -> float:
        """按当前角色生效的特殊口上加成组累乘权重倍率。"""
        return talk_special_bonus.apply_special_talk_bonus(
            weight, premises, self.active_special_groups(), self.special_mult
        )


class _GenericTalkWeight:
    """通用配置口上条目的纯权重函数，跳过角色专属与版本分支。"""

    __slots__ = ("_premises", "_premises_sorted")

    def __init__(self, premises: frozenset[str]) -> None:
        self._premises = premises
        self._premises_sorted = tuple(sorted(premises))

    def __call__(self, snapshot: TalkSnapshot) -> float:
        if not snapshot.use_generic_talk:
            return 0.0
        weight = snapshot.eval_premises(self._premises_sorted, presorted=True)
        if not weight:
            return 0.0
        return snapshot.apply_special_bonus(weight, self._premises)


class _CharaTalkWeight:
    """角色专属配置口上条目的纯权重函数，按角色与文本版本快速过滤并乘以专属倍率。"""

    __slots__ = ("_adv_id", "_version", "_premises", "_premises_sorted")

    def __init__(
        self, adv_id: int, version: int, premises: frozenset[str]
    ) -> None:
        self._adv_id = adv_id
        self._version = version
        self._premises = premises
        self._premises_sorted = tuple(sorted(premises))

    def __call__(self, snapshot: TalkSnapshot) -> float:
        adv_id = self._adv_id
        if (
            snapshot.character_adv != adv_id
            or snapshot.character_version != self._version
        ) and (
            snapshot.target_adv != adv_id
            or snapshot.target_version != self._version
        ):
            return 0.0
        weight = snapshot.eval_premises(self._premises_sorted, presorted=True)
        if not weight:
            return 0.0
        return snapshot.apply_special_bonus(
            weight * snapshot.chara_talk_mult, self._premises
        )


class _StaticTextRender:
    """配置口上条目的纯文本渲染函数，仅在条目中选时返回原始口上文本。"""

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    def __call__(self, snapshot: TalkSnapshot) -> str:
        return self._text


def pool(hook_id: str) -> DialoguePool[TalkSnapshot, str]:
    """获取绑定到指定行为或事件钩子的口上池，不存在时按需创建并返回。"""
    return ACTION_POOLS.pool(hook_id)


def get_pool(hook_id: str) -> DialoguePool[TalkSnapshot, str] | None:
    """只读查找指定行为或事件钩子的口上池，不存在时返回 None。"""
    return ACTION_POOLS.get(hook_id)


def register(
    hook_id: str,
    weight: WeightFn[TalkSnapshot],
    render: RenderFn[TalkSnapshot, str],
    *,
    entry_id: str = "",
    source: str = "",
) -> DialogueEntry[TalkSnapshot, str]:
    """向指定行为或事件钩子的口上池登记一条纯函数条目并返回条目句柄。"""
    return ACTION_POOLS.pool(hook_id).register(
        weight, render, entry_id=entry_id, source=source
    )


def _behavior_fingerprint(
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
            premises = frozenset(premise_table[cid])
            adv_id = int(talk_cfg.adv_id)
            weight_fn: WeightFn[TalkSnapshot] = (
                _GenericTalkWeight(premises)
                if adv_id == 0 and ver_key == 1
                else _CharaTalkWeight(adv_id, ver_key, premises)
            )
            action_pool.register(
                weight_fn,
                _StaticTextRender(talk_cfg.context),
                entry_id=cid,
                source=CONFIG_TALK_SOURCE,
            )
            added += 1

    if generic_list := adv_map.get(0, {}).get(1):
        _register_bucket(1, generic_list)
    for adv_key, version_map in adv_map.items():
        if adv_key:
            for ver_key, cid_list in version_map.items():
                if ver_key > 0 and cid_list:
                    _register_bucket(int(ver_key), cid_list)

    _synced_behaviors[behavior_id] = (adv_map, _behavior_fingerprint(adv_map))
    return added


def register_config_talks() -> int:
    """启动或重载口上配置后，将 game_config 口上行按行为登记到对应口上池并返回总数。"""
    ACTION_POOLS.unregister_source(CONFIG_TALK_SOURCE)
    _synced_behaviors.clear()
    by_adv = game_config.config_talk_data_by_chara_adv
    return sum(_sync_single_behavior(bid, am) for bid, am in by_adv.items())


def _ensure_behavior_synced(behavior_id: str) -> None:
    """在 O(buckets) 校验内确保 behavior_id 的配置口上条目与当前 game_config 保持一致。"""
    adv_map = game_config.config_talk_data_by_chara_adv.get(behavior_id)
    prev = _synced_behaviors.get(behavior_id)
    if adv_map is None:
        if prev is not None:
            existing = ACTION_POOLS.get(behavior_id)
            if existing is not None:
                existing.unregister_source(CONFIG_TALK_SOURCE)
            del _synced_behaviors[behavior_id]
        return
    if (
        prev is not None
        and prev[0] is adv_map
        and prev[1] == _behavior_fingerprint(adv_map)
    ):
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
    chara_adv = identity.of(character_id).adv
    target_adv = identity.of(target_id).adv
    draw_setting = normal_config.system_setting.draw_setting
    versions = normal_config.system_setting.character_text_version
    action_bid = activity.behavior(character_id).behavior_id
    cache = {} if calculated_premise_dict is None else calculated_premise_dict
    return TalkSnapshot(
        character_id=character_id,
        target_id=target_id,
        behavior_id=behavior_id,
        action_behavior_id=action_bid,
        character_adv=chara_adv,
        target_adv=target_adv,
        character_version=versions.get(chara_adv, 0) if chara_adv else 0,
        target_version=versions.get(target_adv, 0) if target_adv else 0,
        use_generic_talk=draw_setting.get(2, 1) != 0,
        chara_talk_mult=draw_setting.get(14, 10),
        special_mult=draw_setting.get(15, 5),
        unconscious_pass_flag=unconscious_pass_flag,
        _premise_cache_box=[cache],
        _special_groups_box=[],
    )


def _fallback_common_talk(behavior_id: str) -> tuple[str, str, str | None]:
    """无命中口上时，按通用纸娃娃地文配置返回回退文本或空结果。"""
    draw_setting = normal_config.system_setting.draw_setting
    if (
        behavior_id in game_config.config_talk_common_cid_list_by_type
        and draw_setting.get(2, 1) == 1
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
    premise_cache = (
        {} if calculated_premise_dict is None else calculated_premise_dict
    )
    action_pool = ACTION_POOLS.get(behavior_id)
    if action_pool is None or len(action_pool) == 0:
        return (*_fallback_common_talk(behavior_id), premise_cache)

    snapshot = build_talk_snapshot(
        character_id,
        behavior_id,
        premise_cache,
        unconscious_pass_flag=unconscious_pass_flag,
    )
    match = action_pool.sample_match(snapshot, rng=rng, tiered=True)
    updated_cache = snapshot.premise_cache
    if match is None:
        return (*_fallback_common_talk(behavior_id), updated_cache)

    talk_text, now_talk_id = match.text, match.entry_id
    common_behavior_id: str | None = None
    if match.source == CONFIG_TALK_SOURCE:
        talk_cfg = game_config.config_talk.get(now_talk_id)
        unusual_talk_flag = talk_cfg.adv_id if talk_cfg is not None else 0
        draw_setting = normal_config.system_setting.draw_setting
        if (
            (not unusual_talk_flag or match.weight < 100)
            and behavior_id in game_config.config_talk_common_cid_list_by_type
            and draw_setting.get(2, 1) == 1
        ):
            use_common_talk_rate = draw_setting.get(13, 3)
            randint_fn = random.randint if rng is None else rng.randint
            if randint_fn(1, 100) <= use_common_talk_rate * 10:
                talk_text = "{" + behavior_id + "}"
                now_talk_id = ""
                common_behavior_id = behavior_id
    return talk_text, now_talk_id, common_behavior_id, updated_cache


game_config.register_talk_load_listener(register_config_talks)
if game_config.config_talk_data_by_chara_adv:
    register_config_talks()
