"""
玩家看见交互对象的内衣（cloth_see）
===================================
seen 判定角色穿着的胸衣（部位 6）与内裤（部位 9）能否被玩家看见。
玩家开启透视（visual 为真且拥有素质 307）或对应外层部位（外衣 5、下衣 8）未穿衣物时，该内衣可见。
_maintain_cloth_see 作为 @core.on_world_commit 提交期维护钩子，仅在 H 标记、交互对象、服装、透视能力、
素质表或玩家指令记录变更时触发；在非 direct 提交且玩家或交互对象处于 H 中时，
将交互对象的 seen 结果直接合并写回实时 World 的 cloth_see 字段。
"""

from collections.abc import Mapping
from typing import cast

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


@core.on_world_commit(
    tables=(
        flags.KEY,
        activity.TARGET,
        wardrobe.KEY,
        player_ability.KEY,
        abilities.TALENT,
        history.LOG,
    ),
)
def _maintain_cloth_see(
    world: core.World,
    _feed: tuple[tuple[int, int, int], ...],
    _roster_touched: frozenset[str],
    cause: core.CommitCause,
) -> None:
    """
    提交期维护钩子：仅在 H 标记、交互对象、服装、透视、素质或玩家指令记录变更时触发；
    非 direct 提交且玩家或交互对象处于 H 中时，将交互对象的可见内衣合并写回 World
    Keyword arguments:
    world -- 本轮提交后的实时 World
    _feed -- 本轮 Journal 变更流
    _roster_touched -- 本轮名册触碰角色键集合
    cause -- 本轮提交来源
    """
    if cause == "direct" or not world.has_character("0"):
        return
    raw_target = world.get_table("0", activity.TARGET)
    cid = (
        raw_target
        if isinstance(raw_target, int) and not isinstance(raw_target, bool)
        else 0
    )
    cid_key = str(cid)
    if not world.has_character(cid_key):
        return
    if not (
        world.get_struct_field("0", flags.KEY, "is_h")
        or (cid != 0 and world.get_struct_field(cid_key, flags.KEY, "is_h"))
    ):
        return
    has_cloth = world.has_table(cid_key, wardrobe.KEY)
    if seen is _ORIG_SEEN:
        wear = cast(
            Mapping[str, tuple[int, ...]],
            world.get_struct_field(cid_key, wardrobe.KEY, "cloth_wear"),
        )
        if not wear.get("6") and not wear.get("9"):
            return
        talent = cast(
            Mapping[str, int], world.get_family("0", abilities.TALENT)
        )
        xray = bool(
            world.get_struct_field("0", player_ability.KEY, "visual")
            and talent.get("307", 0)
        )
        updates = {
            part: xray or not wear.get(str(part - 1))
            for part in UNDERWEAR
            if wear.get(str(part))
        }
    else:
        with working.based_on(world.snapshot()):
            updates = seen(cid)
    if not updates:
        return
    if has_cloth:
        current = cast(
            Mapping[str, bool],
            world.get_struct_field(cid_key, wardrobe.KEY, "cloth_see"),
        )
    else:
        cloth_tbl = cast(
            Mapping[str, object], world.get_table(cid_key, wardrobe.KEY)
        )
        current = cast(Mapping[str, bool], cloth_tbl["cloth_see"])
    if not any(
        str(part) not in current or current[str(part)] is not visible
        for part, visible in updates.items()
    ):
        return
    merged = {k: v for k, v in current.items()}
    for part, visible in updates.items():
        merged[str(part)] = visible
    if has_cloth:
        world.set_struct_field(cid_key, wardrobe.KEY, "cloth_see", merged)
    else:
        full_tbl = {
            k: v
            for k, v in cast(
                Mapping[str, object], world.get_table(cid_key, wardrobe.KEY)
            ).items()
        }
        full_tbl["cloth_see"] = merged
        world.set_table(cid_key, wardrobe.KEY, full_tbl)
