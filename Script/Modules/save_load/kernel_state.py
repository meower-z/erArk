"""
save_load 的内核状态：存档写入 save.json，读档、新游戏与新周目换掉内核的 World
==============================================================================
当前存档 save.json 存 World 整理后的 JSON（版本、时钟、各角色行动与数据、全局数据）
以及存档头 head。版本 36 起连续数值以四位定点整数落盘，旧存档中的 {"$frac": str(分数)} 在升级时转换。
旧存档（版本 0 至 27）只读：版本 0 没有存档标记；版本 1 至 27 在文件 "0" 与文件 "2" 记着同一个标记，
文件 "2" 缺失、损坏、标记不同或版本过高都抛 SaveRefused。
save.json 损坏、版本低于 28 或高于当前版本同样抛 SaveRefused。
每次 core.reset_world 都带 why（{"cause": ...}），save_load.reset 按它选要跑的步骤。
读档 load 换入存档里的 World，版本 0 的旧存档没有文件 "2" 时换入存档头游戏时间的空 World。
读档步骤完成导入与修补，无角色时由领域数据投影。new_game 换入开局时刻空 World 并投影。
new_round 以继承选择换入开局时刻，步骤建新周目。步骤运行时 game_time.now() 已是换入的时钟。
core.reset_world 在玩家选行动时调用会中止这次选择，所以 load 与 new_game 总是调用方最后做的事。
换入失败时内核世界保持换入前的对象，待生效的 AI 设置随之丢弃。
"""

import contextlib
import datetime
import json
import os
import random
from collections.abc import Callable, Mapping
from typing import Any

from Script.Config import normal_config
from Script.Design import game_time
from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store
from Script.Modules.gameplay_resolution import derived_registry
from Script.Modules.plugins.catalog import ManifestCatalog
from Script.Modules.save_load import index, kernel_values, plugin_saves, upgrade

LEGACY_FILE = "2"
""" 旧存档（版本 1 至 27）的内核状态文件名 """
TOKEN = "state_token"
""" 版本 1 至 27 的旧存档在存档头与文件 "2" 中存放校验标记的键名 """
FRAC = kernel_values.FRAC
""" 存档里 Fraction 的标签 """
JSON_SINCE = 28
""" 以 save.json 写出的最低存档版本 """
schema.declare_scalar(
    contract.SAVE_SEED_KEY, "global", schema.Int(0), sparse=True
)
type Settled = Callable[[core.GameState], core.GameState]
""" 存档前整理 GameState 的函数类型别名 """
type WorldSettled = Callable[[core.World], None]
""" 存档前在投机/副本 World 上就地整理的函数类型别名 """
DerivedRebuilder = derived_registry.DerivedRebuilder
""" 读档解码后重建派生全局键的函数类型别名 """


def _as_is(game: core.GameState) -> core.GameState:
    """默认的存档前整理函数，原样返回传入的 GameState"""
    return game


_settled: Settled = _as_is
""" 当前生效的存档前状态整理槽，默认为 _as_is """
_world_settled: WorldSettled | None = None
""" 可选的 World 原生存档前整理槽 """
_derived = derived_registry._derived
""" 仅在运行态保留的派生全局键到读档重建回调的映射（委托至共享派生登记表） """


def register_derived(
    key: str,
    rebuild: derived_registry.DerivedRebuilder | None = None,
    *,
    owner: str | None = None,
) -> None:
    """
    登记运行态派生索引键：委托至共享派生登记表，解码与 Reset 后按序在 World 上就地重建派生索引，
    读档时同步剥离旧存档 data 中可能残留的同名键
    Keyword arguments:
    key -- 存放在运行态派生索引中的键名
    rebuild -- 解码后就地修改 World 的重建回调，为 None 时仅在读档时剥离旧 data 残留
    owner -- 可选归属模块名，缺省取 rebuild.__module__，rebuild 为 None 时必须显式传入
    """
    derived_registry.register_derived(key, rebuild, owner=owner)


def on_settled(fn: Settled) -> Settled:
    """登记存档前整理 GameState 的函数，将 _settled 设为 fn 并清除 World 整理槽"""
    global _settled, _world_settled
    _settled = fn
    _world_settled = None
    return fn


def on_settled_world(fn: WorldSettled) -> WorldSettled:
    """登记存档前在投机/临时 World 上就地整理的函数"""
    global _settled, _world_settled
    _settled = _as_is
    _world_settled = fn
    return fn


