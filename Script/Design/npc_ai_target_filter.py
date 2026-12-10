"""NPC 目标规则 ConditionFilter 初筛索引：按大类惰性构建声明式条件索引并在单次决策内跨层复用快照与缓存。"""

from collections.abc import Callable, Mapping
from typing import Any

from fractions import Fraction
from Script.Config import game_config
from Script.Core import constant
from Script.Design import game_time, handle_premise
from Script.Design.handle_premise import state_views
from Script.Kernel import core
from Script.Modules.domains import (
    action_info,
    activity,
    chara_life,
    flags,
    h_state,
    modes,
    needs,
    physical_exam,
    relations,
    scene_state,
)
from plugins.condition_filter import (
    AttrEq,
    Condition,
    ConditionFilter,
    Pred,
)

_SLEEP_HOURS = frozenset((0, 1, 2, 3, 4, 5, 22, 23))
_SHOWER_HOURS = frozenset((20, 21, 22, 23))
_EAT_HOURS = frozenset((7, 8, 12, 13, 18, 19))

_INT_FLAG_PREMISES: dict[str, tuple[str, int]] = {
    "is_follow_1": ("is_follow", 1),
    "is_follow_3": ("is_follow", 3),
    "is_follow_4": ("is_follow", 4),
    "sleep_flag_0": ("sleep", 0),
    "sleep_flag_1": ("sleep", 1),
    "shower_flag_0": ("shower", 0),
    "shower_flag_1": ("shower", 1),
    "shower_flag_2": ("shower", 2),
    "shower_flag_3": ("shower", 3),
    "shower_flag_4": ("shower", 4),
    "eat_food_flag_1": ("eat_food", 1),
    "eat_food_flag_2": ("eat_food", 2),
    "rest_flag_1": ("rest", 1),
    "pee_flag_1": ("pee", 1),
    "milk_flag_1": ("milk", 1),
    "masturebate_flag_1": ("masturebate", 1),
    "masturebate_flag_2": ("masturebate", 2),
    "masturebate_flag_3": ("masturebate", 3),
    "unconscious_flag_5": ("unconscious_h", 5),
    "swim_flag_0": ("swim", 0),
    "swim_flag_1": ("swim", 1),
    "swim_flag_2": ("swim", 2),
    "bathhouse_entertainment_flag_0": ("bathhouse_entertainment", 0),
    "bathhouse_entertainment_flag_1": ("bathhouse_entertainment", 1),
    "bathhouse_entertainment_flag_2": ("bathhouse_entertainment", 2),
    "help_buy_food_flag_1": ("help_buy_food", 1),
    "help_buy_food_flag_2": ("help_buy_food", 2),
    "help_buy_food_flag_3": ("help_buy_food", 3),
    "help_make_food_flag_1": ("help_make_food", 1),
    "help_make_food_flag_2": ("help_make_food", 2),
    "morning_salutation_flag_0": ("morning_salutation", 0),
    "morning_salutation_flag_1": ("morning_salutation", 1),
    "morning_salutation_flag_2": ("morning_salutation", 2),
    "night_salutation_flag_0": ("night_salutation", 0),
    "night_salutation_flag_1": ("night_salutation", 1),
}
_INT_FLAG_KEYS = frozenset(k for k, _ in _INT_FLAG_PREMISES.values())

_BOOL_FLAG_PREMISES: dict[str, tuple[str, bool, bool]] = {
    "not_follow": ("is_follow", False, False),
    "sleep_h_awake_0": ("sleep_h_awake", False, False),
    "sleep_h_awake_1": ("sleep_h_awake", True, False),
    "self_now_go_to_join_group_sex": ("go_to_join_group_sex", True, False),
    "self_not_go_to_join_group_sex": ("go_to_join_group_sex", False, False),
    "ai_wait": ("wait_flag", True, False),
    "self_tired": ("tired", True, True),
    "self_not_tired": ("tired", False, True),
    "masturebate_to_pl_flag_1": ("npc_masturebate_for_player", True, False),
    "work_maintenance_flag_0": ("work_maintenance", False, True),
    "work_maintenance_flag_1": ("work_maintenance", True, True),
}
_BOOL_FLAG_KEYS = frozenset(
    k for k, _, eq1 in _BOOL_FLAG_PREMISES.values() if not eq1
)
_EQ1_FLAG_KEYS = frozenset(
    k for k, _, eq1 in _BOOL_FLAG_PREMISES.values() if eq1
)

