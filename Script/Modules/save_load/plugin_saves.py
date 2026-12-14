"""
按插件隔离的存档停放命名空间与读档期禁用插件拒载校验
====================================================
负责在冻结 v36 全局升级链的前提下编解码 save.json 中的 plugins.<id>: {version, data}：
- 启用插件的持久化字段归入自身命名空间，读档时校验 schema_version 并还原；
- 禁用插件的命名空间原样停放于 World，下次存档无损回写、重新启用后干净复原，零模块导入；
- 读档换入前检查未完成行动、未知行动与强活跃引用，所需插件被禁用时抛 index.SaveRefused 并点名插件。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from Script.Kernel import contract, core
from Script.Kernel.state import map_delete, map_set
from Script.Modules.domains import _store
from Script.Modules.plugins.catalog import ManifestCatalog
from Script.Modules.plugins.session import mounted_catalog
from Script.Modules.save_load import index, kernel_values

PARKED_PLUGINS_KEY = "_save_load.parked_plugins"
""" 存放在 World 全局数据表中的禁用插件停放命名空间键名 """

type LoadValidator = Callable[[core.World, ManifestCatalog], None]

_load_validators: list[LoadValidator] = []


class PluginSaveRefused(index.SaveRefused):
    """因禁用插件或插件结构版本不兼容而拒绝读档的异常（保持清晰插件提示，不覆写为损坏）"""


def register_load_validator(fn: LoadValidator) -> LoadValidator:
    """登记读档前活跃引用校验器，发现需禁用插件的强引用时抛出 PluginSaveRefused"""
    if fn not in _load_validators:
        _load_validators.append(fn)
    return fn


def unregister_load_validator(fn: LoadValidator) -> None:
    """移除已登记的读档前活跃引用校验器"""
    if fn in _load_validators:
        _load_validators.remove(fn)


def parked_plugins(
    source: core.World | core.GameState,
) -> Mapping[str, core.JSON]:
    """读取 World 或 GameState 中停放的禁用插件存档命名空间只读映射"""
    if isinstance(source, core.World):
        if not source.has_table(None, PARKED_PLUGINS_KEY):
            return core.EMPTY_DATA
        raw = source.get_table(None, PARKED_PLUGINS_KEY)
    else:
        raw = source.data.get(PARKED_PLUGINS_KEY)
    return raw if isinstance(raw, Mapping) else core.EMPTY_DATA


def owned_global_keys() -> frozenset[str]:
    """返回当前会话全部挂载契约插件拥有的全局持久化状态键集合"""
    keys: set[str] = set()
    for plugin in contract.active_plugins():
        keys.update(plugin.global_keys())
    return frozenset(keys)


def owned_character_keys() -> frozenset[str]:
    """返回当前会话全部挂载契约插件拥有的角色持久化状态键集合"""
    keys: set[str] = set()
    for plugin in contract.active_plugins():
        keys.update(plugin.character_keys())
    return frozenset(keys)


def owned_state_keys() -> frozenset[str]:
    """返回当前会话全部挂载契约插件拥有的持久化状态键集合"""
    return owned_global_keys() | owned_character_keys()


def _schema_version(plugin_id: str, catalog: ManifestCatalog) -> int:
    manifest = catalog.get(plugin_id)
    return manifest.schema_version if manifest is not None else 1


def encode_plugins_from_tables(
    global_table: Mapping[str, core.JSON],
    char_tables: Mapping[str, Mapping[str, core.JSON]],
    *,
    catalog: ManifestCatalog | None = None,
) -> dict[str, Any]:
    """从全局与角色表编码活跃契约插件命名空间，并原样保留已停放的禁用插件命名空间"""
    out: dict[str, Any] = {}
    catalog = catalog or mounted_catalog()
    active = contract.active_plugins()
    active_ids: set[str] = set()
    raw_offstage = global_table.get(_store.OFFSTAGE)
    if active:
        char_keys = tuple(char_tables)
        for plugin in active:
            active_ids.add(plugin.id)
            g_out: dict[str, object] = {}
            for key in plugin.global_keys():
                if key in global_table:
                    g_out[key] = kernel_values.encode_value(global_table[key])
            c_out: dict[str, dict[str, object]] = {}
            off_out: dict[str, dict[str, object]] = {}
            p_char_keys = plugin.character_keys()
            if p_char_keys:
                for who in char_keys:
                    tbl = char_tables[who]
                    row: dict[str, object] = {}
                    for key in p_char_keys:
                        if key in tbl:
                            row[key] = kernel_values.encode_value(tbl[key])
                    if row:
                        c_out[kernel_values.str_key(who)] = row
                if isinstance(raw_offstage, Mapping):
                    for raw_who, entry in raw_offstage.items():
                        if not isinstance(entry, Mapping):
                            continue
                        off_row: dict[str, object] = {}
                        for key in p_char_keys:
                            if key in entry:
                                off_row[key] = kernel_values.encode_value(
                                    entry[key]
                                )
                        if off_row:
                            off_out[kernel_values.str_key(raw_who)] = off_row
            data_block: dict[str, Any] = {"global": g_out, "characters": c_out}
            if off_out:
                data_block["offstage"] = off_out
            out[plugin.id] = {
                "version": _schema_version(plugin.id, catalog),
                "data": data_block,
            }
    raw_parked = global_table.get(PARKED_PLUGINS_KEY)
    if isinstance(raw_parked, Mapping):
        for raw_pid, block in raw_parked.items():
            pid = kernel_values.str_key(raw_pid)
            if pid not in active_ids:
                out[pid] = kernel_values.encode_value(block)
    return out


def encode_plugins(
    source: core.World | core.GameState,
    *,
    catalog: ManifestCatalog | None = None,
) -> dict[str, Any]:
    """编码 World 或 GameState 的活跃契约插件与已停放禁用插件命名空间"""
    if isinstance(source, core.World):
        global_table = source.global_data()
        char_tables = {
            who: source.character_data(who) for who in source.character_keys()
        }
    else:
        global_table = source.data
        char_tables = {
            who: source.characters[who].data
            for who in sorted(source.characters)
        }
    return encode_plugins_from_tables(
        global_table, char_tables, catalog=catalog
    )


def _check_owned_keys(
    pid: str, scope: str, raw: object, allowed: frozenset[str]
) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise TypeError(f"plugin {pid!r} {scope} data must be a JSON object")
    checked: dict[str, object] = {}
    for raw_key, raw_val in raw.items():
        key = kernel_values.str_key(raw_key)
        if key not in allowed:
            raise ValueError(
                f"plugin {pid!r} save contains unowned {scope} key {key!r}"
            )
        checked[key] = raw_val
    return checked


def _identity_records(world: core.World) -> Mapping[str, object] | None:
    from Script.Modules.domains import identity

    stored = _store.stored_value(None, identity.KEY, world)
    return stored if isinstance(stored, Mapping) else None


def _merge_offstage_fields(
    entry: Mapping[str, core.JSON],
    fields: Mapping[str, object],
    tagged: bool,
) -> core.JSON:
    updated: Mapping[str, core.JSON] = entry
    for key, raw_val in fields.items():
        val = kernel_values.decode_value(raw_val, tagged)
        updated = map_set(updated, key, val)
    return updated


def _decode_plugin_characters(
    world: core.World,
    pid: str,
    payload: Mapping[object, object],
    allowed_char: frozenset[str],
    tagged: bool,
    updated_off: Mapping[str, core.JSON] | None,
    identities: Mapping[str, object] | None,
) -> tuple[Mapping[str, core.JSON] | None, bool]:
    c_raw = payload.get("characters", {})
    if not isinstance(c_raw, dict):
        raise TypeError(f"plugin {pid!r} characters data must be a JSON object")
    off_raw = payload.get("offstage")
    if off_raw is not None and not isinstance(off_raw, dict):
        raise TypeError(f"plugin {pid!r} offstage data must be a JSON object")
    sections: tuple[tuple[str, dict[object, object]], ...] = (
        (("character", c_raw), ("offstage", off_raw))
        if off_raw is not None
        else (("character", c_raw),)
    )
    seen_keys: dict[str, set[str]] = {}
    off_changed = False
    for scope, section in sections:
        for raw_who, raw_fields in section.items():
            who = kernel_values.str_key(raw_who)
            fields = _check_owned_keys(pid, scope, raw_fields, allowed_char)
            prev = seen_keys.get(who)
            if prev is None:
                seen_keys[who] = set(fields)
            else:
                overlap = prev & fields.keys()
                if overlap:
                    dup = sorted(overlap)[0]
                    raise ValueError(
                        f"plugin {pid!r} has duplicate key {dup!r} for"
                        f" character {who!r} in characters and offstage"
                    )
                prev.update(fields)
            if not fields:
                continue
            if world.has_character(who):
                kernel_values.decode_into_world(world, who, fields, tagged)
                continue
            if updated_off is None:
                continue
            if who in updated_off:
                existing = updated_off[who]
                if not isinstance(existing, Mapping):
                    continue
                entry: Mapping[str, core.JSON] = existing
            elif identities is not None and who in identities:
                entry = core.EMPTY_DATA
            else:
                continue
            updated_off = map_set(
                updated_off,
                who,
                _merge_offstage_fields(entry, fields, tagged),
            )
            off_changed = True
    return updated_off, off_changed


def decode_plugins(
    world: core.World,
    raw_plugins: object,
    tagged: bool,
    *,
    catalog: ManifestCatalog | None = None,
) -> None:
    """解码 save.json 的 plugins 映射：活跃插件校验版本与键归属后还原，禁用插件原样停放"""
    world.delete_table(None, PARKED_PLUGINS_KEY)
    if raw_plugins is None:
        return
    if not isinstance(raw_plugins, dict):
        raise TypeError(f"plugins section {raw_plugins!r} is not a JSON object")
    catalog = catalog or mounted_catalog()
    parked: dict[str, core.JSON] = {}
    if world.has_table(None, _store.OFFSTAGE):
        cur_off = world.get_table(None, _store.OFFSTAGE)
        updated_off: Mapping[str, core.JSON] | None = (
            cur_off if isinstance(cur_off, Mapping) else None
        )
    else:
        updated_off = core.EMPTY_DATA
    off_changed = False
    identities: Mapping[str, object] | None = None
    identities_loaded = False
    for raw_pid, block in raw_plugins.items():
        pid = kernel_values.str_key(raw_pid)
        if not isinstance(block, dict):
            raise TypeError(f"plugin {pid!r} save block must be a JSON object")
        version = block.get("version")
        if type(version) is not int or version < 1:
            raise TypeError(f"plugin {pid!r} save version must be int >= 1")
        if "data" not in block:
            raise KeyError(f"plugin {pid!r} save block missing 'data'")
        plugin = contract.active_plugin(pid)
        if plugin is None:
            parked[pid] = kernel_values.decode_value(block, tagged)
            continue
        current = _schema_version(pid, catalog)
        if version > current:
            raise PluginSaveRefused(
                f"需要更高版本的插件 {pid}（存档版本 {version} > 当前版本 {current}）"
            )
        payload = block["data"]
        if not isinstance(payload, dict):
            raise TypeError(f"plugin {pid!r} save data must be a JSON object")
        g_raw = payload.get("global", {})
        allowed_global = frozenset(plugin.global_keys())
        g_fields = _check_owned_keys(pid, "global", g_raw, allowed_global)
        if g_fields:
            kernel_values.decode_into_world(world, None, g_fields, tagged)
        if not identities_loaded:
            identities = _identity_records(world)
            identities_loaded = True
        updated_off, changed = _decode_plugin_characters(
            world,
            pid,
            payload,
            frozenset(plugin.character_keys()),
            tagged,
            updated_off,
            identities,
        )
        off_changed = off_changed or changed
    if off_changed and updated_off is not None:
        world.set_table(None, _store.OFFSTAGE, updated_off)
    if parked:
        world.set_table(None, PARKED_PLUGINS_KEY, parked)


def replace_parked_character(old_who: str, new_who: str) -> None:
    """将停放禁用插件数据中的旧角色条目迁移至新角色，并清理旧键与新角色残留"""
    if old_who == new_who:
        return
    w = _store.writable_world()
    raw_parked = parked_plugins(w)
    if not raw_parked:
        return
    updated_parked = raw_parked
    changed = False
    for pid, block in raw_parked.items():
        if not isinstance(block, Mapping):
            continue
        payload = block.get("data")
        if not isinstance(payload, Mapping):
            continue
        updated_payload = payload
        payload_changed = False
        for scope in ("characters", "offstage"):
            section = payload.get(scope)
            if not isinstance(section, Mapping):
                continue
            if old_who in section:
                next_sec = map_set(
                    map_delete(section, old_who), new_who, section[old_who]
                )
            elif new_who in section:
                next_sec = map_delete(section, new_who)
            else:
                continue
            updated_payload = (
                map_delete(updated_payload, scope)
                if scope == "offstage" and not next_sec
                else map_set(updated_payload, scope, next_sec)
            )
            payload_changed = True
        if payload_changed:
            updated_parked = map_set(
                updated_parked, pid, map_set(block, "data", updated_payload)
            )
            changed = True
    if changed:
        w.set_table(None, PARKED_PLUGINS_KEY, updated_parked)


def _format_plugin_ref(
    action_id: str, catalog: ManifestCatalog
) -> tuple[str, bool]:
    manifest = catalog.owner_for_action(action_id)
    if manifest is not None:
        return f"{manifest.display_name} ({manifest.id})", True
    if "." in action_id:
        prefix = action_id.split(".", 1)[0]
        return prefix, False
    return action_id, False


def validate_world_for_load(
    world: core.World,
    *,
    save_id: str = "",
    catalog: ManifestCatalog | None = None,
    active_actions: Collection[str] | None = None,
) -> None:
    """读档前校验未完成行动与强活跃引用：所需插件被禁用时抛 PluginSaveRefused 并点名插件"""
    active_catalog = catalog or mounted_catalog()
    actions = (
        core.active_actions() if active_actions is None else active_actions
    )
    slot_prefix = f"存档 {save_id} " if save_id else ""
    for who in world.character_keys():
        act = world.action(who)
        if act.action_id in actions:
            continue
        label, known_manifest = _format_plugin_ref(
            act.action_id, active_catalog
        )
        if not act.end_settled:
            raise PluginSaveRefused(
                f"{slot_prefix}包含未完成行动 {act.action_id}（角色 {who}），需要启用插件：{label}"
            )
        if known_manifest:
            world.set_action(
                who,
                core.Action(
                    who,
                    core.idle.name,
                    None,
                    world.clock,
                    0,
                    core.ActionStatus.FINISHED,
                    None,
                    True,
                ),
            )
            continue
        raise PluginSaveRefused(
            f"{slot_prefix}包含未注册行动 {act.action_id}（角色 {who}），可能缺少所需插件：{label}"
        )
    for validator in tuple(_load_validators):
        validator(world, active_catalog)
