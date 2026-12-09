"""状态触发事件：按行为建立声明式门控预筛索引，处理角色事件触发并构建与显示事件文本。"""

from collections.abc import Mapping
from dataclasses import dataclass
import os
import random
from typing import Any

from Script.Config import game_config
from Script.Core import constant, game_type
from Script.Design import talk
from Script.Modules.domains import (
    activity,
    flags,
    h_state,
    history,
    identity,
    relations,
    scene_state,
)
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol.narrative_payloads import StoryPayload, Text
from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
    ConditionFilter,
)

_handle_premise = None
""" handle_premise 模块的延迟导入缓存（规避循环导入，同时消除每次事件判定重复导入的开销） """

_TRIG_IN = 1
_TRIG_NOT_IN = 2
_TRIG_TODAY_IN = 4
_TRIG_TODAY_NOT_IN = 8

_EVENT_PREMISE_GATES: dict[str, Condition] = {
    "sys_0": AttrEq("is_player", True),
    "sys_1": AttrEq("is_player", False),
    "option_son": AttrEq("allow_option_son", True),
    "place_0": AttrEq("in_player_scene", True),
    "place_1": AttrEq("in_player_scene", False),
    "place_10": AttrEq("room_occupant_count", 2),
    "place_over_one": AttrEq("room_has_others", True),
    "help_buy_food_flag_3": AttrEq("flag_help_buy_food", 3),
    "help_make_food_flag_2": AttrEq("flag_help_make_food", 2),
    "masturebate_to_pl_flag_1": AttrEq("bool_npc_masturebate_for_player", True),
    "move_to_ladies_only": AttrEq("move_to_ladies_only", True),
    "move_to_someone_masturebate": AttrEq("arrived_move_target", True),
    "is_follow": AttrEq("bool_is_follow", True),
    "is_assistant": AttrEq("is_assistant", True),
    "t_is_assistant": AttrEq("target_is_assistant", True),
    "not_h": AttrEq("not_h", True),
    "h_in_bathroom": AttrEq("h_in_bathroom", True),
    "in_dr_room": AttrContains("scene_tags", "Dr_room"),
    "in_bar": AttrContains("scene_tags", "Bar"),
    "in_gym_room": AttrContains("scene_tags", "Gym"),
}
""" 已核验的纯声明式事件必要门控表：仅做初筛，不替代后续精细前提计权 """


@dataclass(frozen=True, slots=True)
class _EventEntry:
    """事件预筛索引中的单条事件载荷，保存确定性排序元数据、预排序前提与触发记录掩码。"""

    event_id: str
    bucket: int
    index: int
    event_adv_id: int
    sorted_premises: tuple[str, ...]
    trig_mask: int


