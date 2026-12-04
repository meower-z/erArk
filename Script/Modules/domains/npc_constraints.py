"""
干员强制玩法约束领域状态（角色键 npc.constraint）
===============================================
记录外部玩法规则施加在干员上的单条强约束事实（等待保持、离场结束H、群交力竭退出、
被吵醒、目击H发现检查与反应、课堂拉听课、加入群交、监狱长性爱助手镜像）。
玩家 0 不可写入或读取本键；每条约束均为封闭变体并按优先级决定能否覆写，不提供任意行动队列。
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import cast

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.gameplay_resolution import working

KEY = "npc.constraint"
""" 干员强制玩法约束在角色数据里的键名 """

WAIT_HOLD = "wait_hold"
""" 定时交互等待保持 """
H_EXIT = "h_exit"
""" 玩家离开后留下的干员强制结束H """
GROUP_SEX_TIRED_EXIT = "group_sex_tired_exit"
""" 群交中力竭干员退出群交 """
WAKE_BY_NOISE = "wake_by_noise"
""" 睡眠中的干员被动静吵醒 """
DISCOVERY_CHECK = "discovery_check"
""" 目击H后的发现检查 """
DISCOVERY_REACTION = "discovery_reaction"
""" 目击H选择后的发现者反应 """
CLASS_PULL = "class_pull"
""" 授课拉学生进入听课 """
GROUP_SEX_JOIN = "group_sex_join"
""" 邀请群交后场景成员加入群交 """
WARDEN_ASSIST = "warden_assist"
""" 监狱长性爱助手同步行为 """

PRECEDENCE: Mapping[str, int] = MappingProxyType(
    {
        WAIT_HOLD: 10,
        CLASS_PULL: 20,
        GROUP_SEX_JOIN: 20,
        WARDEN_ASSIST: 20,
        DISCOVERY_CHECK: 30,
        DISCOVERY_REACTION: 40,
        WAKE_BY_NOISE: 40,
        H_EXIT: 50,
        GROUP_SEX_TIRED_EXIT: 60,
    }
)
""" 强制约束按优先级从低到高的覆写权重（低优先级不得覆写高优先级） """

DISCOVERY_REACTIONS = frozenset(
    {
        constant.Behavior.SEE_H_BUT_DECEIVED,
        constant.Behavior.SEE_H_BUT_IGNORE,
        constant.Behavior.SEE_H_AND_LEAVE,
        constant.Behavior.SEE_H_AND_INTERRUPT,
        constant.Behavior.JOIN_GROUP_SEX,
        constant.Behavior.DISCOVER_OTHER_SEX_AND_JOIN,
        constant.Behavior.REFUSE_JOIN_GROUP_SEX,
    }
)
""" 目击H反应约束允许的行为id封闭集合 """

working.register(KEY, None)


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
        raise ValueError("npc.constraint 仅限干员使用")
    return cid


def _write(who: int, record: Mapping[str, core.JSON], interrupt: bool) -> None:
    """
    按约束优先级将封闭约束记录写入干员数据，仅当新约束优先级不低于现有约束时覆写并按需暂存打断
    Keyword arguments:
    who -- 干员角色id
    record -- 约束记录映射
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    incoming = str(record["kind"])
    existing = kind_of(cid)
    if existing is not None and PRECEDENCE[incoming] < PRECEDENCE.get(
        existing, 0
    ):
        return
    working.put(str(cid), KEY, record)
    if interrupt:
        working.interrupt(cid)


def get(
    who: int, game: core.GameState | None = None
) -> Mapping[str, core.JSON] | None:
    """
    只读查询干员当前的强制玩法约束记录
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    Mapping[str, core.JSON] | None -- 只读约束映射，无约束时为 None
    """
    raw = working.get(str(_require_npc(who)), KEY, game)
    if raw is None:
        return None
    return cast(Mapping[str, core.JSON], raw)


def kind_of(who: int, game: core.GameState | None = None) -> str | None:
    """
    只读返回干员当前约束的类型标签，无约束时返回 None
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    str | None -- 约束类型标签或 None
    """
    record = get(who, game)
    return None if record is None else str(record["kind"])


def clear(who: int) -> None:
    """
    清空干员当前的强制玩法约束，本就为空时不写入
    Keyword arguments:
    who -- 干员角色id
    """
    cid = _require_npc(who)
    if working.get(str(cid), KEY) is not None:
        working.put(str(cid), KEY, None)


def is_exiting_group_sex(who: int, game: core.GameState | None = None) -> bool:
    """
    干员是否已挂起群交力竭退出约束
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    bool -- 已挂起群交力竭退出时为 True
    """
    return kind_of(who, game) == GROUP_SEX_TIRED_EXIT


def is_h_exit_pending(who: int, game: core.GameState | None = None) -> bool:
    """
    干员是否已挂起离场强制结束H约束
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    bool -- 已挂起强制结束H时为 True
    """
    return kind_of(who, game) == H_EXIT


def is_class_pull_pending(who: int, game: core.GameState | None = None) -> bool:
    """
    干员是否已挂起课堂拉入听课约束
    Keyword arguments:
    who -- 干员角色id
    game -- 指定状态时从该状态读取，缺省读当前缓冲区
    Return arguments:
    bool -- 已挂起课堂拉听课时为 True
    """
    return kind_of(who, game) == CLASS_PULL