def _encode_action(act: core.Action) -> dict[str, Any]:
    """把单个内核 Action 编码为存档 JSON 对象"""
    return {
        "action_id": act.action_id,
        "action_data": kernel_values.encode_value(act.action_data),
        "start": act.start,
        "duration": act.duration,
        "status": act.status.value,
        "interrupted_at": act.interrupted_at,
        "end_settled": act.end_settled,
    }


def _decode_action(who: str, raw: object, tagged: bool) -> core.Action:
    """把存档里的行动 JSON 对象解码为经校验的内核 Action"""
    if not isinstance(raw, dict):
        raise TypeError(f"{raw!r} is not a JSON object")
    action_id = raw["action_id"]
    action_data = kernel_values.decode_value(raw["action_data"], tagged)
    start = raw["start"]
    duration = raw["duration"]
    if not tagged and "status" not in raw:
        closed_idle = (
            action_id == core.idle.name
            and type(duration) is int
            and duration == 0
        )
        status = (
            core.ActionStatus.FINISHED
            if closed_idle
            else core.ActionStatus.IN_PROGRESS
        )
        interrupted_at = None
        end_settled = closed_idle
    else:
        raw_status = raw["status"]
        if type(raw_status) is not str:
            raise TypeError(f"{raw_status!r} is not an ActionStatus str")
        status = core.ActionStatus(raw_status)
        interrupted_at = raw["interrupted_at"]
        end_settled = raw["end_settled"]
    return core.Action(
        who,
        action_id,
        action_data,
        start,
        duration,
        status=status,
        interrupted_at=interrupted_at,
        end_settled=end_settled,
    )


def _encode_tables(
    clock: int,
    actions: Mapping[str, core.Action],
    char_tables: Mapping[str, Mapping[str, core.JSON]],
    global_table: Mapping[str, core.JSON],
    catalog: ManifestCatalog | None,
) -> dict[str, Any]:
    char_plugin_keys = plugin_saves.owned_character_keys()
    global_strip_keys = plugin_saves.owned_global_keys() | {
        plugin_saves.PARKED_PLUGINS_KEY
    }
    characters: dict[str, Any] = {}
    for raw_who, raw_table in char_tables.items():
        who = kernel_values.str_key(raw_who)
        char_data = kernel_values.encode_data(raw_table)
        if char_plugin_keys:
            for key in char_plugin_keys:
                char_data.pop(key, None)
        characters[who] = {
            "action": _encode_action(actions[raw_who]),
            "data": char_data,
        }
    glob_data = kernel_values.encode_data(global_table)
    for key in global_strip_keys:
        glob_data.pop(key, None)
    if char_plugin_keys and isinstance(
        off_dict := glob_data.get(_store.OFFSTAGE), dict
    ):
        for entry in off_dict.values():
            if isinstance(entry, dict):
                for key in char_plugin_keys:
                    entry.pop(key, None)
    out: dict[str, Any] = {
        "version": upgrade.CURRENT,
        "clock": clock,
        "characters": characters,
        "data": glob_data,
    }
    plugins_payload = plugin_saves.encode_plugins_from_tables(
        global_table, char_tables, catalog=catalog
    )
    if plugins_payload:
        out["plugins"] = plugins_payload
    return out


def encode_world(
    world: core.World, *, catalog: ManifestCatalog | None = None
) -> dict[str, Any]:
    """直接从列式 World 编码存档 JSON 对象（不含 head，运行态派生索引不落盘）"""
    char_keys = world.character_keys()
    actions = {who: world.action(who) for who in char_keys}
    char_tables = {who: world.character_data(who) for who in char_keys}
    return _encode_tables(
        world.clock, actions, char_tables, world.global_data(), catalog
    )


def encode(
    game: core.World | core.GameState, *, catalog: ManifestCatalog | None = None
) -> dict[str, Any]:
    """把 World 或 GameState 编码为存档用的 JSON 对象（不含 head，派生索引不落盘）"""
    if isinstance(game, core.World):
        return encode_world(game, catalog=catalog)
    char_keys = sorted(game.characters)
    actions = {who: game.characters[who].action for who in char_keys}
    char_tables = {who: game.characters[who].data for who in char_keys}
    return _encode_tables(game.clock, actions, char_tables, game.data, catalog)


