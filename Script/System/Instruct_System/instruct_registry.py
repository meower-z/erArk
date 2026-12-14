"""
指令登记桥（instruct_registry）
===============================
将旧版指令注册与行动开始阶段钩子和 plugins.instruct_registry 衔接为统一映射，
同步更新 Script.Core.constant 中的指令查表字典与 start_parts 映射。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from fractions import Fraction
from functools import partial, wraps
from typing import Any, ParamSpec, TypeVar, cast

from plugins import instruct_registry as _instruct_registry
from Script.Config import game_config
from Script.Core import constant, constant_promise
from Script.Kernel import contract, core
from Script.Modules.gameplay_resolution import intent

InstructParams = ParamSpec("InstructParams")
""" 指令处理函数的参数 """
InstructReturn = TypeVar("InstructReturn")
""" 指令处理函数的返回值 """
type StartPart = Callable[[int, intent.Intent], None]
""" 一个指令在行动开始时自己的代码：角色id、意图 """

INSTRUCT_TYPE_MAP: dict[str, int] = {
    "SYSTEM": constant.InstructType.SYSTEM,
    "DAILY": constant.InstructType.DAILY,
    "PLAY": constant.InstructType.PLAY,
    "WORK": constant.InstructType.WORK,
    "ARTS": constant.InstructType.ARTS,
    "OBSCENITY": constant.InstructType.OBSCENITY,
    "SEX": constant.InstructType.SEX,
    "STUDY": 7,
}
""" CSV 指令大类名称到 InstructType 数值的映射 """

SUB_TYPE_MAP: dict[str, int] = {
    "0": 0,
    "BASE": constant.SexInstructSubType.BASE,
    "FOREPLAY": constant.SexInstructSubType.FOREPLAY,
    "WAIT_UPON": constant.SexInstructSubType.WAIT_UPON,
    "DRUG": constant.SexInstructSubType.DRUG,
    "ITEM": constant.SexInstructSubType.ITEM,
    "INSERT": constant.SexInstructSubType.INSERT,
    "SM": constant.SexInstructSubType.SM,
    "ARTS": constant.SexInstructSubType.ARTS,
}
""" CSV 性爱指令子类名称到 SexInstructSubType 数值的映射 """


@dataclass(frozen=True, slots=True)
class _ResolvedMeta:
    instruct_type: int
    name: str
    premises: set[str]
    behavior_id: str
    sub_type: int
    cid: int | None


_managed_instructs: dict[str, _ResolvedMeta] = {}
start_parts: dict[str, StartPart] = {}
""" 名字到指令自己的开始代码 """
_managed_starts: set[str] = set()


class _LegacyInstructAdapter:
    """包装旧版指令处理函数以便统一登记至 plugins.instruct_registry 并保留原始可调用对象"""

    __slots__ = ("instruct_id", "func")

    def __init__(self, instruct_id: str, func: Callable[..., object]) -> None:
        self.instruct_id = instruct_id
        self.func = func

    def __call__(
        self,
        _handle: contract.WriteHandle,
        _ctx: _instruct_registry.InstructContext,
    ) -> _instruct_registry.InstructResult:
        result = self.func()
        return result if type(result) is int else None


def _as_json(value: object) -> core.JSON:
    if value is None or isinstance(value, (bool, int, float, Fraction, str)):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(_as_json(item) for item in value)
    if isinstance(value, Mapping):
        return _json_dict(value)
    raise TypeError(f"unsupported Intent JSON value: {value!r}")


def _json_dict(mapping: Mapping[Any, Any]) -> dict[str, core.JSON]:
    out: dict[str, core.JSON] = {}
    for key, value in mapping.items():
        if not isinstance(key, str):
            raise TypeError(f"Intent mapping keys must be str, got {key!r}")
        out[key] = _as_json(value)
    return out


def _context_to_intent(
    ctx: _instruct_registry.InstructStartContext,
) -> intent.Intent:
    chosen = intent.Intent(
        behavior_id=ctx.behavior_id,
        minutes=ctx.minutes,
        args=_json_dict(ctx.args),
    )
    if ctx.target is not None:
        chosen["target"] = int(ctx.target)
    payload = ctx.payload
    if not isinstance(payload, Mapping):
        return chosen
    if "target" not in chosen and type(payload.get("target")) is int:
        chosen["target"] = payload["target"]
    if not chosen["args"] and isinstance(payload.get("args"), Mapping):
        chosen["args"] = _json_dict(payload["args"])
    if type(state := payload.get("state")) is int or isinstance(state, str):
        chosen["state"] = state
    if isinstance(fields := payload.get("fields"), Mapping):
        chosen["fields"] = _json_dict(fields)
    if (
        isinstance(move := payload.get("move"), Mapping)
        and isinstance(move_to := move.get("to"), (list, tuple))
        and all(isinstance(step, str) for step in move_to)
        and type(move_show := move.get("show")) is bool
    ):
        chosen["move"] = intent.Move(to=list(move_to), show=move_show)
    if isinstance(say := payload.get("say"), str):
        chosen["say"] = say
    if isinstance(judge := payload.get("judge"), str):
        chosen["judge"] = judge
    if type(deferred := payload.get("deferred")) is bool:
        chosen["deferred"] = deferred
    if isinstance(premises := payload.get("premises"), (list, tuple)) and all(
        isinstance(item, str) for item in premises
    ):
        chosen["premises"] = list(premises)
    if isinstance(
        interrupts := payload.get("interrupts"), (list, tuple)
    ) and all(isinstance(item, str) for item in interrupts):
        chosen["interrupts"] = list(interrupts)
    if isinstance(effects := payload.get("effects"), (list, tuple)):
        chosen["effects"] = [_as_json(item) for item in effects]
    return chosen


class _LegacyStartPartAdapter:
    """包装旧版行动开始阶段钩子以便统一登记至 plugins.instruct_registry 并保留原始函数"""

    __slots__ = ("name", "func")

    def __init__(self, name: str, func: StartPart) -> None:
        self.name = name
        self.func = func

    def __call__(
        self,
        _handle: contract.WriteHandle,
        ctx: _instruct_registry.InstructStartContext,
    ) -> None:
        self.func(int(ctx.who), _context_to_intent(ctx))


def _current_target(who: int) -> str | None:
    world = core.world()
    if str(who) not in world.character_keys():
        return None
    from Script.Modules.domains import activity

    return str(activity.target(who))


def _dispatch_plugin_instruct(instruct_id: str) -> int | None:
    ctx = _instruct_registry.InstructContext(
        who="0",
        target=_current_target(0),
    )
    result = _instruct_registry.run_instruct(
        instruct_id, contract.WriteHandle(core.world()), ctx
    )
    if isinstance(result, _instruct_registry.InstructPlan):
        from Script.Modules.gameplay_resolution import instruct_plan_service
        from Script.System.Instruct_System import handle_instruct

        handle_instruct.choose_instruct(
            result.behavior_id,
            instruct_plan_service.instruct_duration(
                result.behavior_id, result.minutes
            ),
            target=None if result.target is None else int(result.target),
            state=result.state,
            judge=result.judge,
            target_wait=result.target_wait,
            start=result.start,
            args=result.args,
            fields=result.fields,
        )
    return result if type(result) is int else None


def _dispatch_plugin_start_part(
    name: str, who: int, chosen: intent.Intent
) -> None:
    raw_target = chosen.get("target")
    if type(raw_target) is int:
        target: str | None = str(raw_target)
    elif isinstance(raw_target, str) and raw_target:
        target = raw_target
    else:
        target = None
    raw_args = chosen.get("args")
    args = raw_args if isinstance(raw_args, Mapping) else {}
    ctx = _instruct_registry.InstructStartContext(
        who=str(who),
        behavior_id=str(chosen["behavior_id"]),
        minutes=int(chosen.get("minutes", 0)),
        target=target,
        args=args,
        payload=chosen,
    )
    _instruct_registry.run_start_part(
        name, contract.WriteHandle(core.world()), ctx
    )


def _resolve_metadata(
    entry: _instruct_registry.InstructEntry,
) -> _ResolvedMeta:
    instruct_id = entry.instruct_id
    csv_config_cid = game_config.config_instruct_by_id.get(instruct_id)
    csv_config = (
        game_config.config_instruct.get(csv_config_cid)
        if csv_config_cid is not None
        else None
    )

    actual_instruct_type = entry.instruct_type
    if actual_instruct_type is None and csv_config:
        type_str = getattr(csv_config, "instruct_type", None)
        if type_str:
            actual_instruct_type = INSTRUCT_TYPE_MAP.get(
                type_str, constant.InstructType.DAILY
            )
    if actual_instruct_type is None:
        actual_instruct_type = constant.InstructType.DAILY

    actual_name = entry.name
    if actual_name is None and csv_config:
        actual_name = getattr(csv_config, "name", None) or instruct_id
    if actual_name is None:
        actual_name = instruct_id

    actual_premise_set: set[str] | None = (
        set(entry.premises) if entry.premises is not None else None
    )
    if actual_premise_set is None and csv_config:
        actual_premise_set = set()
        premise_str = getattr(csv_config, "premise_set", None)
        if premise_str:
            for raw_premise_name in premise_str.split("|"):
                premise_name = raw_premise_name.strip()
                if premise_name and hasattr(
                    constant_promise.Premise, premise_name
                ):
                    actual_premise_set.add(
                        getattr(constant_promise.Premise, premise_name)
                    )
        h_mode_show_type = getattr(csv_config, "h_mode_show_type", None)
        if h_mode_show_type == 1:
            actual_premise_set.add(constant_promise.Premise.NOT_H)
            actual_premise_set.add(
                constant_promise.Premise.NOT_SHOW_NON_H_IN_HIDDEN_SEX
            )
        elif h_mode_show_type == 2:
            actual_premise_set.add(constant_promise.Premise.TARGET_IS_H)
        tired_type = getattr(csv_config, "tired_type", None)
        if tired_type == 1:
            actual_premise_set.add(constant_promise.Premise.TIRED_LE_84)
            actual_premise_set.add(constant_promise.Premise.HP_G_1)
            actual_premise_set.add(constant_promise.Premise.DRUNK_LEVEL_NOT_3)
        elif tired_type == 2:
            actual_premise_set.add(constant_promise.Premise.TIRED_LE_74)
            actual_premise_set.add(constant_promise.Premise.HP_G_1)
            actual_premise_set.add(constant_promise.Premise.DRUNK_LEVEL_NOT_3)
    if actual_premise_set is None:
        actual_premise_set = set()

    actual_behavior_id = entry.behavior_id
    if actual_behavior_id is None and csv_config:
        behavior_str = getattr(csv_config, "behavior_id", None)
        if behavior_str and hasattr(constant.Behavior, behavior_str):
            actual_behavior_id = getattr(constant.Behavior, behavior_str)
        elif behavior_str:
            actual_behavior_id = behavior_str
    if actual_behavior_id is None:
        actual_behavior_id = "share_blankly"

    actual_sub_type = entry.sub_type
    if actual_sub_type is None and csv_config:
        sub_type_val = getattr(csv_config, "instruct_sub_type", None)
        sub_type_str = str(sub_type_val) if sub_type_val is not None else "0"
        actual_sub_type = SUB_TYPE_MAP.get(sub_type_str, 0)
    if actual_sub_type is None:
        actual_sub_type = 0

    actual_cid = entry.cid
    if actual_cid is None and csv_config:
        raw_cid = getattr(csv_config, "cid", None)
        if type(raw_cid) is int:
            actual_cid = raw_cid

    return _ResolvedMeta(
        instruct_type=actual_instruct_type,
        name=actual_name,
        premises=actual_premise_set,
        behavior_id=actual_behavior_id,
        sub_type=actual_sub_type,
        cid=actual_cid,
    )


def _apply_one_instruct(entry: _instruct_registry.InstructEntry) -> None:
    meta = _resolve_metadata(entry)
    iid = entry.instruct_id
    if isinstance(entry.handler, _LegacyInstructAdapter):
        constant.handle_instruct_data[iid] = entry.handler.func
    else:
        constant.handle_instruct_data[iid] = partial(
            _dispatch_plugin_instruct, iid
        )
    constant.instruct_premise_data[iid] = meta.premises
    constant.instruct_type_data.setdefault(meta.instruct_type, set()).add(iid)
    constant.behavior_id_to_instruct_id[meta.behavior_id] = iid
    constant.instruct_sub_type_data[iid] = meta.sub_type
    constant.handle_instruct_name_data[iid] = meta.name
    if meta.cid is not None:
        constant.instruct_id_to_cid[iid] = meta.cid
        constant.cid_to_instruct_id[meta.cid] = iid
    _managed_instructs[iid] = meta


def _sync_instructs() -> None:
    for iid, meta in tuple(_managed_instructs.items()):
        constant.handle_instruct_data.pop(iid, None)
        constant.instruct_premise_data.pop(iid, None)
        constant.instruct_sub_type_data.pop(iid, None)
        constant.handle_instruct_name_data.pop(iid, None)
        bucket = constant.instruct_type_data.get(meta.instruct_type)
        if bucket is not None:
            bucket.discard(iid)
            if not bucket:
                constant.instruct_type_data.pop(meta.instruct_type, None)
        if constant.behavior_id_to_instruct_id.get(meta.behavior_id) == iid:
            constant.behavior_id_to_instruct_id.pop(meta.behavior_id, None)
        if meta.cid is not None:
            if constant.instruct_id_to_cid.get(iid) == meta.cid:
                constant.instruct_id_to_cid.pop(iid, None)
            if constant.cid_to_instruct_id.get(meta.cid) == iid:
                constant.cid_to_instruct_id.pop(meta.cid, None)
    _managed_instructs.clear()
    for entry in _instruct_registry.active_instructs():
        _apply_one_instruct(entry)


def _sync_one_instruct(entry: _instruct_registry.InstructEntry) -> None:
    if entry.instruct_id in _managed_instructs:
        _sync_instructs()
    else:
        _apply_one_instruct(entry)


def _entry_to_legacy_start(
    entry: _instruct_registry.StartPartEntry,
) -> StartPart:
    if isinstance(entry.handler, _LegacyStartPartAdapter):
        return entry.handler.func
    return partial(_dispatch_plugin_start_part, entry.name)


def _sync_one_start_part(entry: _instruct_registry.StartPartEntry) -> None:
    start_parts[entry.name] = _entry_to_legacy_start(entry)
    _managed_starts.add(entry.name)


def _sync_start_parts() -> None:
    desired = {
        entry.name: _entry_to_legacy_start(entry)
        for entry in _instruct_registry.active_start_parts()
    }
    for key in _managed_starts - desired.keys():
        start_parts.pop(key, None)
    for key, fn in desired.items():
        start_parts[key] = fn
    _managed_starts.clear()
    _managed_starts.update(desired)


_instruct_registry.on_change(_sync_instructs, on_put=_sync_one_instruct)
_instruct_registry.on_start_change(
    _sync_start_parts, on_put=_sync_one_start_part
)


def add_instruct(
    instruct_id: str,
    instruct_type: int | None = None,
    name: str | None = None,
    premise_set: Collection[str] | None = None,
    behavior_id: str | None = None,
    sub_type: int | None = None,
    *,
    owner: str | None = None,
    cid: int | None = None,
) -> Callable[
    [Callable[InstructParams, InstructReturn]],
    Callable[InstructParams, InstructReturn],
]:
    """添加指令处理并登记至 plugins.instruct_registry，参数优先级高于 CSV 配置"""

    def decorator(
        func: Callable[InstructParams, InstructReturn],
    ) -> Callable[InstructParams, InstructReturn]:
        @wraps(func)
        def return_wrapper(
            *args: InstructParams.args, **kwargs: InstructParams.kwargs
        ) -> InstructReturn:
            return func(*args, **kwargs)

        adapter = _LegacyInstructAdapter(
            instruct_id, cast(Callable[..., object], return_wrapper)
        )
        _instruct_registry.register_instruct(
            instruct_id,
            adapter,
            owner=func.__module__ if owner is None else owner,
            instruct_type=instruct_type,
            name=name,
            premises=premise_set,
            behavior_id=behavior_id,
            sub_type=sub_type,
            cid=cid,
        )
        return return_wrapper

    return decorator


def unregister_instruct(instruct_id: str, *, owner: str | None = None) -> None:
    """移除已登记的指令并同步更新 constant 指令查表"""
    _instruct_registry.unregister_instruct(instruct_id, owner=owner)


def start_part(
    name: str, *, owner: str | None = None
) -> Callable[[StartPart], StartPart]:
    """登记指令行动开始阶段钩子并同步至 start_parts；重复注册抛 RuntimeError"""

    def register(fn: StartPart) -> StartPart:
        if name in start_parts:
            raise RuntimeError(f"start part {name} is registered twice")
        adapter = _LegacyStartPartAdapter(name, fn)
        _instruct_registry.register_start_part(
            name,
            adapter,
            owner=fn.__module__ if owner is None else owner,
        )
        return fn

    return register


def unregister_start_part(name: str, *, owner: str | None = None) -> None:
    """移除已登记的指令行动开始阶段钩子并同步更新 start_parts"""
    _instruct_registry.unregister_start_part(name, owner=owner)
