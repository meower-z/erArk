"""
角色的 H 状态（h.state）
======================
角色的键 h.state 稀疏存储与 BODY_H_STATE 默认值不同的字段。
身体道具只存启用或有结束时刻的项：{str(idx): (active_bool, end_minutes_or_None)}，
静态道具名从 game_config 还原；部位绝顶字典只存非零项；群交模板非默认时才存；
多重高潮集合存有序元组。提供热读、单字段写入与 editing(cid) 块。
"""

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
import datetime
from types import MappingProxyType
from typing import Any, cast

from Script.Config import game_config
from Script.Core import game_type
from Script.Kernel import core
from Script.Modules.domains import h_state_codec, h_state_group
from plugins import character_predicate_index, working_buffer as working

KEY = "h.state"
""" H 状态在角色数据里的键 """
_EMPTY_INT_MAP: Mapping[int, int] = MappingProxyType({})

working.register(KEY, {})
_open: dict[int, game_type.BODY_H_STATE] = {}


PRED_SLEEP_PILLS = "h_state.sleep_pills"
""" 稀疏谓词：当前存在安眠药生效状态的非玩家干员 """


def _pred_sleep_pills(
    _who: str, ch: core.Character, _game: core.GameState
) -> bool:
    ch_h = ch.data.get(KEY)
    if not isinstance(ch_h, Mapping):
        return False
    bi = ch_h.get("body_item")
    if not isinstance(bi, Mapping):
        return False
    entry = bi.get("9")
    return isinstance(entry, (tuple, list)) and bool(entry) and bool(entry[0])


character_predicate_index.register(
    PRED_SLEEP_PILLS,
    predicate=_pred_sleep_pills,
    char_keys=(KEY,),
    exclude_ids=("0",),
    order_key=int,
)


def has_open_edits() -> bool:
    """返回当前是否存在尚未退出提交的 editing(cid) 会话。"""
    return bool(_open)


def has_any_sleep_pills() -> bool:
    """以 O(1) 判断全局是否存在任意处于安眠药生效状态的非玩家干员。"""
    if _open:
        return True
    _, base, revs = working.revision(KEY, working.ROSTER_REVISION)
    if type(base) is not core.GameState or revs[0] or revs[1]:
        return True
    active = character_predicate_index.members(base, PRED_SLEEP_PILLS)
    if active is not None:
        return bool(active)
    return True


def has_any_active(cid: int, game: core.GameState | None = None) -> bool:
    """零拷贝判断角色是否存在任意非默认 H 状态条目。"""
    if game is None and cid in _open:
        return True
    raw = working.get(str(cid), KEY, game)
    return isinstance(raw, Mapping) and bool(raw)


def bondage_and_bathroom(
    cid: int, game: core.GameState | None = None
) -> tuple[int, bool]:
    """一次读取角色的捆绑编号与浴室 H 标记，兼顾 editing(cid) 块内修改。"""
    if game is None and cid in _open:
        hs = _open[cid]
        return (int(hs.bondage), bool(hs.h_in_bathroom))
    raw = working.get(str(cid), KEY, game)
    if not isinstance(raw, Mapping) or not raw:
        return (0, False)
    bond_raw = raw.get("bondage", 0)
    bond_id = bond_raw if isinstance(bond_raw, int) else 0
    return (bond_id, bool(raw.get("h_in_bathroom")))


def get(cid: int, field: str, game: core.GameState | None = None) -> Any:
    """零拷贝读取单个标量/成对字段"""
    if game is None and cid in _open:
        return getattr(_open[cid], field)
    if field not in h_state_codec.SCALAR_DEFAULTS:
        raise KeyError(f"{KEY} has no scalar field {field}")
    stored = cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    val = stored.get(field, h_state_codec.SCALAR_DEFAULTS[field])
    return list(val) if field == "condom_count" else val


def body_item_on(
    cid: int, item_id: int, game: core.GameState | None = None
) -> bool:
    """零拷贝判断指定身体道具是否启用"""
    if game is None and cid in _open:
        entry = _open[cid].body_item.get(item_id)
        return bool(entry[1]) if entry is not None else False
    bi = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "body_item"
    )
    if bi is None or (
        type(bi) not in h_state_codec.MAPS and not isinstance(bi, Mapping)
    ):
        return False
    entry = cast(Mapping[str, Any], bi).get(str(item_id))
    return bool(entry[0]) if entry is not None else False


def body_item_end(
    cid: int, item_id: int, game: core.GameState | None = None
) -> datetime.datetime | None:
    """读取指定身体道具的结束时间，未设置时返回 None"""
    if game is None and cid in _open:
        entry = _open[cid].body_item.get(item_id)
        return entry[2] if entry is not None else None
    bi = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "body_item"
    )
    if bi is None or (
        type(bi) not in h_state_codec.MAPS and not isinstance(bi, Mapping)
    ):
        return None
    entry = cast(Mapping[str, Any], bi).get(str(item_id))
    return h_state_codec.decode_end(entry[1]) if entry is not None else None


