"""
gameplay_resolution 的行动意图（Intent）
========================================
一个角色选出的行动在内核里是 core.Action：action_id 是行动的种类 gameplay_resolution.<kind>，
duration 是流逝的分钟数，action_data 是这里的 Intent，只含 JSON 值。
选行动只读不写；Intent 记下开始时要做的事，行动开始时（starts.behave）照着写进游戏状态。
behavior_action 是造这种 Action 的唯一入口。
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import NotRequired, TypedDict, cast

from plugins import action_effect_registry
from Script.Core import constant
from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store

KIND_PREFIX = "gameplay_resolution."
""" 行动种类的 action_id 前缀 """
GENERIC_KIND = "Behavior"
""" 未拆分到专用行动种类的通用行为种类名 """
ROUTINE_BEHAVIOR_KINDS: Mapping[str, str] = MappingProxyType(
    {
        constant.Behavior.MOVE: "move",
        constant.Behavior.SHARE_BLANKLY: "share_blankly",
        constant.Behavior.REST: "rest",
        constant.Behavior.WAIT: "wait",
        constant.Behavior.FOLLOW: "follow",
        constant.Behavior.SLEEP: "npc_sleep",
        constant.Behavior.GET_UP: "get_up",
        constant.Behavior.PEE: "pee",
        constant.Behavior.TAKE_SHOWER: "take_shower",
        constant.Behavior.SIMPLE_SHOWER: "simple_shower",
        constant.Behavior.CHAT: "chat",
        constant.Behavior.STROKE: "stroke",
        constant.Behavior.OFFICIAL_WORK: "official_work",
        constant.Behavior.TRAINING: "training",
        constant.Behavior.EXERCISE: "exercise",
        constant.Behavior.SELF_STUDY: "self_study",
        constant.Behavior.CURE_PATIENT: "cure_patient",
        constant.Behavior.WARD_ROUND: "ward_round",
    }
)
""" 常规日常行为 id 到专用行动种类名的映射；未显式覆盖非通用种类时按此表分派 """


class Move(TypedDict):
    """开始时的移动"""

    to: list[str]
    """ 目的地的场景路径 """
    show: bool
    """ 是否绘制移动的文本 """


class Intent(TypedDict):
    """一个行动的意图：选行动时定下，行动开始时照着做"""

    behavior_id: str
    """ constant.Behavior 里的行为id；开始门与结算按它分派 """
    minutes: int
    """ 名义分钟数；时停中玩家的 duration 是 0，这里仍是名义值 """
    target: NotRequired[int]
    """ 交互对象的角色id，默认自己 """
    state: NotRequired[int | str]
    """ 开始时的角色状态（activity.state：CharacterStatus id，或行为id） """
    fields: NotRequired[dict[str, core.JSON]]
    """ 开始时写在行动者自己身上的值：路径到 JSON 值，路径的根是 behavior、sp_flag、action_info
    或 life（chara_life 的角色键），例如 "behavior.move_target" """
    move: NotRequired[Move]
    """ 开始时的移动 """
    say: NotRequired[str]
    """ 开始时绘制的文本 """
    args: NotRequired[dict[str, core.JSON]]
    """ 本种类自己的参数：选行动时定下的id与随机值 """
    premises: NotRequired[list[str]]
    """ 选中的前提id，开始时由开始门再查一次 """
    deferred: NotRequired[bool]
    """ 由强制待续或约束延后排下的行动：开始时交互对象已离线则回退发呆 """
    judge: NotRequired[str]
    """ 玩家指令的判定名（instuct_judege.calculation_instuct_judege 的 instruct_name），开始门检查 """
    interrupts: NotRequired[list[str]]
    """ 选择时排下打断的角色键，开始时在 begin 之前重新排上；判定没过时不排 """
    effects: NotRequired[list[core.JSON]]
    """ 选择时对 GameState 的写入（core.end_pick_draft 交回），开始时在 begin 前重放进本步；判定未过时不放 """


def plugin_character_spec(path: str) -> tuple[str, schema.TableSpec] | None:
    """按完整路径查找当前活跃契约插件声明的角色标量表规格"""
    if "." not in path:
        return None
    for plugin in contract.active_plugins():
        for spec in plugin.table_specs():
            if (
                spec.key == path
                and spec.scope == "character"
                and spec.shape == "scalar"
            ):
                return plugin.id, spec
    return None


def can_write_plugin_character_field(path: str) -> bool:
    """判断路径是否为当前活跃插件声明并已通过 action_effect_registry 开放写入的角色标量字段"""
    found = plugin_character_spec(path)
    if found is None:
        return False
    entry = action_effect_registry.get_effect(path)
    return entry is not None and entry.owner == found[0]


def read_plugin_character_field(who: int, spec: schema.TableSpec) -> core.JSON:
    """按表规格语义读取角色标量值，保留显式写入的 None"""
    who_key = str(who)
    if _store.has_table(who_key, spec.key):
        return _store.stored_value(who_key, spec.key)
    return spec.default


def write_plugin_character_field(who: int, path: str, value: core.JSON) -> bool:
    """经所属插件在 action_effect_registry 登记的处理器写入角色标量字段，未开放时返回 False"""
    if not can_write_plugin_character_field(path):
        return False
    action_effect_registry.run_effect(
        path,
        contract.WriteHandle(_store.writable_world()),
        action_effect_registry.ActionEffectContext(
            who=str(who),
            payload=value,
        ),
    )
    return True


def default_kind(behavior_id: str) -> str:
    """
    返回行为 id 默认对应的行动种类名：常规日常行为映射到专用种类，其余回落通用种类 Behavior
    Keyword arguments:
    behavior_id -- 行为 id
    Return arguments:
    str -- 行动种类名
    """
    return ROUTINE_BEHAVIOR_KINDS.get(behavior_id, GENERIC_KIND)


def action_id_for(behavior_id: str, kind: str | None = None) -> str:
    """
    返回行为与可选种类对应的完整内核 action_id；未显式覆盖非通用种类时自动映射常规日常行为
    Keyword arguments:
    behavior_id -- 行为 id
    kind -- 显式行动种类；None 或 "Behavior" 时按 ROUTINE_BEHAVIOR_KINDS 解析
    Return arguments:
    str -- 完整内核 action_id（gameplay_resolution.<kind>）
    """
    resolved = (
        default_kind(behavior_id)
        if kind is None or kind == GENERIC_KIND
        else kind
    )
    return KIND_PREFIX + resolved


def behavior_action(
    who: int, intent: Intent, kind: str | None = None
) -> core.Action:
    """
    造一个从此刻开始的行动
    Keyword arguments:
    who -- 角色id
    intent -- 行动的意图
    kind -- 行动的种类，action_id 为 gameplay_resolution.<kind>；省略或为 "Behavior" 时常规日常行为自动映射到专用种类
    Return arguments:
    Action -- 时长为 intent 的分钟数；干员至少 1 分钟
    """
    minutes = intent["minutes"]
    if who != 0:
        minutes = max(1, minutes)
    # TypedDict 的值在 mypy 里是 object；Intent 的每个键都是 JSON 值，内核开始行动时还会冻结并检查一遍
    data = cast(core.JSON, dict(intent))
    return core.Action(
        str(who),
        action_id_for(intent["behavior_id"], kind),
        data,
        core.world().clock,
        minutes,
    )