_TIRED_85_FRAC = Fraction(0.84) * 160
_TIRED_10_FRAC = Fraction(0.1) * 160


def _tired_ge_85(n: needs.Needs) -> bool:
    v = n["tired"]
    return v > _TIRED_85_FRAC if type(v) is Fraction else v > 134.4


def _tired_ge_10(n: needs.Needs) -> bool:
    v = n["tired"]
    return v >= _TIRED_10_FRAC if type(v) is Fraction else v >= 16


_NEED_CHECKS: dict[str, Callable[[needs.Needs], bool]] = {
    "tired_ge_100": lambda n: n["tired"] >= 160,
    "tired_ge_85": _tired_ge_85,
    "tired_ge_10": _tired_ge_10,
    "urinate_ge_125": lambda n: n["urine"] >= 360,
    "urinate_ge_80": lambda n: n["urine"] >= 193,
    "hunger_ge_80": lambda n: n["hunger"] > 192,
    "has_milk": lambda n: n["milk"] > 0,
    "mana_is_0": lambda n: n["mana"] == 0,
    "desire_ge_100": lambda n: n["desire"] >= 100,
    "has_drunk": lambda n: n["drunk"] > 0,
}

_BEHAVIOR_CHECKS: dict[str, Callable[[activity.Behavior], bool]] = {
    "move_not_finish": lambda b: bool(b.move_final_target),
    "is_sleeping": lambda b: b.behavior_id == constant.Behavior.SLEEP,
    "is_sleep_time": lambda b: b.start_time.hour in _SLEEP_HOURS,
    "is_shower_time": lambda b: b.start_time.hour in _SHOWER_HOURS,
    "is_eat_time": lambda b: b.start_time.hour in _EAT_HOURS,
}

_SHARED_PRED_PREMISES = (
    "unnormal_2",
    "normal_1267",
    "normal_123467",
    "normal_all",
    "normal_all_except_special_hypnosis",
    "work_time",
    "to_work_time",
    "all_entertainment_time",
    "not_all_entertainment_time",
    "self_in_health_check_action_chain",
    "player_can_be_interact",
    "scene_someone_can_be_interact",
    "in_dor",
    "not_in_dor",
    "assistant_live_together_on",
    "have_office_work_need_to_do",
    "assistant_help_work_1",
    "assistant_morning_salutation_on",
    "assistant_night_salutation_on",
)