class _EventSnapshot:
    """单次事件筛选查询的惰性属性快照，配合 ConditionFilter 的 attr_cache 按需计算并缓存。"""

    __slots__ = (
        "character_id",
        "event_before_instrust_flag",
        "_behavior",
        "_flags",
        "_self_adv",
        "_target_adv",
    )

    def __init__(
        self,
        character_id: int,
        event_before_instrust_flag: bool,
        behavior: activity.Behavior,
    ) -> None:
        """构造单次事件查询的惰性快照。"""
        self.character_id = character_id
        self.event_before_instrust_flag = event_before_instrust_flag
        self._behavior = behavior
        self._flags: Mapping[str, bool | int] | None = None
        self._self_adv: int | None = None
        self._target_adv: int | None = None

    def _get_flags(self) -> Mapping[str, bool | int]:
        """惰性读取并缓存本角色的标记映射。"""
        if self._flags is None:
            self._flags = flags.of(self.character_id)
        return self._flags

    def __getattr__(self, name: str) -> Any:
        """动态提供 flag_/bool_ 标记门控属性，由 ConditionFilter 的 attr_cache 缓存。"""
        if name.startswith("flag_"):
            return int(self._get_flags().get(name[5:], 0))
        if name.startswith("bool_"):
            return bool(self._get_flags().get(name[5:], 0))
        raise AttributeError(name)

    @property
    def is_player(self) -> bool:
        """返回角色是否为玩家（cid == 0）。"""
        return self.character_id == 0

    @property
    def allow_option_son(self) -> bool:
        """常规状态触发入口恒不放行 option_son 子事件（handle_option_son 恒返回 0）。"""
        return False

    @property
    def self_adv(self) -> int:
        """返回角色自身的 adv 编号（单次查询内缓存）。"""
        if self._self_adv is None:
            self._self_adv = identity.of(self.character_id).adv
        return self._self_adv

    @property
    def target_adv(self) -> int:
        """返回角色当前交互对象的 adv 编号（单次查询内缓存）。"""
        if self._target_adv is None:
            self._target_adv = identity.of(
                activity.target(self.character_id)
            ).adv
        return self._target_adv

    @property
    def participant_advs(self) -> tuple[int, ...]:
        """返回自身与交互对象的 adv 编号元组，供 any 桶包含门控匹配。"""
        s, t = self.self_adv, self.target_adv
        return (s,) if s == t else (s, t)

    @property
    def in_player_scene(self) -> bool:
        """返回角色是否与玩家处于同一场景。"""
        return activity.position_tuple(
            self.character_id
        ) == activity.position_tuple(0)

    @property
    def room_occupant_count(self) -> int:
        """返回角色所在房间的总人数。"""
        return len(scene_state.room_occupants(self.character_id))

    @property
    def room_has_others(self) -> bool:
        """返回角色所在房间是否存在除自己以外的其他角色。"""
        return len(scene_state.room_occupants(self.character_id)) > 1

    @property
    def is_assistant(self) -> bool:
        """返回角色是否为当前助理干员。"""
        return (
            self.character_id != 0
            and relations.assistant_character_id(0) == self.character_id
        )

    @property
    def target_is_assistant(self) -> bool:
        """返回交互对象是否为当前助理干员。"""
        tid = activity.target(self.character_id)
        return tid != 0 and relations.assistant_character_id(0) == tid

    @property
    def not_h(self) -> bool:
        """返回玩家与玩家交互对象是否均不处于 H 模式。"""
        return not (
            flags.get(0, "is_h") or flags.get(activity.target(0), "is_h")
        )

    @property
    def h_in_bathroom(self) -> bool:
        """返回角色是否正在浴室中 H。"""
        return bool(h_state.get(self.character_id, "h_in_bathroom"))

    @property
    def arrived_move_target(self) -> bool:
        """返回角色当前位置是否已抵达本步移动目标。"""
        return self._behavior.move_target == activity.position(
            self.character_id
        )

    @property
    def scene_tags(self) -> list[str] | tuple[str, ...]:
        """返回角色当前所在场景的标签集合。"""
        scene_path = os.sep.join(activity.position(self.character_id))
        return constant.scene_data[scene_path].scene_tag

    @property
    def move_to_ladies_only(self) -> bool:
        """返回角色是否已抵达女士止步场景。"""
        return self.arrived_move_target and "Ladies_Only" in self.scene_tags


@dataclass(frozen=True, slots=True)
class _EventSlot:
    """按 (before_flag, is_player) 切分后的事件分桶筛选索引。"""

    generic_other: ConditionFilter[_EventEntry] | None
    generic_in_player_scene: ConditionFilter[_EventEntry] | None
    by_self_adv: Mapping[int, ConditionFilter[_EventEntry]]
    by_target_adv: Mapping[int, ConditionFilter[_EventEntry]]
    by_any_adv: Mapping[int, ConditionFilter[_EventEntry]]
    need_target_adv: bool


@dataclass(frozen=True, slots=True)
class _BehaviorEventIndex:
    """单个 behavior_id 的四象限事件分区索引：(before=False/True) × (is_player=False/True)。"""

    slots: tuple[
        _EventSlot | None,
        _EventSlot | None,
        _EventSlot | None,
        _EventSlot | None,
    ]


_event_index: dict[
    str, tuple[object, int, object, int, _BehaviorEventIndex]
] = {}
""" 事件预筛索引缓存：behavior_id -> (事件id列表引用, 长度, 配置表引用, 长度, 分区索引) """


