"""
按插件隔离的存档停放命名空间与读档期禁用插件拒载校验
====================================================
负责在冻结 v36 全局升级链的前提下编解码 save.json 中的 plugins.<id>: {version, data}：
- 启用插件的持久化字段归入自身命名空间，读档时校验 schema_version 并还原；
- 禁用插件的命名空间原样停放于 World，下次存档无损回写、重新启用后干净复原，零模块导入；
- 读档换入前检查未完成行动、未知行动与强活跃引用，所需插件被禁用时抛 index.SaveRefused 并点名插件。
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from Script.Kernel import contract, core
from Script.Kernel._contract_runtime import RUNTIME as _contract_rt
from Script.Modules.plugins.catalog import MANIFESTS, ManifestCatalog
from Script.Modules.save_load import index, kernel_values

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


def owned_state_keys() -> frozenset[str]:
    """返回当前会话全部挂载契约插件拥有的持久化状态键集合"""
    return _contract_rt.owned_state_keys()


def encode_plugins(world: core.World) -> dict[str, Any]:
    """编码活跃契约插件命名空间并原样保留已停放的禁用插件命名空间"""
    out: dict[str, Any] = {}
    active = contract.active_plugins()
    active_ids: set[str] = set()
    if active:
        global_table = world.global_data()
        char_keys = world.character_keys()
        char_tables = {who: world.character_data(who) for who in char_keys}
        for plugin in active:
            active_ids.add(plugin.id)
            g_out: dict[str, object] = {}
            for key in plugin.global_keys():
                if key in global_table:
                    g_out[key] = kernel_values.encode_value(global_table[key])
            c_out: dict[str, dict[str, object]] = {}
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
            out[plugin.id] = {
                "version": plugin.schema_version,
                "data": {"global": g_out, "characters": c_out},
            }
    for raw_pid, block in world.parked_plugins().items():
        pid = kernel_values.str_key(raw_pid)
        if pid not in active_ids:
            out[pid] = kernel_values.encode_value(block)
    return out


def decode_plugins(
    world: core.World, raw_plugins: object, tagged: bool
) -> None:
    """解码 save.json 的 plugins 映射：活跃插件校验版本并还原，禁用插件原样停放"""
    if raw_plugins is None:
        return
    if not isinstance(raw_plugins, dict):
        raise TypeError(f"plugins section {raw_plugins!r} is not a JSON object")
    parked: dict[str, core.JSON] = {}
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
        if version > plugin.schema_version:
            raise PluginSaveRefused(
                f"需要更高版本的插件 {pid}（存档版本 {version} > 当前版本 {plugin.schema_version}）"
            )
        payload = block["data"]
        if not isinstance(payload, dict):
            raise TypeError(f"plugin {pid!r} save data must be a JSON object")
        g_raw = payload.get("global", {})
        if not isinstance(g_raw, dict):
            raise TypeError(f"plugin {pid!r} global data must be a JSON object")
        if g_raw:
            kernel_values.decode_into_world(world, None, g_raw, tagged)
        c_raw = payload.get("characters", {})
        if not isinstance(c_raw, dict):
            raise TypeError(
                f"plugin {pid!r} characters data must be a JSON object"
            )
        for raw_who, char_fields in c_raw.items():
            who = kernel_values.str_key(raw_who)
            if not world.has_character(who):
                continue
            kernel_values.decode_into_world(world, who, char_fields, tagged)
    if parked:
        world.set_parked_plugins(parked)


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
    catalog: ManifestCatalog = MANIFESTS,
    active_actions: Collection[str] | None = None,
) -> None:
    """读档前校验未完成行动与强活跃引用：所需插件被禁用时抛 PluginSaveRefused 并点名插件"""
    actions = core._actions if active_actions is None else active_actions
    slot_prefix = f"存档 {save_id} " if save_id else ""
    for who in world.character_keys():
        act = world.action(who)
        if act.action_id in actions:
            continue
        label, known_manifest = _format_plugin_ref(act.action_id, catalog)
        unfinished = (
            act.status is not core.ActionStatus.FINISHED or not act.end_settled
        )
        if unfinished:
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
        validator(world, catalog)