def _init_target_premise_gates() -> dict[str, Condition]:
    """构建已核验的 NPC 目标规则声明式必要条件映射表。"""
    gates: dict[str, Condition] = {
        "tired_100": AttrEq("tired_ge_100", True),
        "tired_ge_85": AttrEq("tired_ge_85", True),
        "tired_l_100": AttrEq("tired_ge_100", False),
        "tired_ge_10": AttrEq("tired_ge_10", True),
        "urinate_ge_125": AttrEq("urinate_ge_125", True),
        "urinate_ge_80": AttrEq("urinate_ge_80", True),
        "hunger_ge_80": AttrEq("hunger_ge_80", True),
        "milk_ge_80": AttrEq("has_milk", True),
        "mp_0": AttrEq("mana_is_0", True),
        "desire_point_ge_100": AttrEq("desire_ge_100", True),
        "drunk_level_3": AttrEq("has_drunk", True),
        "move_not_finish": AttrEq("move_not_finish", True),
        "action_not_sleep": AttrEq("is_sleeping", False),
        "sleep_time": AttrEq("is_sleep_time", True),
        "not_sleep_time": AttrEq("is_sleep_time", False),
        "shower_time": AttrEq("is_shower_time", True),
        "not_shower_time": AttrEq("is_shower_time", False),
        "eat_time": AttrEq("is_eat_time", True),
        "place_0": AttrEq("in_player_scene", True),
        "place_1": AttrEq("in_player_scene", False),
        "ai_have_not_wake_up": AttrEq("not_woken_today", True),
        "scene_someone_h_but_not_hidden_sex": AttrEq(
            "scene_has_other_non_hidden_h", True
        ),
        "work_is_library_manager": AttrEq("work_type", 101),
        "work_is_maintenance_engineer": AttrEq("work_type", 21),
        "work_is_hospital_doctor": AttrEq("work_type", 62),
        "work_is_dormitory_manager": AttrEq("work_type", 31),
        "work_is_sex_trainee": AttrEq("work_type", 193),
        "dormitory_manager_action_0": AttrEq("dormitory_admin_phase", 0),
        "dormitory_manager_action_1": AttrEq("dormitory_admin_phase", 1),
        "entertainment_is_swimming": AttrEq("current_entertainment_type", 91),
        "entertainment_is_soak_feet": AttrEq("current_entertainment_type", 171),
        "entertainment_is_steam_sauna": AttrEq(
            "current_entertainment_type", 172
        ),
        "entertainment_is_hydrotherapy_treatment": AttrEq(
            "current_entertainment_type", 173
        ),
        "entertainment_is_onsen_bath": AttrEq(
            "current_entertainment_type", 174
        ),
        "is_assistant": AttrEq("is_assistant", True),
        "not_is_assistant_live_together": AttrEq(
            "is_assistant_live_together", False
        ),
        "group_sex_mode_on": AttrEq("group_sex_mode", True),
        "group_sex_mode_off": AttrEq("group_sex_mode", False),
        "sex_class_mode_on": AttrEq("sex_class_mode", True),
        "sex_class_mode_off": AttrEq("sex_class_mode", False),
        "self_sleep_pills": AttrEq("has_sleep_pills", True),
        "self_not_sleep_pills": AttrEq("has_sleep_pills", False),
        "self_waiting_for_health_check": AttrEq(
            "waiting_for_health_check", True
        ),
        "self_not_waiting_for_health_check": AttrEq(
            "waiting_for_health_check", False
        ),
    }
    for prem, (key, val) in _INT_FLAG_PREMISES.items():
        gates[prem] = AttrEq(f"flag_{key}", val)
    for prem, (key, expected, eq1) in _BOOL_FLAG_PREMISES.items():
        prefix = "eq1_" if eq1 else "bool_"
        gates[prem] = AttrEq(f"{prefix}{key}", expected)
    for prem in _SHARED_PRED_PREMISES:
        gates[prem] = Pred(prem)
    return gates


_TARGET_PREMISE_GATES: dict[str, Condition] = _init_target_premise_gates()
""" 已核验的 NPC 目标规则声明式必要条件表（仅用于 ConditionFilter 初筛） """

_target_tier_filters: dict[
    int | None,
    tuple[object, int, object, int, "TargetTierFilter"],
] = {}
""" 按目标大类（None 表示全目标兜底）缓存的稀疏分桶筛选索引与来源引用快照 """