def _build_event_gates(
    event_config: game_type.Event,
    *,
    drop_structural_gates: bool = False,
) -> tuple[list[Condition], int, int]:
    """为单条事件配置抽取全部保证必要的声明式门控及专属性分桶信息。"""
    gates: list[Condition] = []
    premise = event_config.premise
    if event_config.type == 1 and not drop_structural_gates:
        gates.append(AttrEq("event_before_instrust_flag", False))

    adv_id = event_config.adv_id
    if adv_id in {"", "0", 0}:
        bucket, event_adv_id = 0, 0
    else:
        event_adv_id = int(adv_id)
        has_sys0, has_sys1 = "sys_0" in premise, "sys_1" in premise
        if has_sys0 and has_sys1:
            bucket = 5
            if not drop_structural_gates:
                gates.append(AttrEq("self_adv", event_adv_id))
                gates.append(AttrEq("target_adv", event_adv_id))
        elif has_sys0:
            bucket = 1
            if not drop_structural_gates:
                gates.append(AttrEq("target_adv", event_adv_id))
        elif has_sys1:
            bucket = 2
            if not drop_structural_gates:
                gates.append(AttrEq("self_adv", event_adv_id))
        else:
            bucket = 3
            if not drop_structural_gates:
                gates.append(AttrContains("participant_advs", event_adv_id))

    for prem in premise:
        if drop_structural_gates and prem in {"sys_0", "sys_1", "option_son"}:
            continue
        if drop_structural_gates and bucket == 0 and prem == "place_0":
            continue
        if (gate := _EVENT_PREMISE_GATES.get(prem)) is not None:
            gates.append(gate)
    return gates, bucket, event_adv_id


def _build_slot(
    raw_entries: list[tuple[list[Condition], _EventEntry, bool]],
) -> _EventSlot | None:
    if not raw_entries:
        return None
    generic_other_items: list[tuple[list[Condition], _EventEntry]] = []
    generic_pl_items: list[tuple[list[Condition], _EventEntry]] = []
    self_adv_items: dict[int, list[tuple[list[Condition], _EventEntry]]] = {}
    target_adv_items: dict[int, list[tuple[list[Condition], _EventEntry]]] = {}
    any_adv_items: dict[int, list[tuple[list[Condition], _EventEntry]]] = {}
    for gates, entry, req_in_pl in raw_entries:
        b = entry.bucket
        if b == 0:
            if req_in_pl:
                generic_pl_items.append((gates, entry))
            else:
                generic_other_items.append((gates, entry))
        elif b == 1:
            target_adv_items.setdefault(entry.event_adv_id, []).append(
                (gates, entry)
            )
        elif b == 2:
            self_adv_items.setdefault(entry.event_adv_id, []).append(
                (gates, entry)
            )
        elif b == 3:
            any_adv_items.setdefault(entry.event_adv_id, []).append(
                (gates, entry)
            )
    by_self = {
        adv: ConditionFilter.build(items)
        for adv, items in self_adv_items.items()
    }
    by_target = {
        adv: ConditionFilter.build(items)
        for adv, items in target_adv_items.items()
    }
    by_any = {
        adv: ConditionFilter.build(items)
        for adv, items in any_adv_items.items()
    }
    return _EventSlot(
        generic_other=(
            ConditionFilter.build(generic_other_items)
            if generic_other_items
            else None
        ),
        generic_in_player_scene=(
            ConditionFilter.build(generic_pl_items)
            if generic_pl_items
            else None
        ),
        by_self_adv=by_self,
        by_target_adv=by_target,
        by_any_adv=by_any,
        need_target_adv=bool(by_target or by_any),
    )