def decode_world(
    data: dict[str, Any],
    tagged: bool,
    *,
    catalog: ManifestCatalog | None = None,
) -> core.World:
    """将存档 JSON 对象直接解码为列式 World，剥离旧档派生残留并就地重建派生索引"""
    derived = derived_registry.derived_keys()
    raw_characters = data["characters"]
    if not isinstance(raw_characters, dict):
        raise TypeError(f"{raw_characters!r} is not a JSON object")
    raw_data = data["data"]
    if not isinstance(raw_data, dict):
        raise TypeError(f"{raw_data!r} is not a JSON object")
    world = core.World(
        schema.default_schema(),
        clock=data["clock"],
        sub=0,
        initial_capacity=max(len(raw_characters), 16),
    )
    for raw_who, c in raw_characters.items():
        who = kernel_values.str_key(raw_who)
        if not isinstance(c, dict):
            raise TypeError(f"{c!r} is not a JSON object")
        world.add_character(who, _decode_action(who, c["action"], tagged))
        kernel_values.decode_into_world(world, who, c["data"], tagged)
    kernel_values.decode_into_world(world, None, raw_data, tagged, derived)
    plugin_saves.decode_plugins(
        world, data.get("plugins"), tagged, catalog=catalog
    )
    derived_registry.rebuild_world(world)
    contract.refresh_indexes(world, force_rebuild=True)
    world.journal.clear()
    world.clear_dirty()
    return world


def decode(
    data: dict[str, Any],
    tagged: bool,
    *,
    catalog: ManifestCatalog | None = None,
) -> core.GameState:
    """把存档 JSON 对象经 decode_world 解码并物化为整棵树统一持久化的 GameState"""
    return decode_world(data, tagged, catalog=catalog).snapshot_with_index()


def _encode_current_world() -> dict[str, Any]:
    if core.in_pick_draft() or core.in_settlement():
        committed = core.state()
        if _world_settled is not None:
            scratch = core.World.from_game_state(
                committed, schema.default_schema()
            )
            _world_settled(scratch)
            return encode_world(scratch)
        return encode(committed if _settled is _as_is else _settled(committed))
    w = core.world()
    if _world_settled is not None:
        if w.read_only_depth == 0:
            with w.speculate():
                _world_settled(w)
                return encode_world(w)
        scratch = core.World.from_game_state(w.to_game_state(), w.schema)
        _world_settled(scratch)
        return encode_world(scratch)
    if _settled is _as_is:
        return encode_world(w)
    return encode(_settled(w.to_game_state()))


def write(save_id: str, head: Mapping[str, core.JSON]) -> None:
    """
    把整理后的当前 World 与 head 原子写入 save.json：先写临时文件并 flush、os.fsync，
    再经 os.replace 替换 save.json（出错时删掉临时文件，原 save.json 不变）；
    替换后删除该槽位残留的旧文件 "0"、"1" 与 "2"
    Keyword arguments:
    save_id -- 存档id
    head -- 存档头字段，值为 JSON 类型
    """
    data = {**_encode_current_world(), "head": dict(head)}
    os.makedirs(index.path(save_id), exist_ok=True)
    file_path = index.file(save_id, index.SAVE_FILE)
    temporary = file_path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, file_path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(temporary)
        raise
    for name in (index.HEAD_FILE, index.CACHE_FILE, LEGACY_FILE):
        with contextlib.suppress(FileNotFoundError):
            os.remove(index.file(save_id, name))


