"""
npc_action_choice 的私有干员目标存储（Character.data["npc_ai.goal"]）
===================================================================
仅由 NPC 决策插件内部读写，玩家 0 不可使用，内核与 gameplay_resolution 不得导入本模块。
每个干员至多持有一个待开始的私有目标，行动开始时由 npc_hook.consume_goal 消费清空。
"""

from collections.abc import Iterator, Mapping, Sequence
from typing import cast

from Script.Core import constant
from Script.Kernel import core, schema
from Script.Modules.domains import _store as domain_store
from Script.Modules.gameplay_resolution import intent
from Script.Modules.npc_action_choice import choice
from Script.Modules.plugins.catalog import ManifestCatalog
from Script.Modules.save_load import plugin_saves

KEY = "npc_ai.goal"
""" 干员私有目标在角色数据里的键名 """

schema.declare_bag(KEY, "character", default=None)


def _require_npc(who: int) -> int:
    """
    校验角色编号为干员（非玩家 0）并返回整型编号
    Keyword arguments:
    who -- 角色id
    Return arguments:
    int -- 干员角色id
    """
    cid = int(who)
    if cid == 0:
        raise ValueError("npc_ai.goal 仅限干员使用")
    return cid


def _json(value: object) -> core.JSON:
    """
    校验并转换为可冻结的 JSON 值
    Keyword arguments:
    value -- 任意待写入值
    Return arguments:
    core.JSON -- 转换后的 JSON 值
    """
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return tuple(_json(item) for item in value)
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError(f"{value!r} 含非字符串键")
        return {key: _json(item) for key, item in value.items()}
    raise TypeError(f"{value!r} 不是 JSON 值")


def _thaw(value: object) -> object:
    """
    把冻结的只读映射与元组还原为可变 dict 与 list
    Keyword arguments:
    value -- 存下的只读值
    Return arguments:
    object -- 可变 Python 值
    """
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_thaw(item) for item in value]
    return value


def _store(
    who: int,
    kind: str,
    goal_intent: Mapping[str, object],
    interrupt: bool,
) -> None:
    """
    把单个私有目标写入干员数据，需要时打断当前行动
    Keyword arguments:
    who -- 干员角色id
    kind -- 行动种类名
    goal_intent -- 行动意图映射
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    domain_store.put(
        str(cid),
        KEY,
        {"kind": str(kind), "intent": _json(goal_intent)},
    )
    if interrupt:
        core.interrupt(str(cid))


def get(
    who: int, game: domain_store.StateView | None = None
) -> tuple[str, intent.Intent] | None:
    """
    只读查询干员当前的私有目标
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前实时 World
    Return arguments:
    tuple[str, intent.Intent] | None -- (行动种类, 意图副本)，无目标时为 None
    """
    raw = domain_store.get(str(_require_npc(who)), KEY, game)
    if raw is None:
        return None
    record = cast(Mapping[str, core.JSON], raw)
    return (
        str(record["kind"]),
        cast(intent.Intent, _thaw(record["intent"])),
    )


def drop(who: int) -> None:
    """
    清空干员当前的私有目标，本就为空时不写入
    Keyword arguments:
    who -- 干员角色id
    """
    cid = _require_npc(who)
    if domain_store.get(str(cid), KEY) is not None:
        domain_store.put(str(cid), KEY, None)


def set_plan(plan: choice.Plan, *, interrupt: bool = True) -> None:
    """
    把状态机产出的计划记为干员的私有目标，默认打断其当前行动
    Keyword arguments:
    plan -- 状态机产出的计划
    interrupt -- 是否打断该干员当前行动
    """
    _store(plan.character_id, plan.action_kind, plan.intent, interrupt)


def set_move(
    who: int,
    minutes: int,
    move_target: Sequence[str],
    move_final_target: Sequence[str],
    *,
    interrupt: bool = True,
) -> None:
    """
    为干员记下移动目标（状态机移动或智能跟随移动），默认打断当前行动
    Keyword arguments:
    who -- 干员角色id
    minutes -- 移动分钟数
    move_target -- 本段移动目标场景路径
    move_final_target -- 最终目标场景路径
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    goal_intent: intent.Intent = {
        "behavior_id": constant.Behavior.MOVE,
        "minutes": int(minutes),
        "target": cid,
        "state": constant.CharacterStatus.STATUS_MOVE,
        "fields": {
            "behavior.move_target": tuple(str(part) for part in move_target),
            "behavior.move_final_target": tuple(
                str(part) for part in move_final_target
            ),
        },
    }
    _store(
        cid,
        intent.default_kind(constant.Behavior.MOVE),
        goal_intent,
        interrupt,
    )


