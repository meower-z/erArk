"""
角色的服装：角色键 body.cloth
=============================
值是 {CLOTH 的属性名: 属性值}，按 FIELDS 顺序存冻结映射，字典键存字符串，列表存元组。
含 clothing_tem、cloth_wear、cloth_off、cloth_locker_in_shower、cloth_locker_in_dormitory、
cloth_see、stolen_panties_in_unconscious、stolen_socks_in_unconscious 与 equipment_condition。
缺省读 CLOTH()；of 返回只读 ClothView，clone_mutable_snapshot 返回可变副本。
put 整值替换；set、set_fields、set_part、append、remove 直接按字段增量更新并复用未改字段，无变化跳过写入；
后三者遇未知字段抛 AttributeError。
"""

import builtins
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, cast

from Script.Config import game_config
from Script.Core import game_type
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import counts, identity
from Script.Modules.gameplay_resolution import readonly
from plugins import working_buffer as working
from Script.Modules.save_load import reset

KEY = "body.cloth"
""" 服装在角色数据里的键 """
PICKLED = "cloth"
""" 版本 19 之前的存档里，角色对象上服装的属性名 """
FIELDS = tuple(vars(game_type.CLOTH()))
""" 存下的 CLOTH 属性名，按 CLOTH() 里的顺序 """
_FIELD_SET = frozenset(FIELDS)
""" 允许写入的 CLOTH 属性名集合 """
_ATOMS = frozenset((int, bool, float, str, type(None)))
""" 编解码时原样交回的值的类型 """
_MAPS = frozenset((dict, MappingProxyType, *kernel_state.PERSISTENT_MAP_TYPES))
""" 解码与比对时不用再查 Mapping 的映射类型 """