def _legacy_json(save_id: str) -> object:
    """读取旧存档的文件 "2"；文件缺失、非 UTF-8 或不是合法 JSON 时返回 None"""
    try:
        with open(index.file(save_id, LEGACY_FILE), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _upgraded_world(
    save_id: str, data: dict[str, Any], lowest: int
) -> tuple[core.World, int]:
    """校验版本范围并沿 upgrade.STEPS 升至当前版本后直接解码为 World，失败抛 SaveRefused"""
    version = data["version"]
    if version > upgrade.CURRENT:
        raise index.SaveRefused(
            f"存档 {save_id} 的版本 {version} 高于 {upgrade.CURRENT}"
        )
    if version < lowest:
        raise index.SaveRefused(f"存档 {save_id} 的版本 {version} 无效")
    while version < upgrade.CURRENT:
        data = upgrade.STEPS[version](data)
        version += 1
    try:
        return decode_world(data, tagged=True), version
    except plugin_saves.PluginSaveRefused:
        raise
    except index.SaveRefused as exc:
        raise index.SaveRefused(f"存档 {save_id} 的状态损坏：{exc}") from None
    except (KeyError, TypeError, AttributeError, ValueError):
        raise index.SaveRefused(f"存档 {save_id} 的状态损坏") from None


def read_world(save_id: str) -> tuple[core.World | None, int]:
    """直接读回存档里的列式 World 与版本；版本 0 且无文件 "2" 时返回 (None, 0)"""
    if index.is_json(save_id):
        return _upgraded_world(save_id, index.document(save_id), JSON_SINCE)
    token = index.head(save_id).get(TOKEN)
    data = _legacy_json(save_id)
    if token is None:
        if not isinstance(data, dict):
            return None, 0
        return (
            decode_world(
                upgrade.migrate_v35_fixed_point(
                    upgrade.migrate_v33_explicit_lists(
                        upgrade.drop_v32_plan_queue(data)
                    )
                ),
                tagged=False,
            ),
            0,
        )
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("version"), int)
        or data.get(TOKEN) != token
    ):
        raise index.SaveRefused(
            f"存档 {save_id} 的文件 {LEGACY_FILE} 缺失、损坏或与存档头不符"
        )
    return _upgraded_world(save_id, data, 1)


def read(save_id: str) -> tuple[core.GameState | None, int]:
    """读回存档里的 GameState 与版本（委托至 read_world）"""
    world, version = read_world(save_id)
    if world is None:
        return None, version
    return world.snapshot_with_index(), version


def first_clock() -> int:
    """开局时刻：config.ini 里的开局日期规整到游戏日历上"""
    config = normal_config.config_normal
    start = datetime.datetime(
        config.year, config.month, config.day, config.hour, config.minute
    )
    return game_time.minutes(game_time.to_game_time(start))


def _empty_world(clock: int) -> core.World:
    return core.World(schema.default_schema(), clock=clock)


def _ensure_save_seed(world: core.World) -> None:
    """为缺少 kernel.save_seed 的新局或新周目写入 63 位确定性可序列化存档随机种子"""
    if not world.has_table(None, contract.SAVE_SEED_KEY):
        world.set_table(None, contract.SAVE_SEED_KEY, random.getrandbits(63))


def reset_clock(clock: int) -> None:
    """内核换成只有时钟、没有角色的空 World（启动时、新游戏建角色前）"""
    core.reset_world(_empty_world(clock), {"cause": "boot"})


def _reset(target: core.World | core.GameState, why: core.Data) -> None:
    from Script.Modules.save_load import settings

    before = core.world()
    before_epoch = before.epoch
    try:
        if isinstance(target, core.World):
            core.reset_world(target, why)
        else:
            core.reset_state(target, why)
    finally:
        if core.world() is before and core.world().epoch == before_epoch:
            settings.drop_pending_ai()
        else:
            settings.commit_pending_ai()


def load(save_id: str) -> None:
    """读档：直接换入存档解码得到的 World，版本 0 无文件 "2" 时换入存档头时刻的空 World"""
    world, version = read_world(save_id)
    if world is None:
        saved_at = game_time.to_game_time(index.head(save_id)["game_time"])
        world = _empty_world(game_time.minutes(saved_at))
    plugin_saves.validate_world_for_load(world, save_id=save_id)
    why: dict[str, core.JSON] = {
        "cause": "load",
        "save": save_id,
        "version": version,
    }
    _reset(world, why)


def new_game(clock: int, effects: core.World | core.Effects = ()) -> None:
    """新游戏的最后一步：换入开局 World（或将建角效果经 core.preview 落入空 World）并由 Reset 投影角色"""
    if isinstance(effects, core.World):
        world = effects
    elif effects:
        applied = core.preview(
            core.GameState(clock, core.EMPTY_CHARACTERS, core.EMPTY_DATA),
            effects,
        )
        world = core.World.from_game_state(applied, schema.default_schema())
    else:
        world = _empty_world(clock)
    _ensure_save_seed(world)
    world.journal.clear()
    world.clear_dirty()
    core.reset_world(world, {"cause": "new_game"})


def new_round(choices: Mapping[str, core.JSON]) -> None:
    """开始新周目：内核换成开局时刻空 World，Reset 步骤按继承选择建新周目并投影角色"""
    world = _empty_world(first_clock())
    _ensure_save_seed(world)
    world.journal.clear()
    world.clear_dirty()
    why: Mapping[str, core.JSON] = {"cause": "new_round", "inherit": choices}
    _reset(world, why)
