"""
角色的污浊数据（body.dirty）
==========================
角色的键 body.dirty 稀疏存储与新角色默认值不同的污浊字段。
三张精液表（body_semen、cloth_semen、cloth_locker_semen）按 {str(id): (当前量Num, 等级int, 总量Num)}
稀疏存储非零项，静态部位名在视图里从 game_config 还原；三表相互独立，不共享可变列表。
新角色的 cloth_locker_semen 为空字典，仅在衣柜精液初始化或非空时记 locker_init=True。
condom_decoration 的元组键 (part_type, part_cid) 编成 "part_type:part_cid"。
提供零拷贝热读（has_semen_flow、body_semen_amount、enema_capacity、get）、
set、editing(cid)、reset(cid) 与 clear(cid)。
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, cast

from Script.Config import game_config
from Script.Core import game_type
from Script.Core.num import Num
from Script.Kernel import core, schema
from Script.Modules.domains import dirty_codec
from plugins import working_buffer as working

KEY = "body.dirty"
""" 污浊数据在角色数据里的键 """

_SCALAR_DEFAULTS: Mapping[str, Any] = {
    "a_clean": 0,
    "enema_capacity": 0,
    "absorbed_total_semen": 0,
}

working.register(KEY, {})
schema.declare_struct(
    KEY,
    "character",
    dirty_codec.SCHEMA_FIELDS,
    default=core.EMPTY_DATA,
    sparse=True,
)

_open: dict[int, game_type.DIRTY] = {}


def get(cid: int, field: str, game: core.GameState | None = None) -> Any:
    """零拷贝读取标量字段（a_clean、enema_capacity、absorbed_total_semen）"""
    if game is None and cid in _open:
        return getattr(_open[cid], field)
    if field not in _SCALAR_DEFAULTS:
        raise KeyError(f"{KEY} has no scalar field {field}")
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    return stored.get(field, _SCALAR_DEFAULTS[field])


def has_semen_flow(cid: int, game: core.GameState | None = None) -> bool:
    """零拷贝判断角色是否有正在流动的精液"""
    if game is None and cid in _open:
        return bool(_open[cid].semen_flow)
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    return bool(stored.get("semen_flow"))


def _body_semen_field(
    cid: int,
    part_id: int,
    open_idx: int,
    stored_idx: int,
    game: core.GameState | None,
) -> Any:
    if game is None and cid in _open:
        entry = _open[cid].body_semen.get(part_id)
        return entry[open_idx] if entry is not None else 0
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    bs = stored.get("body_semen")
    if type(bs) not in dirty_codec.MAPS and not isinstance(bs, Mapping):
        return 0
    entry = cast(Mapping[str, Any], bs).get(str(part_id))
    return entry[stored_idx] if entry is not None else 0


def body_semen_amount(
    cid: int, part_id: int, game: core.GameState | None = None
) -> Num:
    """零拷贝读取指定身体部位的当前精液量（默认 0）"""
    return cast(Num, _body_semen_field(cid, part_id, 1, 0, game))


def body_semen_level(
    cid: int, part_id: int, game: core.GameState | None = None
) -> int:
    """零拷贝读取指定身体部位的当前精液等级（默认 0）"""
    return int(_body_semen_field(cid, part_id, 2, 1, game))


def body_semen_total(
    cid: int, part_id: int, game: core.GameState | None = None
) -> Num:
    """零拷贝读取指定身体部位的累计精液量（默认 0）"""
    return cast(Num, _body_semen_field(cid, part_id, 3, 2, game))


def cloth_semen_amount(
    cid: int, cloth_type: int, game: core.GameState | None = None
) -> Num:
    """零拷贝读取指定穿着服装部位的当前精液量（默认 0）"""
    if game is None and cid in _open:
        entry = _open[cid].cloth_semen.get(cloth_type)
        return entry[1] if entry is not None else 0
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    cs = stored.get("cloth_semen")
    if type(cs) not in dirty_codec.MAPS and not isinstance(cs, Mapping):
        return 0
    entry = cast(Mapping[str, Any], cs).get(str(cloth_type))
    return entry[0] if entry is not None else 0


def enema_capacity(cid: int, game: core.GameState | None = None) -> int:
    """零拷贝读取灌肠容量（默认 0）"""
    return int(get(cid, "enema_capacity", game))


def has_condom_decoration(cid: int, game: core.GameState | None = None) -> bool:
    """零拷贝判断角色是否存在任意避孕套装饰记录"""
    if game is None and cid in _open:
        return bool(_open[cid].condom_decoration)
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    return bool(stored.get("condom_decoration"))


def has_locker_semen(cid: int, game: core.GameState | None = None) -> bool:
    """零拷贝判断角色衣柜衣物上是否存在当前精液量大于 0 的记录"""
    if game is None and cid in _open:
        return any(
            entry[1] > 0 for entry in _open[cid].cloth_locker_semen.values()
        )
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    cls = stored.get("cloth_locker_semen")
    if not cls or (
        type(cls) not in dirty_codec.MAPS and not isinstance(cls, Mapping)
    ):
        return False
    return any(entry[0] > 0 for entry in cast(Mapping[str, Any], cls).values())


def needs_reset(cid: int, game: core.GameState | None = None) -> bool:
    """零拷贝判断角色在洗浴重置前是否存在可被清零的污浊状态"""
    if game is None and cid in _open:
        return True
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    if not stored:
        return False
    if (
        stored.get("a_clean")
        or stored.get("enema_capacity")
        or stored.get("condom_decoration")
    ):
        return True
    for table_key in ("body_semen", "cloth_semen"):
        table = stored.get(table_key)
        if table and any(
            not dirty_codec.is_zero_entry(entry[0], entry[1], 0)
            for entry in cast(Mapping[str, Any], table).values()
        ):
            return True
    pd = stored.get("penis_dirty_dict")
    return bool(pd and any(cast(Mapping[str, Any], pd).values()))


def view(cid: int, game: core.GameState | None = None) -> game_type.DIRTY:
    """构造 DIRTY 视图；editing 块内返回正在编辑的对象"""
    if game is None and cid in _open:
        return _open[cid]
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    return dirty_codec.decode(stored)


def set(cid: int, **fields: Any) -> None:
    """更新标量字段（a_clean、enema_capacity、absorbed_total_semen）"""
    if cid in _open:
        for name, val in fields.items():
            setattr(_open[cid], name, val)
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    new = dict(stored)
    for name, val in fields.items():
        if name not in _SCALAR_DEFAULTS:
            raise KeyError(f"{KEY} has no scalar field {name}")
        if val == 0 and type(val) is int:
            new.pop(name, None)
        else:
            new[name] = cast(core.JSON, val)
    if not dirty_codec.same_json(stored, new):
        working.put(str(cid), KEY, cast(core.JSON, dirty_codec.canonical(new)))


@contextmanager
def editing(cid: int) -> Iterator[game_type.DIRTY]:
    """修改角色污浊数据的上下文块；退出最外层块时有改动才写回"""
    if cid in _open:
        yield _open[cid]
        return
    d = view(cid)
    _open[cid] = d
    try:
        yield d
    except Exception:
        raise
    except BaseException:
        _commit(cid, d)
        raise
    else:
        _commit(cid, d)
    finally:
        _open.pop(cid, None)


def _commit(cid: int, d: game_type.DIRTY) -> None:
    new = dirty_codec.encode(d)
    old = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    if not dirty_codec.same_json(old, new):
        working.put(str(cid), KEY, cast(core.JSON, new))


def clean_locker_semen(cid: int) -> None:
    """清理衣柜里的衣服精液并标记衣柜已初始化，已干净且已初始化时不写"""
    if cid in _open:
        _open[cid].cloth_locker_semen = {
            ct: [cfg.name, 0, 0, 0]
            for ct, cfg in game_config.config_clothing_type.items()
        }
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    need_init = bool(game_config.config_clothing_type)
    if (
        "cloth_locker_semen" not in stored
        and bool(stored.get("locker_init")) == need_init
    ):
        return
    new = dict(stored)
    new.pop("cloth_locker_semen", None)
    if need_init:
        new["locker_init"] = True
    working.put(str(cid), KEY, cast(core.JSON, dirty_codec.canonical(new)))


def swap_cloth_and_locker_semen(cid: int) -> None:
    """交换穿着衣物与衣柜衣物的精液表并标记衣柜已初始化，交换前后一致时不写"""
    if cid in _open:
        d = _open[cid]
        for ct, cfg in game_config.config_clothing_type.items():
            d.cloth_semen.setdefault(ct, [cfg.name, 0, 0, 0])
            d.cloth_locker_semen.setdefault(ct, [cfg.name, 0, 0, 0])
        d.cloth_locker_semen, d.cloth_semen = (
            d.cloth_semen,
            d.cloth_locker_semen,
        )
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    need_init = bool(game_config.config_clothing_type)
    cs = stored.get("cloth_semen")
    cls = stored.get("cloth_locker_semen")
    if (
        dirty_codec.same_json(cs, cls)
        and bool(stored.get("locker_init")) == need_init
    ):
        return
    new = dict(stored)
    if cls is not None:
        new["cloth_semen"] = cls
    else:
        new.pop("cloth_semen", None)
    if cs is not None:
        new["cloth_locker_semen"] = cs
    else:
        new.pop("cloth_locker_semen", None)
    if need_init:
        new["locker_init"] = True
    working.put(str(cid), KEY, cast(core.JSON, dirty_codec.canonical(new)))


def reset(cid: int) -> None:
    """
    洗浴/清理重置：
    清零身体与穿着服装的当前精液量与等级（保留累计量）、清零 a_clean、enema_capacity、
    condom_decoration，阴茎污浊键保留但值置 False；保留衣柜、无意识、流通与累计吸收
    """
    with editing(cid) as d:
        for entry in d.body_semen.values():
            entry[1] = 0
            entry[2] = 0
        for entry in d.cloth_semen.values():
            entry[1] = 0
            entry[2] = 0
        d.a_clean = 0
        d.enema_capacity = 0
        d.condom_decoration = {}
        for k in d.penis_dirty_dict:
            d.penis_dirty_dict[k] = False


def clear(cid: int) -> bool:
    """
    把角色污浊数据重置为全空（返回是否发生改动；若原本已有 locker_init 则保留该标记）
    Keyword arguments:
    cid -- 角色id
    Return arguments:
    bool -- 除 locker_init 外存在非默认污浊数据时为 True
    """
    if cid in _open:
        prev = dirty_codec.encode(_open[cid])
        target: dict[str, core.JSON] = (
            {"locker_init": True} if prev.get("locker_init") else {}
        )
        vars(_open[cid]).update(vars(dirty_codec.decode(target)))
        return not dirty_codec.same_json(prev, target)
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    target = {"locker_init": True} if stored.get("locker_init") else {}
    if dirty_codec.same_json(stored, target):
        return False
    working.put(str(cid), KEY, cast(core.JSON, target))
    return True


def copy_replaced(old: object, new: object, old_id: int, new_id: int) -> None:
    """角色替换迁移时复制污浊数据：旧档抄属性，v16+ 复制内核键"""
    old_attrs = vars(old)
    if "dirty" in old_attrs:
        vars(new)["dirty"] = old_attrs["dirty"]
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(old_id), KEY))
    if stored:
        working.put(str(new_id), KEY, dict(stored))


def adopt_old_save(loaded_dict: dict[str, Any]) -> int:
    """
    读档重建角色后，把旧角色对象上的 dirty 迁入 body.dirty 并删除原属性：
    对 body_semen[*][1]、absorbed_total_semen 与 semen_flow 剩余量套用 num.exact；
    NPC 缺键的服装表重置为空表，玩家保留缺键表中的合法条目并由解码补齐其余槽位；
    衣柜表始终独立存储（消除旧档别名共享）
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表
    Return arguments:
    int -- 更新条数（恒为 0）
    """
    chars = loaded_dict["character_data"]
    if not any("dirty" in vars(c) for c in chars.values()):
        return 0
    valid_cloth = game_config.config_clothing_type
    cloth_len = len(valid_cloth)
    for cid, character in chars.items():
        attrs = vars(character)
        if "dirty" not in attrs:
            if cid != 0:
                stored = cast(
                    Mapping[str, core.JSON], working.get(str(cid), KEY)
                )
                if not stored.get("locker_init"):
                    updated = dict(stored)
                    updated["locker_init"] = True
                    working.put(
                        str(cid),
                        KEY,
                        cast(core.JSON, dirty_codec.canonical(updated)),
                    )
            continue
        old = attrs.pop("dirty")
        if old is None:
            continue
        cs = getattr(old, "cloth_semen", None)
        cls = getattr(old, "cloth_locker_semen", None)
        if cid == 0:
            old.cloth_semen = (
                {k: v for k, v in cs.items() if k in valid_cloth}
                if isinstance(cs, dict)
                else {}
            )
            old.cloth_locker_semen = (
                {k: v for k, v in cls.items() if k in valid_cloth}
                if isinstance(cls, dict)
                else {}
            )
        else:
            if not isinstance(cs, dict) or len(cs) != cloth_len:
                old.cloth_semen = {}
            if not isinstance(cls, dict) or len(cls) != cloth_len:
                old.cloth_locker_semen = {}
        enc = dirty_codec.encode(old, exact=True)
        if cid != 0 and not enc.get("locker_init"):
            enc["locker_init"] = True
            enc = dirty_codec.canonical(enc)
        working.put(str(cid), KEY, cast(core.JSON, enc))
    return 0