def _encoded(value: Any) -> core.JSON:
    kind = type(value)
    if kind in _ATOMS:
        return cast(core.JSON, value)
    if kind in _MAPS:
        return {
            str(k): v if type(v) in _ATOMS else _encoded(v)
            for k, v in value.items()
        }
    if kind is list or kind is tuple:
        return tuple(v if type(v) in _ATOMS else _encoded(v) for v in value)
    if isinstance(value, Mapping):
        return {
            str(k): v if type(v) in _ATOMS else _encoded(v)
            for k, v in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(v if type(v) in _ATOMS else _encoded(v) for v in value)
    return cast(core.JSON, value)


def _encoded_frozen(value: Any) -> core.JSON:
    kind = type(value)
    if kind in _ATOMS:
        return cast(core.JSON, value)
    if kind is tuple:
        for item in value:
            if type(item) not in _ATOMS:
                return tuple(
                    x if type(x) in _ATOMS else _encoded_frozen(x)
                    for x in value
                )
        return cast(core.JSON, value)
    if kind is list:
        return tuple(
            x if type(x) in _ATOMS else _encoded_frozen(x) for x in value
        )
    if kind in _MAPS:
        return MappingProxyType(
            {
                str(k): v if type(v) in _ATOMS else _encoded_frozen(v)
                for k, v in value.items()
            }
        )
    if isinstance(value, Mapping):
        return MappingProxyType(
            {
                str(k): v if type(v) in _ATOMS else _encoded_frozen(v)
                for k, v in value.items()
            }
        )
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(
            x if type(x) in _ATOMS else _encoded_frozen(x) for x in value
        )
    return core.frozen(value)


def _same(a: object, b: object) -> bool:
    if a is b:
        return True
    ka = type(a)
    kb = type(b)
    if ka in _ATOMS and kb in _ATOMS:
        return ka is kb and a == b
    if ka is tuple and kb is tuple:
        sa = cast(tuple[Any, ...], a)
        sb = cast(tuple[Any, ...], b)
        return len(sa) == len(sb) and all(
            _same(x, y) for x, y in zip(sa, sb, strict=True)
        )
    if kernel_state.is_persistent_map(a) or kernel_state.is_persistent_map(b):
        return working.same(a, b)
    if (ka in _MAPS or isinstance(a, Mapping)) and (
        kb in _MAPS or isinstance(b, Mapping)
    ):
        ma = cast(Mapping[str, Any], a)
        mb = cast(Mapping[str, Any], b)
        if len(ma) != len(mb):
            return False
        return all(
            k1 == k2 and _same(v1, v2)
            for (k1, v1), (k2, v2) in zip(ma.items(), mb.items(), strict=True)
        )
    return ka is kb and a == b


def _decoded(value: core.JSON) -> Any:
    kind = type(value)
    if kind in _ATOMS:
        return value
    if kind is tuple:
        seq = cast(Sequence[core.JSON], value)
        return [v if type(v) in _ATOMS else _decoded(v) for v in seq]
    if kind in _MAPS or isinstance(value, Mapping):
        table = cast(Mapping[str, core.JSON], value)
        return {
            int(k): v if type(v) in _ATOMS else _decoded(v)
            for k, v in table.items()
        }
    if isinstance(value, tuple | list):
        return [_decoded(v) for v in value]
    return value


def encode(cloth: game_type.CLOTH) -> dict[str, core.JSON]:
    """
    把 CLOTH 换成存下的值，只取 FIELDS 里的属性
    Keyword arguments:
    cloth -- 服装
    Return arguments:
    dict -- 属性名到值，字典的键换成字符串，列表换成元组
    """
    attrs = vars(cloth)
    return {name: _encoded(attrs[name]) for name in FIELDS}


_DEFAULT_CLOTH = encode(game_type.CLOTH())
working.register(KEY, _DEFAULT_CLOTH)
schema.declare_struct(
    KEY,
    "character",
    {
        "clothing_tem": schema.Vec(schema.ColumnKind.INT, None, ()),
        "cloth_wear": schema.Bag(core.EMPTY_DATA),
        "cloth_off": schema.Bag(core.EMPTY_DATA),
        "cloth_locker_in_shower": schema.Bag(core.EMPTY_DATA),
        "cloth_locker_in_dormitory": schema.Bag(core.EMPTY_DATA),
        "cloth_see": schema.Bag(core.EMPTY_DATA),
        "stolen_panties_in_unconscious": schema.Bool(False),
        "stolen_socks_in_unconscious": schema.Bool(False),
        "equipment_condition": schema.Int(0),
    },
    default=_DEFAULT_CLOTH,
    sparse=False,
)


@dataclass(frozen=True, slots=True)
class ClothView:
    """角色服装的只读视图，包含与 CLOTH 相同的九个字段。容器字段为只读映射与元组，不可原地修改。"""

    clothing_tem: tuple[int, ...]
    cloth_wear: Mapping[int, tuple[int, ...]]
    cloth_off: Mapping[int, tuple[int, ...]]
    cloth_locker_in_shower: Mapping[int, tuple[int, ...]]
    cloth_locker_in_dormitory: Mapping[int, tuple[int, ...]]
    cloth_see: Mapping[int, bool]
    stolen_panties_in_unconscious: bool
    stolen_socks_in_unconscious: bool
    equipment_condition: float


def _viewed(value: core.JSON) -> Any:
    kind = type(value)
    if kind in _ATOMS or kind is tuple:
        return value
    if kind in _MAPS or isinstance(value, Mapping):
        table = cast(Mapping[str, core.JSON], value)
        return MappingProxyType({int(k): _viewed(v) for k, v in table.items()})
    return value


def _view(stored: core.JSON) -> ClothView:
    table = cast(Mapping[str, core.JSON], stored)
    return ClothView(**{name: _viewed(v) for name, v in table.items()})


def of(cid: int, game: core.GameState | None = None) -> ClothView:
    """
    读取角色服装的只读视图，原始值未变时复用缓存
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读该 GameState，为 None 时读当前缓冲区（含未套用的写入）
    Return arguments:
    ClothView -- 角色服装的只读视图，不可原地修改
    """
    return readonly.view(str(cid), KEY, _view, game)


def clone_mutable_snapshot(
    cid: int, game: core.GameState | None = None
) -> game_type.CLOTH:
    """
    按当前存下的服装数据新建可修改的 CLOTH 副本，修改副本不影响存下的服装
    Keyword arguments:
    cid -- 角色id
    game -- 给出时只读该 GameState，为 None 时读当前缓冲区（含未套用的写入）
    Return arguments:
    game_type.CLOTH -- 新建的可修改服装对象，字典键还原为 int，元组还原为 list
    """
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY, game))
    made = object.__new__(game_type.CLOTH)
    vars(made).update({name: _decoded(v) for name, v in stored.items()})
    return made


def put(cid: int, cloth: game_type.CLOTH) -> None:
    """
    把角色的服装整个换成 cloth，写进当前缓冲区。换成存下的值后，与当前值相同时不写
    Keyword arguments:
    cid -- 角色id
    cloth -- 服装
    """
    who = str(cid)
    old = cast(Mapping[str, core.JSON], working.get(who, KEY))
    attrs = vars(cloth)
    new_dict: dict[str, core.JSON] = {}
    changed = len(old) != len(FIELDS)
    for name in FIELDS:
        encoded = _encoded_frozen(attrs[name])
        if name in old and _same(old[name], encoded):
            new_dict[name] = old[name]
        else:
            changed = True
            new_dict[name] = encoded
    if changed:
        working.put(who, KEY, MappingProxyType(new_dict))


