"""目标前提规则集与编译环境的声明式清单（供 plugins.rulec 消费）。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import inspect
import struct
from types import CodeType, MappingProxyType

from Script.Config import game_config
from Script.Core import constant
from Script.Design import game_time, handle_npc_ai, handle_premise
from Script.Kernel import schema
from Script.Modules.domains import (
    activity,
    chara_life as _cl,
    dirty,
    entertainment,
    flags,
    h_meters,
    h_state,
    hypnosis,
    location,
    modes,
    needs,
    official,
    playthrough,
    relations as _rel,
    work,
)
from Script.Modules.gameplay_resolution._rulebook_escapes import (
    bind_gameplay_escapes,
)
from plugins import rulec

__all__ = (
    "MAX_MEMO_PREMISES",
    "RulebookManifest",
    "TIER_PRIORITY_THRESHOLD",
    "build_compile_env",
    "build_target_manifest",
    "collect_gate_premise_names",
    "collect_target_premise_names",
    "compute_target_config_hash",
)

MAX_MEMO_PREMISES: int = 256
TIER_PRIORITY_THRESHOLD: float = 100.0

_CHAR_STRUCT_TABLES: tuple[tuple[str, str], ...] = (
    ("flags.of", flags.KEY),
    ("needs.of", needs.KEY),
    ("h_meters.of", h_meters.KEY),
    ("hypnosis.of", hypnosis.KEY),
)

_CHAR_FIELD_GETTERS: tuple[tuple[str, str], ...] = (
    ("flags.get", flags.KEY),
    ("needs.get", needs.KEY),
    ("h_state.get", h_state.KEY),
    ("hypnosis.get", hypnosis.KEY),
    ("dirty.get", dirty.KEY),
)

_CHAR_COL_ACCESSORS: tuple[tuple[str, str, str | None], ...] = (
    ("activity.behavior_id", activity.BEHAVIOR, "behavior_id"),
    ("activity.behavior_start_time", activity.BEHAVIOR, "start_time"),
)

_CHAR_SCALAR_ACCESSORS: tuple[tuple[str, str], ...] = (
    ("activity.dead", activity.DEAD),
    ("chara_life.work_type", _cl.work_type.key),
    ("chara_life.dormitory", _cl.dormitory.key),
    ("chara_life.dormitory_admin_phase", _cl.dormitory_admin_phase.key),
    (
        "chara_life.dormitory_admin_target_room",
        _cl.dormitory_admin_target_room.key,
    ),
    ("chara_life.medical_patient_id", _cl.medical_patient_id.key),
    ("chara_life.surgery_patient_id", _cl.surgery_patient_id.key),
    ("chara_life.book_return_possibility", _cl.book_return_possibility.key),
    ("relations.assistant_character_id", _rel.assistant_character_id.key),
    ("relations.trust", _rel.trust.key),
    ("relations.father_id", _rel.father_id.key),
    ("relations.mother_id", _rel.mother_id.key),
    ("relations.nation", _rel.nation.key),
)

_GLOBAL_COL_ACCESSORS: tuple[tuple[str, str, str | None], ...] = (
    ("modes.time_stop", modes.TIME_STOP, None),
    ("modes.group_sex", modes.GROUP_SEX, None),
    ("modes.sex_class", modes.SEX_CLASS, None),
    ("modes.debug", modes.DEBUG, None),
    ("entertainment.hotel_room", entertainment.HOTEL, None),
    ("location.country", location.KEY, "country"),
    ("work.warden", work.WARDEN, None),
    ("official.office_work", official.WORK, None),
    ("playthrough.game_round", playthrough.ROUND, None),
)

_CLOCK_ACCESSORS: tuple[tuple[str, str], ...] = (
    ("core.clock", "clock"),
    ("game_time.clock_hour", "hour"),
    ("game_time.clock_minute", "minute"),
    ("game_time.clock_day_of_week", "dow"),
    ("clock_hour", "hour"),
    ("clock_minute", "minute"),
    ("clock_day_of_week", "dow"),
)

_HELPER_RULES: tuple[tuple[str, Callable[..., object]], ...] = (
    ("game_time.judge_work_today", game_time.judge_work_today),
    ("game_time.judge_entertainment_time", game_time.judge_entertainment_time),
    ("_sleep_counts", handle_premise._sleep_counts),
)


@dataclass(frozen=True, slots=True)
class RulebookManifest:
    """目标前提规则集、分层目标表与领域无关编译环境的不可变声明清单。"""

    env: rulec.CompileEnv
    rules: Mapping[str, Callable[..., object]]
    premise_order: tuple[str, ...]
    target_premise_names: tuple[str, ...]
    gate_premise_names: tuple[str, ...]
    target_names: tuple[str, ...]
    targets: tuple[rulec.TargetSpec, ...]
    tiers: tuple[rulec.TierSpec, ...]
    config_hash: int


def _walk_code_premises(
    code: CodeType,
    registry: Mapping[str, object],
    fn_to_prem: Mapping[object, str],
    found: set[str],
) -> None:
    """递归扫描代码对象及其嵌套常量中的直接前提调用与字符串前提键。"""
    for attr in code.co_names:
        fn = getattr(handle_premise, attr, None)
        if fn in fn_to_prem:
            found.add(fn_to_prem[fn])
    for item in code.co_consts:
        if isinstance(item, str) and item in registry:
            found.add(item)
        elif isinstance(item, (tuple, frozenset)):
            found.update(
                e for e in item if isinstance(e, str) and e in registry
            )
        elif isinstance(item, CodeType):
            _walk_code_premises(item, registry, fn_to_prem, found)


def _npc_ai_gate_premises() -> set[str]:
    """从 handle_npc_ai 决策入口字节码推导全部门控前提名称。"""
    registry = constant.handle_premise_data
    fn_to_prem: dict[object, str] = {fn: name for name, fn in registry.items()}
    found: set[str] = set()
    for entry in (
        handle_npc_ai.choose_state_machine,
        handle_npc_ai.npc_auto_work_or_entertainment,
    ):
        _walk_code_premises(entry.__code__, registry, fn_to_prem, found)
    return found


def _auto_ai_extra_premises() -> set[str]:
    """收集工作与娱乐自动 AI 配置项中附带的额外前提名称。"""
    wt_specs = (
        s
        for wt in game_config.config_work_type.values()
        for s in (wt.auto_ai_move, wt.auto_ai_work)
    )
    et_specs = (
        s
        for et in game_config.config_entertainment.values()
        for s in (et.auto_ai_move, et.auto_ai_entertainment)
    )
    return {
        s.split("|", 1)[1]
        for s in (*wt_specs, *et_specs)
        if isinstance(s, str) and "|" in s
    }


def collect_target_premise_names() -> tuple[str, ...]:
    """返回目标配置表引用的全部去重排序前提名称。"""
    prems = game_config.config_target_premise_data.values()
    return tuple(sorted({p for ps in prems for p in ps}))


def collect_gate_premise_names() -> tuple[str, ...]:
    """返回从 handle_npc_ai 与自动工作娱乐配置推导的全部门控前提名称。"""
    return tuple(sorted(_npc_ai_gate_premises() | _auto_ai_extra_premises()))


def compute_target_config_hash() -> int:
    """对目标表、前提列表、优先级分层与全部门控前提计算 64 位哈希。"""
    h = hashlib.sha256()
    for tid, cfg in game_config.config_target.items():
        h.update(b"T" + tid.encode("utf-8") + b"\x00")
        h.update(struct.pack("<qi", int(cfg.state_machine_id), int(cfg.type)))
        for prem in game_config.sorted_target_premises(tid):
            h.update(prem.encode("utf-8") + b"\x00")
    for tier_id in sorted(game_config.config_target_type_index):
        h.update(b"L" + struct.pack("<i", int(tier_id)))
        for tid in game_config.config_target_type_index[tier_id]:
            h.update(tid.encode("utf-8") + b"\x00")
    for gate in collect_gate_premise_names():
        h.update(b"G" + gate.encode("utf-8") + b"\x00")
    return int.from_bytes(h.digest()[:8], "little")


def _bind_accessors(env: rulec.CompileEnv, snap: rulec.SchemaSnapshot) -> None:
    """将玩法层领域访问器、时钟原语、前提表与只读逃逸绑定到 CompileEnv。"""
    ap, ak = rulec.AccessorPattern, rulec.AccessorKind
    bind = env.bind_accessor
    for path, table in _CHAR_STRUCT_TABLES:
        bind(ap(path, ak.CHAR_STRUCT, table=table))
    for path, table in _CHAR_FIELD_GETTERS:
        bind(ap(path, ak.CHAR_COL, table=table, field_arg_index=1))
    for path, table, field in _CHAR_COL_ACCESSORS:
        bind(ap(path, ak.CHAR_COL, table=table, field=field))
    for path, table in _CHAR_SCALAR_ACCESSORS:
        bind(ap(path, ak.CHAR_COL, table=table))
    t_pat = ap(
        "activity.target", ak.REF_ROW, table=activity.TARGET, is_target_ref=True
    )
    bind(t_pat)
    for path, tbl, fld in _GLOBAL_COL_ACCESSORS:
        bind(ap(path, ak.GLOBAL_COL, table=tbl, field=fld, row_arg_index=None))
    for path, clock_op in _CLOCK_ACCESSORS:
        bind(ap(path, ak.CLOCK, clock_op=clock_op))
    for path in ("handle_premise.handle_premise", "handle_premise"):
        bind(ap(path, ak.RULE_TABLE, field_arg_index=0, row_arg_index=1))
    g_pat = ap(
        "state_views.global_work_today_0",
        ak.RULE_TABLE,
        field="game_time.judge_work_today",
        is_player_ref=True,
    )
    bind(g_pat)
    wt_slot = snap.char_slot(_cl.work_type.key).slot_id
    st_slot = snap.char_slot(activity.BEHAVIOR, "start_time").slot_id
    env.bind_py_escape(
        "_judge_free_daytime",
        "Script.Design.handle_premise.handle_premise_time._judge_free_daytime",
        read_only=True,
        read_set=rulec.ReadSet(
            self_cols=frozenset((wt_slot,)),
            player_cols=frozenset((st_slot,)),
            clock_day=True,
        ),
        return_type=rulec.ValType.BOOL,
    )
    bind_gameplay_escapes(env, snap)


def build_compile_env(
    layout: schema.SchemaLayout | None = None,
    *,
    enum_codes: Mapping[str, int] | None = None,
    config_hash: int | None = None,
) -> rulec.CompileEnv:
    """构建绑定游戏列布局、历法参数与领域访问器的领域无关 CompileEnv。"""
    resolved = (
        schema.default_schema().column_layout() if layout is None else layout
    )
    snap = rulec.SchemaSnapshot.from_layout(resolved, enum_codes=enum_codes)
    env = rulec.CompileEnv(
        schema=snap,
        pinned_player_cid=0,
        arg0_is_row=True,
        config_hash=(
            compute_target_config_hash() if config_hash is None else config_hash
        ),
        calendar=rulec.CalendarConfig(60, 24, 7, game_time.CLOCK_DOW_OFFSET),
        target_col_slot=snap.char_slot(activity.TARGET).slot_id,
        target_col_is_row_index=False,
        room_col_slot=None,
        primary_int_key=0,
    )
    _bind_accessors(env, snap)
    return env


def _collect_rule_closure(
    premise_order: tuple[str, ...],
) -> dict[str, Callable[..., object]]:
    """从前提入口沿字节码全局引用闭包收集全部被调用前提与纯辅助函数。"""
    registry = constant.handle_premise_data
    fn_to_prem = {fn: name for name, fn in registry.items()}
    rules: dict[str, Callable[..., object]] = {}
    queue: list[Callable[..., object]] = []
    for name in premise_order:
        fn = registry.get(name)
        if fn is None:
            raise KeyError(f"unregistered premise in manifest: {name!r}")
        rules[name] = fn
        queue.append(fn)
    for hname, hfn in _HELPER_RULES:
        if hname not in rules:
            rules[hname] = hfn
            queue.append(hfn)
    visited: set[Callable[..., object]] = set(queue)
    while queue:
        cur = queue.pop()
        code = getattr(cur, "__code__", None)
        globs = getattr(cur, "__globals__", None)
        cur_mod = getattr(cur, "__module__", None)
        if code is None or not isinstance(globs, Mapping):
            continue
        for gname in code.co_names:
            val = globs.get(gname)
            if val is None:
                val = getattr(handle_premise, gname, None)
            cands = val.values() if isinstance(val, Mapping) else (val,)
            for cand in cands:
                if not callable(cand) or cand in visited:
                    continue
                pname = fn_to_prem.get(cand)
                if pname is not None:
                    visited.add(cand)
                    if pname not in rules:
                        rules[pname] = cand
                    queue.append(cand)
                elif (
                    inspect.isfunction(cand)
                    and getattr(cand, "__module__", None) == cur_mod
                ):
                    visited.add(cand)
                    queue.append(cand)
    return rules


def _make_target_specs(
    target_names: tuple[str, ...], prem_id: Mapping[str, int]
) -> tuple[rulec.TargetSpec, ...]:
    """将全部目标配置构造为带排序秩与预计算 req_mask 的 TargetSpec 元组。"""
    s_rank = {tid: r for r, tid in enumerate(sorted(target_names))}
    out: list[rulec.TargetSpec] = []
    for i, tid in enumerate(target_names):
        cfg = game_config.config_target[tid]
        pids = tuple(
            prem_id[p] for p in game_config.sorted_target_premises(tid)
        )
        mask = rulec.build_req_mask(pids)
        out.append(
            rulec.TargetSpec(
                i, int(cfg.state_machine_id), s_rank[tid], mask, pids
            )
        )
    return tuple(out)


def build_target_manifest(
    layout: schema.SchemaLayout | None = None,
    *,
    enum_codes: Mapping[str, int] | None = None,
) -> RulebookManifest:
    """构建覆盖全部目标前提、门控前提与优先级分层目标表的声明式清单。"""
    cfg_hash = compute_target_config_hash()
    env = build_compile_env(layout, enum_codes=enum_codes, config_hash=cfg_hash)
    target_prems = collect_target_premise_names()
    gate_prems = collect_gate_premise_names()
    tset = set(target_prems)
    premise_order = target_prems + tuple(p for p in gate_prems if p not in tset)
    if len(premise_order) > MAX_MEMO_PREMISES:
        raise ValueError(f"premise_order exceeds {MAX_MEMO_PREMISES}")
    prem_id = {name: i for i, name in enumerate(premise_order)}
    t_names = tuple(game_config.config_target.keys())
    t_idx = {tid: i for i, tid in enumerate(t_names)}
    tier_map = game_config.config_target_type_index
    tiers = tuple(
        rulec.TierSpec(
            int(tid),
            tuple(t_idx[t] for t in tier_map[tid]),
            TIER_PRIORITY_THRESHOLD,
        )
        for tid in sorted(tier_map)
    )
    return RulebookManifest(
        env=env,
        rules=MappingProxyType(_collect_rule_closure(premise_order)),
        premise_order=premise_order,
        target_premise_names=target_prems,
        gate_premise_names=gate_prems,
        target_names=t_names,
        targets=_make_target_specs(t_names, prem_id),
        tiers=tiers,
        config_hash=cfg_hash,
    )
