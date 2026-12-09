"""
玩家看见交互对象的内衣（cloth_see）
===================================
seen 判定角色穿着的胸衣（部位 6）与内裤（部位 9）能否被玩家看见。
玩家开启透视（visual 为真且拥有素质 307）或对应外层部位（外衣 5、下衣 8）未穿衣物时，该内衣可见。
_maintain_cloth_see 作为 @core.on_commit 提交期维护钩子，仅在 H 标记、交互对象、服装、透视能力、
素质表或玩家指令记录变更时触发；在非 direct 提交且玩家或交互对象处于 H 中时，
将交互对象的 seen 结果合并写入其 cloth_see。look 保留供写缓冲区内显式同步调用。
"""

from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    activity,
    flags,
    history,
    player_ability,
    wardrobe,
)
from plugins import working_buffer as working

UNDERWEAR = (6, 9)
""" 胸衣（部位 6）与内裤（部位 9）的部位编号，外层分别是外衣（5）与下衣（8） """


def _seen_for(
    cloth: wardrobe.ClothView, game: core.GameState | None = None
) -> dict[int, bool]:
    """
    按只读服装视图判定玩家此刻能否看见角色穿着的胸衣与内裤
    Keyword arguments:
    cloth -- 角色服装的只读视图
    game -- 给出时只读该 GameState，为 None 时读当前缓冲区
    Return arguments:
    dict -- 已穿着的胸衣或内裤部位编号到是否可见的映射，未穿着的部位不包含在内
    """
    wear = cloth.cloth_wear
    if not wear[6] and not wear[9]:
        return {}
    xray = bool(
        player_ability.get(0, "visual", game)
        and abilities.talent(0, game).get(307, 0)
    )
    return {
        part: xray or not wear[part - 1] for part in UNDERWEAR if wear[part]
    }


def seen(cid: int) -> dict[int, bool]:
    """
    判定玩家此刻能否看见角色穿着的胸衣与内裤
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    dict -- 已穿着的胸衣或内裤部位编号到是否可见的映射，未穿着的部位不包含在内
    """
    return _seen_for(wardrobe.of(cid))


_ORIG_SEEN = seen


def look(effects: core.Effects = ()) -> tuple[core.Effects]:
    """
    在当前写缓冲区内同步交互对象的 cloth_see。玩家或交互对象处于 H 中时，
    将交互对象的 seen 结果合并写入其 cloth_see；计算结果与当前 cloth_see 一致时跳过写入
    Keyword arguments:
    effects -- 保留兼容的效果元组，原样传回
    Return arguments:
    tuple -- 原样返回的效果元组 (effects,)
    """
    cid = activity.target(0)
    if flags.get(0, "is_h") or flags.get(cid, "is_h"):
        if seen is _ORIG_SEEN:
            cloth = wardrobe.of(cid)
            updates = _seen_for(cloth)
        else:
            updates = seen(cid)
            if not updates:
                return (effects,)
            cloth = wardrobe.of(cid)
        if updates:
            current = cloth.cloth_see
            if any(
                part not in current or current[part] is not visible
                for part, visible in updates.items()
            ):
                merged = dict(current)
                merged.update(updates)
                wardrobe.set(cid, "cloth_see", merged)
    return (effects,)


@core.on_commit(
    char_keys=(
        flags.KEY,
        activity.TARGET,
        wardrobe.KEY,
        player_ability.KEY,
        abilities.TALENT,
    ),
    global_keys=(history.LOG,),
)
def _maintain_cloth_see(
    _before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    """
    提交期维护钩子：仅在 H 标记、交互对象、服装、透视、素质或玩家指令记录变更时触发；
    非 direct 提交且玩家或交互对象处于 H 中时，将交互对象的可见内衣合并写入其 cloth_see
    Keyword arguments:
    _before -- 本轮提交前的 GameState
    after -- 本轮提交后的 GameState
    delta -- 本轮变更摘要
    Return arguments:
    GameState -- 未变化时原样返回 after，否则返回更新 cloth_see 后的新 GameState
    """
    if delta.cause == "direct" or "0" not in after.characters:
        return after
    cid = activity.target(0, after)
    cid_key = str(cid)
    if cid_key not in after.characters:
        return after
    if not (
        flags.get(0, "is_h", after)
        or (cid != 0 and flags.get(cid, "is_h", after))
    ):
        return after
    if seen is _ORIG_SEEN:
        cloth = wardrobe.of(cid, after)
        updates = _seen_for(cloth, after)
    else:
        with working.based_on(after):
            updates = seen(cid)
        if not updates:
            return after
        cloth = wardrobe.of(cid, after)
    if not updates:
        return after
    current = cloth.cloth_see
    if not any(
        part not in current or current[part] is not visible
        for part, visible in updates.items()
    ):
        return after
    merged = dict(current)
    merged.update(updates)
    return wardrobe.with_cloth_see(after, cid, merged)