def active_body_items(
    cid: int,
    ids: Collection[int] | None = None,
    game: core.GameState | None = None,
) -> list[tuple[int, datetime.datetime | None]]:
    """返回处于启用状态的身体道具列表 [(item_id, end_time)]，无启用项时零拷贝返回空表"""
    if game is None and cid in _open:
        bi_open = _open[cid].body_item
        target_ids = ids if ids is not None else bi_open.keys()
        return [
            (i, bi_open[i][2])
            for i in target_ids
            if i in bi_open and bi_open[i][1]
        ]
    bi = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "body_item"
    )
    if not bi or (
        type(bi) not in h_state_codec.MAPS and not isinstance(bi, Mapping)
    ):
        return []
    bi_map = cast(Mapping[str, Any], bi)
    if ids is not None:
        return [
            (i, h_state_codec.decode_end(entry[1]))
            for i in ids
            for entry in (bi_map.get(str(i)),)
            if entry is not None and entry[0]
        ]
    return [
        (int(k), h_state_codec.decode_end(bi_map[k][1]))
        for k in sorted(bi_map, key=int)
        if bi_map[k][0]
    ]


def orgasm_level(
    cid: int, part_id: int, game: core.GameState | None = None
) -> int:
    """零拷贝读取单个部位的高潮等级（默认 0）"""
    if game is None and cid in _open:
        return int(_open[cid].orgasm_level.get(part_id, 0))
    ol = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "orgasm_level"
    )
    if ol is None or (
        type(ol) not in h_state_codec.MAPS and not isinstance(ol, Mapping)
    ):
        return 0
    return int(cast(Mapping[str, Any], ol).get(str(part_id), 0))


def orgasm_level_map(
    cid: int, game: core.GameState | None = None
) -> Mapping[int, int]:
    """零拷贝读取角色非零部位的高潮等级映射，无高潮记录时返回空只读映射"""
    if game is None and cid in _open:
        return _open[cid].orgasm_level
    ol = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "orgasm_level"
    )
    if not ol or (
        type(ol) not in h_state_codec.MAPS and not isinstance(ol, Mapping)
    ):
        return _EMPTY_INT_MAP
    return {int(k): int(v) for k, v in cast(Mapping[str, Any], ol).items()}


def orgasm_count_totals(
    cid: int, game: core.GameState | None = None
) -> tuple[int, int]:
    """零拷贝汇总全部快感部位的单指令高潮总数与单次 H 高潮总数"""
    if game is None and cid in _open:
        oc = _open[cid].orgasm_count
        single_total = 0
        all_total = 0
        for sid in h_state_codec.feel_state_ids():
            entry = oc[sid]
            single_total += entry[0]
            all_total += entry[1]
        return single_total, all_total
    oc = cast(Mapping[str, Any], working.get(str(cid), KEY, game)).get(
        "orgasm_count"
    )
    if not oc or (
        type(oc) not in h_state_codec.MAPS and not isinstance(oc, Mapping)
    ):
        return 0, 0
    states = game_config.config_character_state
    single_total = 0
    all_total = 0
    for k, v in cast(Mapping[str, Any], oc).items():
        cfg = states.get(int(k))
        if cfg is not None and cfg.type == 0:
            single_total += v[0]
            all_total += v[1]
    return single_total, all_total


def view(
    cid: int, game: core.GameState | None = None
) -> game_type.BODY_H_STATE:
    """构造 BODY_H_STATE 视图；editing 块内返回正在编辑的对象"""
    if game is None and cid in _open:
        return _open[cid]
    return h_state_codec.decode(
        cast(Mapping[str, Any], working.get(str(cid), KEY, game))
    )


def set(cid: int, **fields: Any) -> None:
    """更新一个或多个标量/成对字段，值未变时不写"""
    if cid in _open:
        for name, val in fields.items():
            setattr(
                _open[cid], name, list(val) if name == "condom_count" else val
            )
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    new = dict(stored)
    for name, val in fields.items():
        if name not in h_state_codec.SCALAR_DEFAULTS:
            raise KeyError(f"{KEY} has no scalar field {name}")
        default = h_state_codec.SCALAR_DEFAULTS[name]
        enc: Any = tuple(val) if name == "condom_count" else val
        if enc == default and type(enc) is type(default):
            new.pop(name, None)
        else:
            new[name] = cast(core.JSON, enc)
    if not working.same(stored, new):
        working.put(str(cid), KEY, cast(core.JSON, new))


def set_body_item(
    cid: int,
    item_id: int,
    active: bool,
    end_time: datetime.datetime | None = None,
) -> None:
    """设置单个身体道具的启用状态与结束时间"""
    if cid in _open:
        _open[cid].body_item[item_id] = [
            h_state_codec.body_item_name(item_id),
            bool(active),
            end_time,
        ]
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    bi = dict(cast(Mapping[str, core.JSON], stored.get("body_item", {})))
    end_enc, key = h_state_codec.encode_end(end_time), str(item_id)
    if not active and end_enc is None:
        bi.pop(key, None)
    else:
        bi[key] = (bool(active), end_enc)
    new = dict(stored)
    if bi:
        new["body_item"] = bi
    else:
        new.pop("body_item", None)
    if not working.same(stored, new):
        working.put(str(cid), KEY, cast(core.JSON, new))