def hold_wait(
    who: int,
    minutes: int,
    *,
    target: int | None = None,
    interrupt: bool = True,
) -> None:
    """
    施加定时等待保持约束（指令对象等待、调香、调教准备、结束H/群交/无意识H等待）
    Keyword arguments:
    who -- 干员角色id
    minutes -- 等待分钟数
    target -- 可选交互对象角色id
    interrupt -- 是否打断该干员当前行动
    """
    record: dict[str, core.JSON] = {
        "kind": WAIT_HOLD,
        "minutes": int(minutes),
    }
    if target is not None:
        record["target"] = int(target)
    _write(who, record, interrupt)


def request_h_exit(who: int, *, interrupt: bool = True) -> None:
    """
    施加离场强制结束H约束（1 分钟 END_H）
    Keyword arguments:
    who -- 干员角色id
    interrupt -- 是否打断该干员当前行动
    """
    _write(who, {"kind": H_EXIT}, interrupt)


def request_group_sex_tired_exit(
    who: int,
    minutes: int,
    *,
    target: int | None = None,
    interrupt: bool = True,
) -> None:
    """
    施加群交力竭退出约束（GROUP_SEX_NPC_HP_0_END）
    Keyword arguments:
    who -- 干员角色id
    minutes -- 持续分钟数
    target -- 交互对象角色id，缺省为干员自己
    interrupt -- 是否打断该干员当前行动
    """
    cid = _require_npc(who)
    _write(
        cid,
        {
            "kind": GROUP_SEX_TIRED_EXIT,
            "minutes": int(minutes),
            "target": cid if target is None else int(target),
        },
        interrupt,
    )


def request_wake_by_noise(
    who: int, source: int, *, interrupt: bool = True
) -> None:
    """
    施加被吵醒约束（1 分钟 WAKE_UP_BY_NOISE，交互对象为发出动静的角色）
    Keyword arguments:
    who -- 被吵醒的干员角色id
    source -- 产生动静的角色id
    interrupt -- 是否打断该干员当前行动
    """
    _write(
        who,
        {"kind": WAKE_BY_NOISE, "source": int(source)},
        interrupt,
    )


def request_discovery_check(who: int, *, interrupt: bool = True) -> None:
    """
    施加目击H发现检查约束（1 分钟 Discovery 种类行动）
    Keyword arguments:
    who -- 发现者干员角色id
    interrupt -- 是否打断该干员当前行动
    """
    _write(who, {"kind": DISCOVERY_CHECK}, interrupt)


def request_discovery_reaction(
    who: int, behavior_id: str, minutes: int, *, interrupt: bool = True
) -> None:
    """
    施加目击H选择后的发现者反应约束，仅接受 DISCOVERY_REACTIONS 中的行为id
    Keyword arguments:
    who -- 发现者干员角色id
    behavior_id -- 发现者反应行为id
    minutes -- 持续分钟数
    interrupt -- 是否打断该干员当前行动
    """
    if behavior_id not in DISCOVERY_REACTIONS:
        raise ValueError(f"非法目击H反应行为: {behavior_id!r}")
    _write(
        who,
        {
            "kind": DISCOVERY_REACTION,
            "behavior_id": behavior_id,
            "minutes": int(minutes),
        },
        interrupt,
    )


def request_class_pull(
    who: int,
    minutes: int,
    *,
    with_status: bool = True,
    interrupt: bool = True,
) -> None:
    """
    施加课堂拉入听课约束（ATTENT_CLASS，与授课时长对齐）
    Keyword arguments:
    who -- 学生干员角色id
    minutes -- 听课分钟数
    with_status -- 是否附带 STATUS_ATTENT_CLASS 状态码
    interrupt -- 是否打断该干员当前行动
    """
    _write(
        who,
        {
            "kind": CLASS_PULL,
            "minutes": int(minutes),
            "with_status": bool(with_status),
        },
        interrupt,
    )


def request_group_sex_join(
    who: int, minutes: int, *, interrupt: bool = True
) -> None:
    """
    施加群交成员加入约束（JOIN_GROUP_SEX）
    Keyword arguments:
    who -- 干员角色id
    minutes -- 持续分钟数
    interrupt -- 是否打断该干员当前行动
    """
    _write(
        who,
        {"kind": GROUP_SEX_JOIN, "minutes": int(minutes)},
        interrupt,
    )


def request_warden_assist(
    who: int,
    behavior_id: str,
    minutes: int,
    target: int,
    *,
    interrupt: bool = True,
) -> None:
    """
    施加监狱长性爱助手镜像行为约束
    Keyword arguments:
    who -- 监狱长角色id
    behavior_id -- 助手同步执行的行为id
    minutes -- 持续分钟数
    target -- 交互对象角色id
    interrupt -- 是否打断监狱长当前行动
    """
    _write(
        who,
        {
            "kind": WARDEN_ASSIST,
            "behavior_id": str(behavior_id),
            "minutes": int(minutes),
            "target": int(target),
        },
        interrupt,
    )
