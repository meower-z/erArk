"""
基地的岗位名册与监狱长：全局键 base.warden
==========================================
岗位名册不存进全局键，每次读取时按在编干员（roster.active_sorted）与各自岗位
（chara_life.work_type）实时算出，跳过 0 号玩家，岗位id与角色id均按升序排列。
全局键 base.warden 存监狱长的角色id，0 表示空缺，写入时整值替换，新值与旧值相同时不写。
在岗人数由派生名册算出，不存。
lead_state 按身份、岗位、在编状态与可返舰离舰标记将主负责人判为 ON_DUTY、AWAY 或 GONE。
effective_lead 将 GONE 折算为 0。
repair_legacy_diplomats 挂在读档修复步骤上，修正旧存档中缺失驻外标记的外交官。
"""

import enum
from collections.abc import Mapping
from typing import cast

from Script.Kernel import core, schema
from Script.Modules.domains import chara_life, diplomacy, flags, identity
from Script.Modules.domains import location
from Script.Modules.domains import roster as crew
from plugins import working_buffer as working
from Script.Modules.save_load import reset

WARDEN = "base.warden"
""" 监狱长在全局数据里的键 """
HR_WORK = 71
""" 招聘专员的岗位id """
DIPLOMAT_WORK = 131
""" 外交官的岗位id """
ENVOY_WORK = 132
""" 邀请专员的岗位id """
WARDEN_WORK = 191
""" 监狱长的岗位id """

working.register(WARDEN, 0)
schema.declare_scalar(WARDEN, "global", schema.Int(0))


class LeadState(enum.Enum):
    """主负责人在指定岗位上的在岗状态枚举"""

    ON_DUTY = "on_duty"
    """ 角色存在、岗位匹配且处于在编名册中 """
    AWAY = "away"
    """ 角色存在、岗位匹配、不在在编名册但带有可返舰离舰标记 """
    GONE = "gone"
    """ 编号类型非 int、角色不存在、岗位不匹配，或不在在编名册且无可返舰离舰标记 """


def lead_state(cid: int, work_id: int) -> LeadState:
    """
    判定角色在指定岗位的主负责人状态，不写入状态。
    cid 类型非 int（含 bool 与字符串）、角色不存在或岗位非 work_id 时返回 GONE。
    在编名册内返回 ON_DUTY。
    不在编且带有 field_commission、be_bagged、escaping 之一，或 in_diplomatic_visit 非 0 且
    异于当前国时返回 AWAY。其余情况返回 GONE。
    Keyword arguments:
    cid -- 角色id
    work_id -- 岗位id
    Return arguments:
    LeadState -- 主负责人状态（ON_DUTY、AWAY 或 GONE）
    """
    if (
        type(cid) is not int
        or not identity.exists(cid)
        or chara_life.work_type(cid) != work_id
    ):
        return LeadState.GONE
    if crew.has(cid):
        return LeadState.ON_DUTY
    if (
        flags.get(cid, "field_commission")
        or flags.get(cid, "be_bagged")
        or flags.get(cid, "escaping")
        or flags.get(cid, "in_diplomatic_visit") not in (0, location.country())
    ):
        return LeadState.AWAY
    return LeadState.GONE


def rosters(game: core.GameState | None = None) -> dict[int, tuple[int, ...]]:
    """
    按在编干员与各自岗位实时算出全部有人的岗位名册，跳过 0 号玩家
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 岗位id（升序）到角色id元组（升序）的映射
    """
    table: dict[int, list[int]] = {}
    for cid in crew.active_sorted(game):
        if cid:
            table.setdefault(chara_life.work_type(cid, game), []).append(cid)
    return {work_id: tuple(table[work_id]) for work_id in sorted(table)}


def roster(work_id: int, game: core.GameState | None = None) -> tuple[int, ...]:
    """
    扫描在编干员实时算出单个岗位的名册，跳过 0 号玩家
    Keyword arguments:
    work_id -- 岗位id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    tuple -- 按角色id升序排列的角色id元组，无人时为空元组
    """
    return tuple(
        cid
        for cid in crew.active_sorted(game)
        if cid and chara_life.work_type(cid, game) == work_id
    )


def people_now(game: core.GameState | None = None) -> int:
    """
    统计在岗人数，即岗位 0（无岗位）以外各派生名册的人数之和
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 在岗人数
    """
    return sum(len(ids) for work_id, ids in rosters(game).items() if work_id)


def effective_lead(cid: int, work_id: int) -> int:
    """
    返回指定岗位上主负责人的有效角色id，lead_state 为 GONE 时折算为 0
    Keyword arguments:
    cid -- 主负责人的角色id
    work_id -- 岗位id
    Return arguments:
    int -- 有效角色id，空缺或离任时为 0，在岗与暂离保持原值
    """
    return 0 if lead_state(cid, work_id) is LeadState.GONE else cid


def warden(game: core.GameState | None = None) -> int:
    """
    监狱长
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    int -- 角色id，0 为没有
    """
    return cast(int, working.get(None, WARDEN, game))


def set_warden(cid: int) -> None:
    """
    把监狱长设为 cid，写进当前缓冲区。与现在的相同时不写
    Keyword arguments:
    cid -- 角色id，0 为没有
    """
    if warden() != cid:
        working.put(None, WARDEN, cid)


def remap(old_to_new: Mapping[int, int]) -> None:
    """
    角色换id时，将监狱长里的旧id换成新id
    Keyword arguments:
    old_to_new -- 旧id到新id的映射，表里没有的id不变
    """
    if warden():
        set_warden(old_to_new.get(warden(), warden()))


@reset.repair
def repair_legacy_diplomats() -> None:
    """
    读档修复函数：遍历除 0 号玩家外的全部角色，处理岗位为外交官（131）且驻外标记
    in_diplomatic_visit 为 0 的旧存档数据。
    角色位于外交名册的非零国家槽位时补写对应国家的驻外标记，位于 0 号国家槽位时保持不变，
    不在外交名册中时将岗位设为邀请专员（132）。无匹配角色时不写入状态
    """
    posts = diplomacy.table()
    for cid in identity.ids():
        if (
            not cid
            or chara_life.work_type(cid) != DIPLOMAT_WORK
            or flags.get(cid, "in_diplomatic_visit")
        ):
            continue
        found = (c for c, p in posts.items() if p["diplomat"] == cid)
        country = next(found, None)
        if country is None:
            chara_life.work_type.set(cid, ENVOY_WORK)
        elif country:
            flags.set(cid, in_diplomatic_visit=country)


@reset.repair
def repair_warden() -> None:
    """读档时修正指向不存在角色或非监狱长岗位的监狱长引用"""
    warden_id = warden()
    if warden_id == 0:
        return
    if (
        type(warden_id) is int
        and identity.exists(warden_id)
        and chara_life.work_type(warden_id) == WARDEN_WORK
    ):
        return
    actual = [
        cid
        for cid in identity.ids()
        if chara_life.work_type(cid) == WARDEN_WORK
    ]
    set_warden(actual[0] if len(actual) == 1 else 0)