def set(cid: int, field: str, value: Any) -> None:
    """
    把服装的一个属性换成 value，同 cloth.<field> = value，写进当前缓冲区；未变化时不写
    Keyword arguments:
    cid -- 角色id
    field -- 属性名
    value -- 新值
    """
    if field not in _FIELD_SET:
        return
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY))
    encoded = _encoded_frozen(value)
    if field in stored and _same(stored[field], encoded):
        return
    updated = dict(stored)
    updated[field] = encoded
    working.put(who, KEY, MappingProxyType(updated))


def with_field(
    game: core.GameState, cid: int, field: str, value: Any
) -> core.GameState:
    """
    在给定不可变 GameState 上返回更新服装单个属性后的新状态，字段非法或未变化时原样返回
    Keyword arguments:
    game -- 不可变 GameState 快照
    cid -- 角色id
    field -- 属性名，仅处理 FIELDS 内的属性
    value -- 新值
    Return arguments:
    GameState -- 更新后的 GameState（未变化时为原对象）
    """
    if field not in _FIELD_SET:
        return game
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY, game))
    encoded = _encoded_frozen(value)
    if field in stored and _same(stored[field], encoded):
        return game
    return core.with_value(
        game, who, KEY, kernel_state.map_set(stored, field, encoded)
    )


def set_fields(cid: int, **fields: Any) -> None:
    """
    一次更新服装的多个属性并写进当前缓冲区，所有给出的属性均未变化时不写
    Keyword arguments:
    cid -- 角色id
    fields -- 属性名到新值的关键字参数，仅处理 FIELDS 内的属性
    """
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY))
    updated: dict[str, core.JSON] | None = None
    for field, value in fields.items():
        if field not in _FIELD_SET:
            continue
        encoded = _encoded_frozen(value)
        if field in stored and _same(stored[field], encoded):
            continue
        if updated is None:
            updated = dict(stored)
        updated[field] = encoded
    if updated is not None:
        working.put(who, KEY, MappingProxyType(updated))


def _require_field(field: str) -> None:
    if field not in _FIELD_SET:
        raise AttributeError(f"'CLOTH' object has no attribute {field!r}")


def set_part(cid: int, field: str, part: int, value: Any) -> None:
    """
    把服装一个字典属性里一个部位的值换成 value，同 cloth.<field>[part] = value，写进当前缓冲区；未变化时不写
    Keyword arguments:
    cid -- 角色id
    field -- 属性名，不在 FIELDS 内时报 AttributeError
    part -- 部位编号
    value -- 新值
    """
    _require_field(field)
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY))
    old_map = cast(Mapping[str, core.JSON], stored[field])
    part_key = str(part)
    encoded = _encoded_frozen(value)
    if part_key in old_map and _same(old_map[part_key], encoded):
        return
    new_map = dict(old_map)
    new_map[part_key] = encoded
    updated = dict(stored)
    updated[field] = MappingProxyType(new_map)
    working.put(who, KEY, MappingProxyType(updated))


def append(cid: int, field: str, part: int, cloth_id: int) -> None:
    """
    在服装一个字典属性里一个部位的列表最后加上 cloth_id，同 cloth.<field>[part].append(cloth_id)，写进当前缓冲区
    Keyword arguments:
    cid -- 角色id
    field -- 属性名，不在 FIELDS 内时报 AttributeError
    part -- 部位编号
    cloth_id -- 服装id
    """
    _require_field(field)
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY))
    old_map = cast(Mapping[str, core.JSON], stored[field])
    part_key = str(part)
    if part_key not in old_map:
        raise KeyError(part)
    old_seq = cast(tuple[core.JSON, ...], old_map[part_key])
    new_map = dict(old_map)
    new_map[part_key] = (*old_seq, _encoded_frozen(cloth_id))
    updated = dict(stored)
    updated[field] = MappingProxyType(new_map)
    working.put(who, KEY, MappingProxyType(updated))