def _get_event_index(behavior_id: str) -> _BehaviorEventIndex:
    """获取指定行为的事件分区预筛索引（按前/后置、玩家/NPC 与 adv_id 哈希分桶）。"""
    event_ids = game_config.config_event_status_data.get(behavior_id, ())
    config_table = game_config.config_event
    cached = _event_index.get(behavior_id)
    if (
        cached is not None
        and cached[0] is event_ids
        and cached[1] == len(event_ids)
        and cached[2] is config_table
        and cached[3] == len(config_table)
    ):
        return cached[4]

    buckets: tuple[
        list[tuple[list[Condition], _EventEntry, bool]],
        list[tuple[list[Condition], _EventEntry, bool]],
        list[tuple[list[Condition], _EventEntry, bool]],
        list[tuple[list[Condition], _EventEntry, bool]],
    ] = ([], [], [], [])
    for idx, event_id in enumerate(event_ids):
        event_config = config_table[event_id]
        premise = event_config.premise
        if "option_son" in premise:
            continue
        has_sys0 = "sys_0" in premise
        has_sys1 = "sys_1" in premise
        if has_sys0 and has_sys1:
            continue
        gates, bucket, event_adv_id = _build_event_gates(
            event_config, drop_structural_gates=True
        )
        trig_mask = (
            (_TRIG_IN if "this_event_in_triggered_record" in premise else 0)
            | (
                _TRIG_NOT_IN
                if "this_event_not_in_triggered_record" in premise
                else 0
            )
            | (
                _TRIG_TODAY_IN
                if "this_event_in_today_triggered_record" in premise
                else 0
            )
            | (
                _TRIG_TODAY_NOT_IN
                if "this_event_not_in_today_triggered_record" in premise
                else 0
            )
        )
        entry = _EventEntry(
            event_id=event_id,
            bucket=bucket,
            index=idx,
            event_adv_id=event_adv_id,
            sorted_premises=tuple(sorted(premise)) if premise else (),
            trig_mask=trig_mask,
        )
        req_in_pl = bucket == 0 and "place_0" in premise
        allow_before = event_config.type != 1
        allow_player = not has_sys1
        allow_npc = not has_sys0
        item = (gates, entry, req_in_pl)
        if allow_npc:
            buckets[0].append(item)
            if allow_before:
                buckets[2].append(item)
        if allow_player:
            buckets[1].append(item)
            if allow_before:
                buckets[3].append(item)

    idx_obj = _BehaviorEventIndex(
        slots=(
            _build_slot(buckets[0]),
            _build_slot(buckets[1]),
            _build_slot(buckets[2]),
            _build_slot(buckets[3]),
        )
    )
    _event_index[behavior_id] = (
        event_ids,
        len(event_ids),
        config_table,
        len(config_table),
        idx_obj,
    )
    return idx_obj


@dataclass(frozen=True, slots=True)
class EventText:
    """不可变的事件文本结果，保存待显示的文本、样式与事件元数据。"""

    event_id: str
    character_id: int
    event_type: int
    text: str
    style: str


def build_event_text(
    event_id: str, character_id: int, event_type: int
) -> EventText:
    """构建事件文本，按序执行位置检查、自定义事件切换、分段截取、代码词展开与样式判定。"""
    text = ""
    style = "standard"
    if activity.position(0) not in (
        activity.position(character_id),
        activity.behavior(character_id).move_target,
    ):
        return EventText(event_id, character_id, event_type, text, style)
    diy_event_flag = False
    if activity.event(character_id).chara_diy_event_flag:
        event_id = activity.event(character_id).event_id
        if game_config.config_event[event_id].text.count("|") < 2:
            return EventText(event_id, character_id, event_type, text, style)
        activity.update_event(character_id, chara_diy_event_flag=False)
        diy_event_flag = True
    event_data = game_config.config_event[event_id]
    son_event_flag = "option_son" in event_data.premise or any(
        "CVP_A1_Son" in premise for premise in event_data.premise
    )
    if son_event_flag and "|" in event_data.text:
        text = "\n" + event_data.text.split("|")[1]
    elif diy_event_flag and "|" in event_data.text:
        text = "\n" + event_data.text.split("|")[2]
    else:
        text = "\n" + event_data.text
    text = talk.code_text_to_draw_text(text, character_id)
    if event_data.adv_id not in {"", "0", 0}:
        character_data = identity.of(character_id)
        target_data = identity.of(activity.target(character_id))
        if character_data.text_color:
            style = character_data.name
        elif target_data.text_color:
            style = target_data.name
    return EventText(event_id, character_id, event_type, text, style)


def show_event_text(event_text: EventText) -> None:
    """在事件文本非空时整理换行，并按样式与配置宽度发成纯剧情载荷。"""
    text = event_text.text
    if text:
        lines = (
            text.replace(r"\n", "\n").split("\n")
            if r"\n" in text
            else text.splitlines()
        )
        prose = Text(
            "".join(f"{line}\n" for line in lines),
            style=event_text.style,
            use_text_width=True,
        )
        narrative_hooks.emit_story(StoryPayload(story=(prose,)))