def set_wait(
    who: int,
    minutes: int,
    *,
    target: int | None = None,
    interrupt: bool = True,
) -> None:
    """
    为干员记下原地等待目标（寻路失败回退、门外等待或新角色入场等待）
    Keyword arguments:
    who -- 干员角色id
    minutes -- 等待分钟数
    target -- 可选交互对象角色id
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    goal_intent: intent.Intent = {
        "behavior_id": constant.Behavior.WAIT,
        "minutes": int(minutes),
        "state": constant.CharacterStatus.STATUS_WAIT,
    }
    if target is not None:
        goal_intent["target"] = int(target)
    _store(
        cid,
        intent.default_kind(constant.Behavior.WAIT),
        goal_intent,
        interrupt,
    )


def action_for(
    who: int, game: domain_store.StateView | None = None
) -> core.Action | None:
    """
    把干员当前的私有目标转为内核行动，无目标时返回 None
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    core.Action | None -- 对应内核行动或 None
    """
    found = get(who, game)
    if found is None:
        return None
    kind, goal_intent = found
    return intent.behavior_action(int(who), goal_intent, kind)


def _goal_action_id(raw_kind: str, raw_intent: object) -> str:
    behavior_id = (
        raw_intent.get("behavior_id")
        if isinstance(raw_intent, Mapping)
        else None
    )
    if isinstance(behavior_id, str) and behavior_id:
        return intent.action_id_for(behavior_id, raw_kind)
    return intent.KIND_PREFIX + raw_kind


def _iter_goal_entries(world: core.World) -> Iterator[tuple[str, object]]:
    for who in world.character_keys():
        if world.has_table(who, KEY):
            yield who, world.get_table(who, KEY)
    if world.has_table(None, domain_store.OFFSTAGE):
        offstage = world.get_table(None, domain_store.OFFSTAGE)
        if isinstance(offstage, Mapping):
            for raw_who, entry in sorted(
                offstage.items(), key=lambda item: str(item[0])
            ):
                if isinstance(entry, Mapping) and KEY in entry:
                    yield str(raw_who), entry[KEY]


@plugin_saves.register_load_validator
def validate_goals_for_load(
    world: core.World, catalog: ManifestCatalog
) -> None:
    """读档前校验在编与离场干员私有目标（npc_ai.goal）：目标行动所属插件被禁用时抛 PluginSaveRefused。"""
    active = core.active_actions()
    backend_loaded = (intent.KIND_PREFIX + intent.GENERIC_KIND) in active
    for who, raw in _iter_goal_entries(world):
        if not isinstance(raw, Mapping):
            continue
        raw_kind = raw.get("kind")
        if not isinstance(raw_kind, str) or not raw_kind:
            continue
        action_id = _goal_action_id(raw_kind, raw.get("intent"))
        if action_id in active:
            continue
        manifest = catalog.owner_for_action(action_id)
        if manifest is not None:
            label = f"{manifest.display_name} ({manifest.id})"
            raise plugin_saves.PluginSaveRefused(
                f"存档包含待执行干员目标 {action_id}（角色 {who}），需要启用插件：{label}"
            )
        if backend_loaded:
            raise plugin_saves.PluginSaveRefused(
                f"存档包含未注册干员目标 {action_id}（角色 {who}），可能缺少所需插件：{raw_kind}"
            )