class TargetSnapshot:
    """单次 choose_state_machine 决策内跨分层复用的惰性角色状态快照。"""

    __slots__ = (
        "character_id",
        "premise_data",
        "_flags",
        "_needs",
        "_behavior",
    )

    def __init__(
        self, character_id: int, premise_data: dict[str, float]
    ) -> None:
        """构造单次 AI 选目标决策的惰性快照，绑定本轮共享的 premise_data。"""
        self.character_id = character_id
        self.premise_data = premise_data
        self._flags: Mapping[str, bool | int] | None = None
        self._needs: needs.Needs | None = None
        self._behavior: activity.Behavior | None = None

    def _get_flags(self) -> Mapping[str, bool | int]:
        """惰性读取并缓存角色标记映射（本轮最多读一次 working）。"""
        if self._flags is None:
            self._flags = flags.of(self.character_id)
        return self._flags

    def _get_needs(self) -> needs.Needs:
        """惰性读取并缓存角色生理需求映射（本轮最多读一次 working）。"""
        if self._needs is None:
            self._needs = needs.of(self.character_id)
        return self._needs

    def _get_behavior(self) -> activity.Behavior:
        """惰性读取并缓存角色行为状态（本轮最多读一次 working）。"""
        if self._behavior is None:
            self._behavior = activity.behavior(self.character_id)
        return self._behavior

    def __getattr__(self, name: str) -> Any:
        """按需分派标记、生理需求与行为类条件属性，由 ConditionFilter 的 attr_cache 缓存。"""
        if name.startswith("flag_") and (key := name[5:]) in _INT_FLAG_KEYS:
            return int(self._get_flags().get(key, 0))
        if name.startswith("bool_") and (key := name[5:]) in _BOOL_FLAG_KEYS:
            return bool(self._get_flags().get(key, 0))
        if name.startswith("eq1_") and (key := name[4:]) in _EQ1_FLAG_KEYS:
            return self._get_flags().get(key, 0) == 1
        if (need_fn := _NEED_CHECKS.get(name)) is not None:
            return need_fn(self._get_needs())
        if (beh_fn := _BEHAVIOR_CHECKS.get(name)) is not None:
            return beh_fn(self._get_behavior())
        raise AttributeError(name)

    @property
    def in_player_scene(self) -> bool:
        """返回角色是否与玩家处于同一场景。"""
        return activity.position_tuple(
            self.character_id
        ) == activity.position_tuple(0)

    @property
    def not_woken_today(self) -> bool:
        """返回角色今日是否尚未起床（与 handle_have_not_wake_up 同口径）。"""
        wake_raw = action_info.wake_time_minutes(self.character_id)
        if wake_raw is not None:
            if wake_raw // 1440 == core.state().clock // 1440:
                return False
        now_time = game_time.now()
        wake_up_time = action_info.get(self.character_id, "wake_time")
        return (
            wake_up_time.day != now_time.day
            and wake_up_time.day != self._get_behavior().start_time.day
        )

    @property
    def scene_has_other_non_hidden_h(self) -> bool:
        """返回同房间是否有除自己外正在非隐奸 H 的角色且房间人数大于 2。"""
        if not state_views.has_any_h_npc():
            return False
        room = state_views.room_of(self.character_id)
        if len(scene_state.occupants_view(room)) <= 2:
            return False
        return any(
            cid != self.character_id
            for cid in state_views.room_non_hidden_h_npcs(room)
        )

    @property
    def work_type(self) -> int:
        """返回角色当前的工作类型编号。"""
        return chara_life.work_type(self.character_id)

    @property
    def dormitory_admin_phase(self) -> int:
        """返回宿管当前巡查阶段编号。"""
        return chara_life.dormitory_admin_phase(self.character_id)

    @property
    def current_entertainment_type(self) -> int:
        """返回角色当前娱乐时段对应的娱乐类型编号，非娱乐时段返回 -1。"""
        idx = game_time.judge_entertainment_time(self.character_id)
        if not idx:
            return -1
        return chara_life.entertainment_type(self.character_id)[idx - 1]

    @property
    def is_assistant(self) -> bool:
        """返回角色是否为当前助理干员。"""
        return (
            self.character_id != 0
            and relations.assistant_character_id(0) == self.character_id
        )

    @property
    def is_assistant_live_together(self) -> bool:
        """返回角色是否同时是当前助理且开启了同居服务（非助理时短路）。"""
        return (
            self.is_assistant
            and relations.assistant_services(self.character_id)[7] == 1
        )

    @property
    def group_sex_mode(self) -> bool:
        """返回全局群交模式是否开启。"""
        return bool(modes.group_sex())

    @property
    def sex_class_mode(self) -> bool:
        """返回全局性技实操课模式是否开启。"""
        return bool(modes.sex_class())

    @property
    def has_sleep_pills(self) -> bool:
        """返回角色是否处于安眠药生效状态。"""
        if self.character_id != 0 and not state_views.has_any_sleep_pills():
            return False
        return bool(h_state.body_item_on(self.character_id, 9))

    @property
    def waiting_for_health_check(self) -> bool:
        """返回角色是否正在等待体检。"""
        return bool(physical_exam.has(physical_exam.WAITING, self.character_id))


def eval_target_pred(snapshot: TargetSnapshot, name: str) -> bool:
    """求值目标筛选中的命名谓词，并将精确非负权重同步写入本轮 premise_data。"""
    premise_data = snapshot.premise_data
    cached = premise_data.get(name)
    if cached is not None:
        return bool(cached)
    value = max(handle_premise.handle_premise(name, snapshot.character_id), 0)
    premise_data[name] = value
    return bool(value)


