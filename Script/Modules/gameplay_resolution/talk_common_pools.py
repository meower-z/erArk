"""
通用占位符口上池与预编译替换引擎（talk_common_pools）
=====================================================
为 Talk_Common 纸娃娃公共句库提供单遍预编译占位符扫描、跨遍前提缓存共享与
按需惰性构建的 DialoguePool 三级自适应筛选索引，保持与原有概率分布、
无意识与口球门控、分段详细程度及交互对象切换逻辑完全一致。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
import random
import re

from Script.Config import game_config, normal_config
from Script.Core import constant
from Script.Design import handle_premise
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrEq,
    Condition,
    DialoguePool,
    Pred,
    WeightFn,
)

TALK_COMMON_MAX_PASS = 10
""" 通用占位符最多替换的遍数：最坏顺序下嵌套几层就需要几遍，上限防止数据里出现循环嵌套时死循环。 """

_PLACEHOLDER_RE = re.compile(r"\{([^{}]+)\}")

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

_SMALL_POOL_EXACT_FINGERPRINT_LIMIT = 8


@dataclass(frozen=True, slots=True)
class CommonTalkSnapshot:
    """通用口上替换期间的只读求值快照，跨遍共享玩家侧前提记忆表与状态门控。"""

    target_id: int
    action_behavior_id: str
    need_unconscious_premise: bool
    need_self_gag_premise: bool
    need_target_gag_premise: bool
    _premise_cache: dict[str, float] = field(default_factory=dict)

    @property
    def premise_cache(self) -> dict[str, float]:
        """返回本次替换累计的前提求值记忆表。"""
        return self._premise_cache

    def eval_predicate(self, name: str) -> bool:
        """按玩家视角求值单条命名通用口上前提并写入记忆表。"""
        cache_map = self._premise_cache
        if name in cache_map:
            return bool(cache_map[name])
        val: float
        if "CVP" in name:
            val = handle_premise.handle_comprehensive_value_premise(
                0, name.split("_")[1:]
            )
        elif (handler := constant.handle_premise_data.get(name)) is not None:
            val = handler(0)
        else:
            val = 0
            print(f"\ndebug 前提{name}不存在，请检查前提是否正确\n")
        cache_map[name] = val
        return bool(val)


class _CommonTalkSession:
    """单次通用占位符替换会话，按需切换玩家交互对象并跨遍复用快照。"""

    __slots__ = ("_snapshot",)

    def __init__(self) -> None:
        """初始化尚未绑定快照的空替换会话。"""
        self._snapshot: CommonTalkSnapshot | None = None

    def ensure_snapshot(self, character_id: int) -> CommonTalkSnapshot:
        """首次命中已知占位符时按规则切换玩家交互对象并构建只读快照。"""
        if self._snapshot is not None:
            return self._snapshot
        if (
            character_id != 0
            and activity.target(0) != character_id
            and handle_premise.handle_in_player_scene(character_id)
        ):
            activity.set_target(0, character_id)
        target_id = activity.target(0)
        action_behavior_id = activity.behavior(0).behavior_id
        need_unconscious = bool(
            handle_premise.handle_unconscious_flag_ge_1(target_id)
        ) and not bool(handle_premise.handle_unconscious_flag_4(target_id))
        if need_unconscious:
            bdata = game_config.config_behavior.get(action_behavior_id)
            need_unconscious = bdata is None or "技艺" not in bdata.tag
        gag_exempt = action_behavior_id in _GAG_EXEMPT_BEHAVIORS
        need_self_gag = (not gag_exempt) and bool(
            handle_premise.handle_self_now_gag(0)
        )
        need_target_gag = (not gag_exempt) and bool(
            handle_premise.handle_self_now_gag(target_id)
        )
        self._snapshot = CommonTalkSnapshot(
            target_id=target_id,
            action_behavior_id=action_behavior_id,
            need_unconscious_premise=need_unconscious,
            need_self_gag_premise=need_self_gag,
            need_target_gag_premise=need_target_gag,
        )
        return self._snapshot


@cache
def _intern_dynamic_high_weight(
    base_weight: int, fixed_weight: int, dynamic_highs: tuple[str, ...]
) -> WeightFn[CommonTalkSnapshot]:
    """按参数驻留含未内置 high_* 前提的共享动态权重闭包。"""

    def _weight(snapshot: CommonTalkSnapshot) -> float:
        cache_map = snapshot.premise_cache
        w: float = base_weight + sum(cache_map[name] for name in dynamic_highs)
        if w > 0 and fixed_weight > 0:
            w = float(fixed_weight)
        return 0.0 if w <= 0 else w

    return _weight


def _deferred_bad_fixed_weight(raw_value: str) -> WeightFn[CommonTalkSnapshot]:
    """延后解析非法固定权重字面量，仅在条目通过门控后触发原有 ValueError。"""

    def _weight(_snapshot: CommonTalkSnapshot) -> float:
        int(raw_value)
        return 0.0

    return _weight


def decompose_talk_common_row(
    type_id: str, premises: Iterable[str]
) -> tuple[list[Condition], WeightFn[CommonTalkSnapshot] | float]:
    """将通用口上行按 weight_all_to_1_flag=True 语义拆解为门控列表与常权或共享权重函数。"""
    prem_set = frozenset(premises)
    gates: list[Condition] = []
    if "action" in type_id and not any("unconscious" in p for p in prem_set):
        gates.append(AttrEq("need_unconscious_premise", False))
    if "self_now_gag" not in prem_set:
        gates.append(AttrEq("need_self_gag_premise", False))
    if "target_now_gag" not in prem_set:
        gates.append(AttrEq("need_target_gag_premise", False))

    base = 0
    fixed = 0
    bad_fixed: str | None = None
    dyn: list[str] = []
    for p in sorted(prem_set):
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
    if dyn:
        return gates, _intern_dynamic_high_weight(base, fixed, tuple(dyn))
    eff = fixed if base > 0 and fixed > 0 else base
    return gates, (float(eff) if eff > 0 else 0.0)


_part_pools: dict[
    tuple[str, str],
    tuple[tuple[object, ...], DialoguePool[CommonTalkSnapshot, str]],
] = {}
_type_pools: dict[
    str, tuple[tuple[object, ...], DialoguePool[CommonTalkSnapshot, str]]
] = {}


def invalidate(key: str | None = None) -> None:
    """清理通用口上索引缓存；传入 key 时仅清理该占位符及受其影响的短词池。"""
    if key is None:
        _part_pools.clear()
        _type_pools.clear()
        return
    _type_pools.pop(key, None)
    drop_keys = [
        pk
        for pk in _part_pools
        if pk[0] == key
        or (
            key == "common_s"
            and pk[1] == "A"
            and pk[0].endswith("_s")
            and "penis" not in pk[0]
            and "hair" not in pk[0]
        )
    ]
    for pk in drop_keys:
        _part_pools.pop(pk, None)


def _seq_fingerprint(cids: Sequence[str]) -> tuple[object, ...]:
    """计算单个 cid 列表的 O(1) 轻量指纹，小列表覆盖全量前提以捕获测试原位改动。"""
    cfg = game_config.config_talk_common_data
    prem = game_config.config_talk_common_premise_data
    n = len(cids)
    if n == 0:
        return (id(cids), 0)
    if n <= _SMALL_POOL_EXACT_FINGERPRINT_LIMIT:
        items: list[tuple[object, ...]] = []
        for cid in cids:
            row = cfg.get(cid)
            pset = prem.get(cid)
            items.append(
                (
                    cid,
                    id(row),
                    None if row is None else row.type_id,
                    None if pset is None else frozenset(pset),
                )
            )
        return (id(cids), n, tuple(items))
    c0, cm, c1 = cids[0], cids[n // 2], cids[-1]
    r0, r1 = cfg.get(c0), cfg.get(c1)
    p0, p1 = prem.get(c0), prem.get(c1)
    return (
        id(cids),
        n,
        c0,
        cm,
        c1,
        id(r0),
        None if r0 is None else r0.type_id,
        id(r1),
        None if r1 is None else r1.type_id,
        id(p0),
        0 if p0 is None else len(p0),
        id(p1),
        0 if p1 is None else len(p1),
    )


def _pool_fingerprint(
    cids: Sequence[str], extra_cids: Sequence[str] | None = None
) -> tuple[object, ...]:
    """组合配置表身份、长度与列表指纹，作为缓存池一致性键。"""
    cfg = game_config.config_talk_common_data
    prem = game_config.config_talk_common_premise_data
    return (
        id(cfg),
        len(cfg),
        id(prem),
        len(prem),
        _seq_fingerprint(cids),
        None if extra_cids is None else _seq_fingerprint(extra_cids),
    )


def _noop_render(_snapshot: CommonTalkSnapshot) -> str:
    """通用口上条目统一按 entry_id 回查配置行，无需逐条构造渲染闭包。"""
    return ""


def _build_pool(
    name: str, cids: Sequence[str], extra_cids: Sequence[str] | None = None
) -> DialoguePool[CommonTalkSnapshot, str]:
    """按给定的 cid 序列构建并填充通用口上 DialoguePool。"""
    pool: DialoguePool[CommonTalkSnapshot, str] = DialoguePool(
        name, predicate_eval=CommonTalkSnapshot.eval_predicate
    )
    cfg = game_config.config_talk_common_data
    prem = game_config.config_talk_common_premise_data
    sources: tuple[Sequence[str], ...] = (
        (cids,) if extra_cids is None else (cids, extra_cids)
    )
    for seq in sources:
        for cid in seq:
            row = cfg[cid]
            gates, weight = decompose_talk_common_row(
                row.type_id, prem.get(cid, ())
            )
            if isinstance(weight, float) and weight <= 0.0:
                continue
            pool.register(
                weight,
                _noop_render,
                entry_id=cid,
                gates=gates,
            )
    return pool


def _common_s_a_for(
    key: str, part: str, by_part: Mapping[str, Mapping[str, Sequence[str]]]
) -> Sequence[str] | None:
    """部位短词 A 段返回需并入的 common_s A 段 cid 序列，其余情况返回 None。"""
    if (
        part != "A"
        or not key.endswith("_s")
        or "penis" in key
        or "hair" in key
        or key == "common_s"
    ):
        return None
    common_s = by_part.get("common_s")
    return None if common_s is None else common_s.get("A")


def _get_part_pool(
    key: str,
    part: str,
    cids: Sequence[str],
    by_part: Mapping[str, Mapping[str, Sequence[str]]],
) -> DialoguePool[CommonTalkSnapshot, str]:
    """惰性获取并按指纹同步指定 (key, part) 对应的通用口上池。"""
    extra = _common_s_a_for(key, part, by_part)
    fp = _pool_fingerprint(cids, extra)
    cache_key = (key, part)
    cached = _part_pools.get(cache_key)
    if cached is not None and cached[0] == fp:
        return cached[1]
    pool = _build_pool(f"{key}:{part}", cids, extra)
    _part_pools[cache_key] = (fp, pool)
    return pool


def _get_type_pool(
    key: str, cids: Sequence[str]
) -> DialoguePool[CommonTalkSnapshot, str]:
    """惰性获取并按指纹同步指定非分段 key 对应的通用口上池。"""
    fp = _pool_fingerprint(cids)
    cached = _type_pools.get(key)
    if cached is not None and cached[0] == fp:
        return cached[1]
    pool = _build_pool(key, cids)
    _type_pools[key] = (fp, pool)
    return pool


def _select_draw_parts(
    key: str, part_dict: Mapping[str, Sequence[str]]
) -> list[str]:
    """按纸娃娃地文详细程度分档选取本次待拼接的部位分段顺序。"""
    if key not in game_config.config_talk_common_action_part_type_set:
        return list(part_dict)
    parts = [part for part in ("A", "B", "C") if part in part_dict]
    detail_level = normal_config.system_setting.draw_setting.get(20, 1)
    if detail_level == 0:
        return [random.choice(parts)] if parts else []
    if detail_level == 1:
        extra = [part for part in parts if part in ("B", "C")]
        selected = [part for part in parts if part == "A"]
        if extra:
            selected.append(random.choice(extra))
        return selected
    return parts


def _sample_part_text(
    key: str,
    part_dict: Mapping[str, Sequence[str]],
    by_part: Mapping[str, Mapping[str, Sequence[str]]],
    snapshot: CommonTalkSnapshot,
) -> str:
    """从部位分段池中逐段抽样并拼接文本，动作类命中条目末尾追加换行。"""
    chunks: list[str] = []
    cfg = game_config.config_talk_common_data
    for part in _select_draw_parts(key, part_dict):
        pool = _get_part_pool(key, part, part_dict[part], by_part)
        picked = pool.sample_match(snapshot, tiered=True)
        if picked is None:
            continue
        row = cfg[picked.entry_id]
        chunks.append(row.context)
        if "action" in row.type_id:
            chunks.append("\n")
    return "".join(chunks)


def _expand_pass(
    now_talk: str, character_id: int, session: _CommonTalkSession
) -> tuple[str, bool]:
    """对文本执行单遍预编译占位符替换，返回结果文本及是否发生替换。"""
    if "{" not in now_talk:
        return now_talk, False
    by_type = game_config.config_talk_common_cid_list_by_type
    if not by_type:
        return now_talk, False
    by_part = game_config.config_talk_common_cid_list_by_part
    cfg = game_config.config_talk_common_data
    replaced = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal replaced
        key = match.group(1)
        cid_list = by_type.get(key)
        if cid_list is None:
            return match.group(0)
        snapshot = session.ensure_snapshot(character_id)
        part_dict = by_part.get(key)
        if part_dict is not None:
            replaced = True
            return _sample_part_text(key, part_dict, by_part, snapshot)
        picked = _get_type_pool(key, cid_list).sample_match(
            snapshot, tiered=True
        )
        if picked is None:
            return match.group(0)
        replaced = True
        return cfg[picked.entry_id].context

    return _PLACEHOLDER_RE.sub(_replace, now_talk), replaced


def expand_one_pass(now_talk: str, character_id: int) -> str:
    """对文本中的已知通用占位符执行单遍预编译扫描与索引抽样替换。"""
    result, _ = _expand_pass(now_talk, character_id, _CommonTalkSession())
    return result


def expand_talk_common(now_talk: str, character_id: int) -> str:
    """反复展开文本中的嵌套通用占位符直到收敛或达到最大遍数，跨遍共享前提缓存。"""
    if "{" not in now_talk:
        return now_talk
    session = _CommonTalkSession()
    for _ in range(TALK_COMMON_MAX_PASS):
        new_talk, replaced = _expand_pass(now_talk, character_id, session)
        if not replaced or new_talk == now_talk:
            return new_talk
        now_talk = new_talk
        if "{" not in now_talk:
            return now_talk
    return now_talk