@contextmanager
def editing(cid: int) -> Iterator[game_type.BODY_H_STATE]:
    """修改角色 H 状态的上下文块；退出最外层块时有改动才写回"""
    if cid in _open:
        yield _open[cid]
        return
    hs = view(cid)
    _open[cid] = hs
    try:
        yield hs
    except Exception:
        raise
    except BaseException:
        _commit(cid, hs)
        raise
    else:
        _commit(cid, hs)
    finally:
        _open.pop(cid, None)


def _commit(cid: int, hs: game_type.BODY_H_STATE) -> None:
    new = h_state_codec.encode(hs)
    old = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
    if not working.same(old, new):
        working.put(str(cid), KEY, cast(core.JSON, new))


def reset(cid: int) -> None:
    """H 结束/入睡重置：保留 0/2 类身体道具、时停绝顶、忍住计数与群交设置"""
    if cid in _open:
        stored: Mapping[str, core.JSON] = h_state_codec.encode(_open[cid])
    else:
        stored = cast(Mapping[str, core.JSON], working.get(str(cid), KEY))
        if not stored:
            return
    new: dict[str, core.JSON] = {
        f: stored[f]
        for f in (
            "endure_not_shot_count",
            "group_sex_lock_flag",
            "all_group_sex_temple_run",
            "npc_ai_type_in_group_sex",
            "time_stop_orgasm_count",
        )
        if f in stored
    }
    old_bi = stored.get("body_item")
    if isinstance(old_bi, Mapping):
        kept_bi = {
            str(k): entry
            for k, entry in old_bi.items()
            if (cfg := game_config.config_body_item.get(int(k))) is not None
            and cfg.type in {0, 2}
        }
        if kept_bi:
            new["body_item"] = kept_bi
    if cid in _open:
        vars(_open[cid]).update(vars(h_state_codec.decode(new)))
        return
    if not working.same(stored, new):
        working.put(str(cid), KEY, cast(core.JSON, new))


def clear(cid: int) -> bool:
    """清空角色全部 H 状态（返回是否发生改动）"""
    if cid in _open:
        prev = h_state_codec.encode(_open[cid])
        vars(_open[cid]).update(vars(h_state_codec.decode({})))
        return bool(prev)
    if not working.get(str(cid), KEY):
        return False
    working.put(str(cid), KEY, {})
    return True


def remap_group_sex_ids(cid: int, id_map: Mapping[int, int]) -> None:
    """重映射角色群交部位模板里引用的角色id"""
    h_state_group.remap_group_sex_ids(KEY, editing, cid, id_map)


def remove_from_group_sex_template(cid: int, drop_ids: Collection[int]) -> int:
    """从角色群交部位模板中移除指定角色id集合，返回改动的项数"""
    return h_state_group.remove_from_group_sex_template(
        KEY, editing, cid, drop_ids
    )


def group_sex_template_has(
    cid: int, id_set: Collection[int], game: core.GameState | None = None
) -> bool:
    """检查角色群交部位模板里是否包含 id_set 中任一角色id"""
    return h_state_group.group_sex_template_has(KEY, cid, id_set, game)


def copy_replaced(old: object, new: object, old_id: int, new_id: int) -> None:
    """角色替换迁移时复制 H 状态：旧档抄属性，v16+ 复制内核键"""
    old_attrs = vars(old)
    if "h_state" in old_attrs:
        vars(new)["h_state"] = old_attrs["h_state"]
        return
    stored = cast(Mapping[str, core.JSON], working.get(str(old_id), KEY))
    if stored:
        working.put(str(new_id), KEY, dict(stored))


def adopt_old_save(loaded_dict: dict[str, Any]) -> int:
    """读档重建角色后，把旧角色对象上的 h_state 迁入 h.state 并修复旧档结构"""
    count = 0
    feel_ids = h_state_codec.feel_state_ids()
    for cid, character in loaded_dict["character_data"].items():
        attrs = vars(character)
        if "h_state" not in attrs:
            continue
        old = attrs.pop("h_state")
        if old is None:
            continue
        oc = getattr(old, "orgasm_count", None)
        if isinstance(oc, dict):
            for sid in feel_ids:
                if oc.get(sid) == 0:
                    oc[sid] = [0, 0]
                    count += 1
        bi = getattr(old, "body_item", None)
        if not isinstance(bi, dict):
            count += len(game_config.config_body_item)
            old.body_item = {}
        elif len(bi) != len(game_config.config_body_item):
            count += sum(1 for k in game_config.config_body_item if k not in bi)
        enc = h_state_codec.encode(old)
        if enc:
            working.put(str(cid), KEY, cast(core.JSON, enc))
    return count