def _build_target_gates(target_id: str) -> list[Condition]:
    """从单个目标规则的前提集合抽取全部保证必要的声明式条件。"""
    premises = game_config.config_target_premise_data.get(target_id)
    if not premises:
        return []
    gates: list[Condition] = []
    for prem in premises:
        gate = _TARGET_PREMISE_GATES.get(prem)
        if gate is not None:
            gates.append(gate)
        elif prem == "work_is_student":
            from Script.System.Education_System import education_constant

            gates.append(
                AttrEq("work_type", education_constant.STUDENT_WORK_TYPE)
            )
        elif prem == "work_is_teacher":
            from Script.System.Education_System import education_constant

            gates.append(
                AttrEq("work_type", education_constant.TEACHER_WORK_TYPE)
            )
    return gates


_SPARSE_NEED_PREMISES: dict[str, str] = {
    "tired_100": "tired_ge_100",
    "tired_ge_85": "tired_ge_85",
    "urinate_ge_125": "urinate_ge_125",
    "urinate_ge_80": "urinate_ge_80",
    "hunger_ge_80": "hunger_ge_80",
    "milk_ge_80": "has_milk",
    "mp_0": "mana_is_0",
    "desire_point_ge_100": "desire_ge_100",
    "drunk_level_3": "has_drunk",
}

_SPARSE_SNAP_ATTR_PREMISES: dict[str, str] = {
    "ai_have_not_wake_up": "not_woken_today",
    "is_assistant": "is_assistant",
    "self_waiting_for_health_check": "waiting_for_health_check",
}

_GLOBAL_SPARSE_PREMISES: dict[str, Callable[[], bool]] = {
    "scene_someone_h_but_not_hidden_sex": state_views.has_any_h_npc,
    "self_sleep_pills": state_views.has_any_sleep_pills,
}

type _BucketPayload = tuple[
    tuple[tuple[int, str], ...], ConditionFilter[tuple[int, str]] | None
]


def _pack_bucket(
    items: list[tuple[list[Condition], tuple[int, str]]],
) -> _BucketPayload:
    direct: list[tuple[int, str]] = []
    guarded: list[tuple[list[Condition], tuple[int, str]]] = []
    for gates, payload in items:
        if gates:
            guarded.append((gates, payload))
        else:
            direct.append(payload)
    cond_filter = ConditionFilter.build(guarded) if guarded else None
    return (tuple(direct), cond_filter)


def _select_sparse_guard(
    premises: Any,
) -> tuple[str, Any, Condition | None] | None:
    if not premises:
        return None
    ordered = sorted(premises)
    for prem in ordered:
        hit_int = _INT_FLAG_PREMISES.get(prem)
        if hit_int is not None and hit_int[1] != 0:
            key, val = hit_int
            return ("flag_int", (key, val), AttrEq(f"flag_{key}", val))
    for prem in ordered:
        hit_bool = _BOOL_FLAG_PREMISES.get(prem)
        if hit_bool is not None and hit_bool[1]:
            key, _, eq1 = hit_bool
            prefix = "eq1_" if eq1 else "bool_"
            return ("flag_bool", (key, eq1), AttrEq(f"{prefix}{key}", True))
    for prem in ordered:
        if prem in _GLOBAL_SPARSE_PREMISES:
            return ("global", prem, None)
    for prem in ordered:
        need_attr = _SPARSE_NEED_PREMISES.get(prem)
        if need_attr is not None:
            return ("need", need_attr, AttrEq(need_attr, True))
    if "move_not_finish" in premises:
        return ("move", None, AttrEq("move_not_finish", True))
    for prem in ordered:
        snap_attr = _SPARSE_SNAP_ATTR_PREMISES.get(prem)
        if snap_attr is not None:
            return ("snap_attr", snap_attr, AttrEq(snap_attr, True))
    return None