def remove(cid: int, field: str, part: int, cloth_id: int) -> None:
    """
    从服装一个字典属性里一个部位的列表里删掉第一个 cloth_id，同 cloth.<field>[part].remove(cloth_id)，写进当前缓冲区
    Keyword arguments:
    cid -- 角色id
    field -- 属性名，不在 FIELDS 内时报 AttributeError
    part -- 部位编号
    cloth_id -- 服装id，列表里没有时报 ValueError
    """
    _require_field(field)
    who = str(cid)
    stored = cast(Mapping[str, core.JSON], working.get(who, KEY))
    old_map = cast(Mapping[str, core.JSON], stored[field])
    part_key = str(part)
    if part_key not in old_map:
        raise KeyError(part)
    old_seq = cast(tuple[core.JSON, ...], old_map[part_key])
    idx = old_seq.index(cloth_id)
    new_map = dict(old_map)
    new_map[part_key] = old_seq[:idx] + old_seq[idx + 1 :]
    updated = dict(stored)
    updated[field] = MappingProxyType(new_map)
    working.put(who, KEY, MappingProxyType(updated))


def adopt_old_save(loaded_dict: dict[str, Any]) -> None:
    """
    读档时调用。存档里的角色对象带着 PICKLED 属性时（版本 19 之前的存档），从对象上删掉它，再用 put 写进当前缓冲区。
    服装对象缺的属性取 CLOTH() 的值，FIELDS 以外的属性不存
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    """
    for cid, pickled in counts.taken(loaded_dict, PICKLED):
        cloth = game_type.CLOTH()
        vars(cloth).update(vars(pickled))
        put(cid, cloth)


_CLOTH_CONTAINERS: tuple[str, ...] = (
    "cloth_wear",
    "cloth_off",
    "cloth_locker_in_shower",
    "cloth_locker_in_dormitory",
)
""" 读档修补检查的四个服装容器属性名 """


def _cloth_needs_repair(view: ClothView, tem: Mapping[int, Any] | None) -> bool:
    if tem and isinstance(view.clothing_tem, tuple | list):
        for item in view.clothing_tem:
            if type(item) is not int or item not in tem:
                return True
    for attr in _CLOTH_CONTAINERS:
        container = getattr(view, attr, None)
        if not isinstance(container, Mapping):
            continue
        for slot, items in container.items():
            if not isinstance(items, tuple | list):
                continue
            if tem:
                for item in items:
                    if (
                        type(item) is not int
                        or item == 0
                        or item not in tem
                        or getattr(tem[item], "clothing_type", None) != slot
                    ):
                        return True
            if all(type(item) is int for item in items) and len(items) != len(
                builtins.set(items)
            ):
                return True
    return False


@reset.repair
def repair_clothing() -> None:
    """读档时清除非法与重复的服装编号，把错位服装归入对应槽位，并清理无效的个人服装模板编号"""
    tem = cast(
        Mapping[int, Any] | None,
        getattr(game_config, "config_clothing_tem", None),
    )
    for cid in identity.ids():
        if not _cloth_needs_repair(of(cid), tem):
            continue
        cloth = clone_mutable_snapshot(cid)
        if tem:
            for attr in _CLOTH_CONTAINERS:
                container = getattr(cloth, attr, None)
                if not isinstance(container, dict):
                    continue
                for slot, lst in list(container.items()):
                    if not isinstance(lst, list):
                        continue
                    kept: list[int] = []
                    misplaced: list[int] = []
                    for item in lst:
                        if (
                            type(item) is not int
                            or item == 0
                            or item not in tem
                        ):
                            continue
                        if getattr(tem[item], "clothing_type", None) != slot:
                            misplaced.append(item)
                        else:
                            kept.append(item)
                    if len(kept) != len(lst):
                        lst[:] = kept
                        for item in misplaced:
                            target = getattr(tem[item], "clothing_type", None)
                            if (
                                isinstance(target, int)
                                and target in container
                                and isinstance(container[target], list)
                                and item not in container[target]
                            ):
                                container[target].append(item)
        for attr in _CLOTH_CONTAINERS:
            container = getattr(cloth, attr, None)
            if not isinstance(container, dict):
                continue
            for lst in container.values():
                if not isinstance(lst, list) or any(
                    type(item) is not int for item in lst
                ):
                    continue
                seen: builtins.set[int] = builtins.set()
                deduped: list[int] = []
                for item in lst:
                    if item not in seen:
                        seen.add(item)
                        deduped.append(item)
                if len(deduped) != len(lst):
                    lst[:] = deduped
        if tem and isinstance(cloth.clothing_tem, list):
            cloth.clothing_tem[:] = [
                item
                for item in cloth.clothing_tem
                if type(item) is int and item in tem
            ]
        put(cid, cloth)