def handle_event(
    character_id: int, event_before_instrust_flag: bool = False
) -> EventText | None:
    """处理状态触发事件：按前/后置、玩家/NPC 与 adv_id O(1) 分桶初筛，再对存活候选精确计权与抽签。"""
    behavior = activity.behavior(character_id)
    behavior_id = behavior.behavior_id
    if behavior_id not in game_config.config_event_status_data:
        return None
    part = _get_event_index(behavior_id)
    is_player = character_id == 0
    slot = part.slots[(2 if event_before_instrust_flag else 0) | int(is_player)]
    if slot is None:
        return None

    filters: list[ConditionFilter[_EventEntry]] = []
    if slot.generic_other is not None:
        filters.append(slot.generic_other)
    if slot.generic_in_player_scene is not None and (
        is_player
        or activity.position_tuple(character_id) == activity.position_tuple(0)
    ):
        filters.append(slot.generic_in_player_scene)

    self_adv: int | None = None
    target_adv: int | None = None
    if slot.by_self_adv or slot.need_target_adv:
        if slot.by_self_adv or slot.by_any_adv:
            self_adv = identity.of(character_id).adv
            f_self = slot.by_self_adv.get(self_adv)
            if f_self is not None:
                filters.append(f_self)
            f_any_self = slot.by_any_adv.get(self_adv)
            if f_any_self is not None:
                filters.append(f_any_self)
        if slot.need_target_adv:
            tid = activity.target(character_id)
            target_adv = (
                self_adv
                if (tid == character_id and self_adv is not None)
                else identity.of(tid).adv
            )
            f_tgt = slot.by_target_adv.get(target_adv)
            if f_tgt is not None:
                filters.append(f_tgt)
            if target_adv != self_adv:
                f_any_tgt = slot.by_any_adv.get(target_adv)
                if f_any_tgt is not None:
                    filters.append(f_any_tgt)

    if not filters:
        return None

    snapshot = _EventSnapshot(
        character_id, event_before_instrust_flag, behavior
    )
    if self_adv is not None:
        snapshot._self_adv = self_adv
    if target_adv is not None:
        snapshot._target_adv = target_adv

    if len(filters) == 1:
        matched = filters[0].match(snapshot)
    else:
        attr_cache: dict[str, Any] = {}
        matched = []
        for f in filters:
            matched.extend(f.match(snapshot, attr_cache=attr_cache))
    if not matched:
        return None
    if len(matched) > 1:
        resolved_self_adv = snapshot.self_adv
        matched.sort(
            key=lambda entry: (
                (
                    (3 if entry.event_adv_id == resolved_self_adv else 4)
                    if entry.bucket == 3
                    else entry.bucket
                ),
                entry.index,
            )
        )
    global _handle_premise
    if _handle_premise is None:
        from Script.Design import handle_premise as _handle_premise_module

        _handle_premise = _handle_premise_module
    handle_premise = _handle_premise
    weighted_event_ids: list[str] = []
    weighted_values: list[float] = []
    calculated_premise_dict: dict[str, float] = {}
    for entry in matched:
        event_id = entry.event_id
        trig_mask = entry.trig_mask
        if trig_mask:
            if trig_mask & _TRIG_IN and not history.triggered(event_id):
                continue
            if trig_mask & _TRIG_NOT_IN and history.triggered(event_id):
                continue
            if trig_mask & _TRIG_TODAY_IN and not history.triggered_today(
                event_id
            ):
                continue
            if trig_mask & _TRIG_TODAY_NOT_IN and history.triggered_today(
                event_id
            ):
                continue
        if entry.sorted_premises:
            now_weight, calculated_premise_dict = (
                handle_premise.get_weight_from_premise_dict(
                    entry.sorted_premises,
                    character_id,
                    calculated_premise_dict,
                    unconscious_pass_flag=True,
                    presorted=True,
                )
            )
        else:
            now_weight = 1
        if now_weight:
            weighted_event_ids.append(event_id)
            weighted_values.append(now_weight)
    if weighted_event_ids:
        now_event_id = random.choices(
            weighted_event_ids, weights=weighted_values, k=1
        )[0]
        event_config = game_config.config_event[now_event_id]
        if event_config.type == 2 and "10012" in event_config.effect:
            activity.update_event(character_id, skip_instruct_talk=True)
        return build_event_text(now_event_id, character_id, event_config.type)
    return None