class TargetTierFilter:
    """按稀疏必要门控分桶的 NPC 目标规则筛选器：仅对当前角色激活的少量桶求值。"""

    __slots__ = (
        "_size",
        "_flag_int_map",
        "_flag_bool_map",
        "_global_buckets",
        "_need_buckets",
        "_move_bucket",
        "_snap_attr_buckets",
        "_fallback",
    )

    def __init__(
        self,
        size: int,
        flag_int_map: dict[str, dict[int, _BucketPayload]],
        flag_bool_map: dict[str, tuple[bool, _BucketPayload]],
        global_buckets: tuple[
            tuple[str, Callable[[], bool], _BucketPayload], ...
        ],
        need_buckets: tuple[
            tuple[str, Callable[[needs.Needs], bool], _BucketPayload], ...
        ],
        move_bucket: _BucketPayload | None,
        snap_attr_buckets: tuple[tuple[str, _BucketPayload], ...],
        fallback: _BucketPayload | None,
    ) -> None:
        self._size = size
        self._flag_int_map = flag_int_map
        self._flag_bool_map = flag_bool_map
        self._global_buckets = global_buckets
        self._need_buckets = need_buckets
        self._move_bucket = move_bucket
        self._snap_attr_buckets = snap_attr_buckets
        self._fallback = fallback

    @classmethod
    def build(cls, target_ids: Any) -> "TargetTierFilter":
        flag_int_raw: dict[
            str, dict[int, list[tuple[list[Condition], tuple[int, str]]]]
        ] = {}
        flag_bool_raw: dict[
            str, tuple[bool, list[tuple[list[Condition], tuple[int, str]]]]
        ] = {}
        global_raw: dict[str, list[tuple[list[Condition], tuple[int, str]]]] = (
            {}
        )
        need_raw: dict[str, list[tuple[list[Condition], tuple[int, str]]]] = {}
        move_raw: list[tuple[list[Condition], tuple[int, str]]] = []
        snap_attr_raw: dict[
            str, list[tuple[list[Condition], tuple[int, str]]]
        ] = {}
        fallback_raw: list[tuple[list[Condition], tuple[int, str]]] = []
        size = 0
        premise_table = game_config.config_target_premise_data

        for idx, tid in enumerate(target_ids):
            size += 1
            premises = premise_table.get(tid)
            gates = _build_target_gates(tid)
            guard = _select_sparse_guard(premises)
            payload = (idx, tid)
            if guard is None:
                fallback_raw.append((gates, payload))
                continue
            kind, key, strip_cond = guard
            if strip_cond is not None:
                gates = [g for g in gates if g != strip_cond]
            if kind == "flag_int":
                fkey, fval = key
                flag_int_raw.setdefault(fkey, {}).setdefault(fval, []).append(
                    (gates, payload)
                )
            elif kind == "flag_bool":
                fkey, eq1 = key
                entry = flag_bool_raw.get(fkey)
                if entry is None:
                    flag_bool_raw[fkey] = (eq1, [(gates, payload)])
                else:
                    entry[1].append((gates, payload))
            elif kind == "global":
                global_raw.setdefault(key, []).append((gates, payload))
            elif kind == "need":
                need_raw.setdefault(key, []).append((gates, payload))
            elif kind == "move":
                move_raw.append((gates, payload))
            else:
                snap_attr_raw.setdefault(key, []).append((gates, payload))

        flag_int_map = {
            fkey: {fval: _pack_bucket(items) for fval, items in vmap.items()}
            for fkey, vmap in flag_int_raw.items()
        }
        flag_bool_map = {
            fkey: (eq1, _pack_bucket(items))
            for fkey, (eq1, items) in flag_bool_raw.items()
        }
        global_buckets = tuple(
            (prem, _GLOBAL_SPARSE_PREMISES[prem], _pack_bucket(items))
            for prem, items in global_raw.items()
        )
        need_buckets = tuple(
            (attr, _NEED_CHECKS[attr], _pack_bucket(items))
            for attr, items in need_raw.items()
        )
        move_bucket = _pack_bucket(move_raw) if move_raw else None
        snap_attr_buckets = tuple(
            (attr, _pack_bucket(items)) for attr, items in snap_attr_raw.items()
        )
        fallback = _pack_bucket(fallback_raw) if fallback_raw else None
        return cls(
            size,
            flag_int_map,
            flag_bool_map,
            global_buckets,
            need_buckets,
            move_bucket,
            snap_attr_buckets,
            fallback,
        )

    def __len__(self) -> int:
        return self._size

    def match(
        self,
        snapshot: TargetSnapshot,
        predicate_eval: Callable[
            [TargetSnapshot, str], bool
        ] = eval_target_pred,
        *,
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[tuple[int, str]]:
        if self._size == 0:
            return []
        a_cache = {} if attr_cache is None else attr_cache
        p_cache = {} if pred_cache is None else pred_cache
        matched: list[tuple[int, str]] = []

        def _run_bucket(bucket: _BucketPayload) -> None:
            direct, cf = bucket
            if direct:
                matched.extend(direct)
            if cf is not None:
                matched.extend(
                    cf.match(
                        snapshot,
                        predicate_eval,
                        attr_cache=a_cache,
                        pred_cache=p_cache,
                    )
                )

        if self._flag_int_map or self._flag_bool_map:
            ch_flags = snapshot._get_flags()
            if ch_flags:
                flag_int_map = self._flag_int_map
                flag_bool_map = self._flag_bool_map
                for fkey, fval in ch_flags.items():
                    if not fval:
                        continue
                    if (
                        flag_int_map
                        and (vmap := flag_int_map.get(fkey)) is not None
                    ):
                        if (bucket := vmap.get(int(fval))) is not None:
                            _run_bucket(bucket)
                    if (
                        flag_bool_map
                        and (bentry := flag_bool_map.get(fkey)) is not None
                    ):
                        eq1, bucket = bentry
                        if fval == 1 if eq1 else bool(fval):
                            _run_bucket(bucket)

        if self._move_bucket is not None:
            mv = a_cache.get("move_not_finish")
            if mv is None:
                mv = bool(snapshot._get_behavior().move_final_target)
                a_cache["move_not_finish"] = mv
            if mv:
                _run_bucket(self._move_bucket)

        if self._need_buckets:
            ch_needs = snapshot._get_needs()
            for attr, check_fn, bucket in self._need_buckets:
                val = a_cache.get(attr)
                if val is None:
                    val = check_fn(ch_needs)
                    a_cache[attr] = val
                if val:
                    _run_bucket(bucket)

        if self._global_buckets:
            for prem, global_check, bucket in self._global_buckets:
                val = p_cache.get(prem)
                if val is None:
                    val = global_check()
                    p_cache[prem] = val
                if val:
                    _run_bucket(bucket)

        if self._snap_attr_buckets:
            for attr, bucket in self._snap_attr_buckets:
                val = a_cache.get(attr)
                if val is None:
                    val = getattr(snapshot, attr)
                    a_cache[attr] = val
                if val:
                    _run_bucket(bucket)

        if self._fallback is not None:
            _run_bucket(self._fallback)

        return matched


def get_target_filter(tier: int | None) -> TargetTierFilter:
    """获取指定大类（或 None 对应的全目标兜底）的惰性稀疏分桶筛选器，底层表变更时自动重建。"""
    if tier is None:
        source: object = game_config.config_target
        source_len = len(game_config.config_target)
    else:
        source = game_config.config_target_type_index[tier]
        source_len = len(game_config.config_target_type_index[tier])
    premise_table = game_config.config_target_premise_data
    premise_len = len(premise_table)

    cached = _target_tier_filters.get(tier)
    if (
        cached is not None
        and cached[0] is source
        and cached[1] == source_len
        and cached[2] is premise_table
        and cached[3] == premise_len
    ):
        return cached[4]

    target_ids = (
        game_config.config_target.keys()
        if tier is None
        else game_config.config_target_type_index[tier]
    )
    tier_filter = TargetTierFilter.build(target_ids)
    _target_tier_filters[tier] = (
        source,
        source_len,
        premise_table,
        premise_len,
        tier_filter,
    )
    return tier_filter


def match_target_tier(
    tier: int | None,
    snapshot: TargetSnapshot,
    attr_cache: dict[str, Any],
    pred_cache: dict[str, bool],
    searched_tiers: set[int],
    null_target_set: set[str],
) -> list[str]:
    """用对应大类的 ConditionFilter 初筛候选目标，按配置原始顺序返回待精确计权的目标id列表。"""
    matched = get_target_filter(tier).match(
        snapshot,
        eval_target_pred,
        attr_cache=attr_cache,
        pred_cache=pred_cache,
    )
    if tier is None and (searched_tiers or null_target_set):
        cfg_table = game_config.config_target
        matched = [
            item
            for item in matched
            if cfg_table[item[1]].type not in searched_tiers
            and item[1] not in null_target_set
        ]
    if len(matched) > 1:
        matched.sort()
    return [tid for _, tid in matched]
