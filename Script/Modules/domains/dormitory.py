"""
宿舍管理员的全局键 base.dormitory_managers
==========================================
值是 {层号的字符串: 管理员的角色id}，0 为未任命。没有这个键时读 DEFAULT：1~9 层都未任命。
写入整值替换这个键。新值与旧值相同时不写。
"""

from collections.abc import Mapping
from typing import Any, cast

from Script.Kernel import core, schema
from Script.Modules.domains import chara_life, identity
from plugins import working_buffer as working
from Script.Modules.save_load import reset

KEY = "base.dormitory_managers"
""" 各层宿舍管理员在全局数据里的键 """
DEFAULT: Mapping[str, int] = {str(layer): 0 for layer in range(1, 10)}
""" 没有 base.dormitory_managers 时读到的值 """

working.register(KEY, cast(core.JSON, DEFAULT))
schema.declare_family(
    KEY,
    "global",
    schema.Int(0),
    default=cast(core.JSON, DEFAULT),
    sparse=False,
)


def managers(game: core.GameState | None = None) -> dict[int, int]:
    """
    各层的管理员。返回新建的 dict
    Keyword arguments:
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    dict -- 层号到角色id（0 为未任命），按层号升序排列
    """
    stored = cast(Mapping[str, int], working.get(None, KEY, game))
    return {int(layer): stored[layer] for layer in sorted(stored, key=int)}


def set_manager(layer: int, chara_id: int) -> None:
    """
    换一层的管理员。表里没有这一层时加在最后
    Keyword arguments:
    layer -- 层号
    chara_id -- 角色id，0 为撤下
    """
    current = managers()
    current[layer] = chara_id
    stored = {str(k): v for k, v in current.items()}
    if not working.same(stored, working.get(None, KEY)):
        working.put(None, KEY, stored)


PICKLED = "dormitory_managers"
""" 版本 11 之前的存档里，罗德岛对象上 {层号: 角色id} 的属性名 """


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用。从罗德岛对象上删掉 PICKLED，是 dict 时整表写进当前缓冲区
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 版本 11 之前的存档里缺了或类型不符时为 1，否则为 0，计法同 save_handle.update_dict_with_default
    """
    raw = vars(loaded_dict["rhodes_island"]).pop(PICKLED, None)
    if type(raw) is not dict:
        return 1 if version < 11 else 0
    stored = {str(layer): cid for layer, cid in raw.items()}
    if not working.same(stored, working.get(None, KEY)):
        working.put(None, KEY, stored)
    return 0


@reset.repair
def repair_overcrowded_rooms() -> None:
    """读档时将普通宿舍中超员的常规住户按既有选房规则重分配到开放普通宿舍"""
    from Script.System.Dormitory_System import common as dormitory_common

    room_residents: dict[str, list[int]] = {}
    for cid in sorted(dormitory_common.get_dormitory_resident_id_set()):
        if not identity.exists(cid):
            continue
        room_residents.setdefault(chara_life.dormitory(cid), []).append(cid)
    for room_path in sorted(room_residents):
        cids = room_residents[room_path]
        if len(cids) <= 2 or not dormitory_common.get_layer_by_dormitory_path(
            room_path
        ):
            continue
        normal_cids = [
            cid
            for cid in cids
            if dormitory_common.get_residence_type(cid) == "dormitory"
        ]
        for cid in normal_cids[2:]:
            room_occupancy = (
                dormitory_common.get_open_dormitory_room_occupancy()
            )
            if not room_occupancy:
                break
            new_room = dormitory_common.pick_dormitory_room(room_occupancy)
            if new_room == room_path:
                continue
            chara_life.dormitory.set(cid, new_room)
