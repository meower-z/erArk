from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import importlib
import sys

from Script.Kernel import contract, core, schema
from Script.Kernel.state import EMPTY_DATA, JSON, map_delete, map_set
from Script.Modules.domains import _store
from Script.Modules.plugins.catalog import ManifestCatalog
from Script.Modules.plugins.session import mounted_catalog

type FieldDescriptor = contract.CharacterField | contract.GlobalField
type Migration = Callable[[ClaimContext], None]

_MIGRATIONS: dict[str, Migration] = {}
_VALIDATION_WORLD: core.World | None = None
_VALIDATION_WHO = "_"
_MIGRATION_ATTR = "migrate_legacy_save"


def _check_field_scope(
    field: FieldDescriptor, who: str | None
) -> tuple[bool, str | None]:
    if isinstance(field, contract.GlobalField):
        if who is not None:
            raise TypeError(f"{field.key!r} does not accept who")
        return True, None
    if not isinstance(field, contract.CharacterField):
        raise TypeError(
            f"expected CharacterField or GlobalField, got {field!r}"
        )
    if type(who) is not str or not who:
        raise TypeError(f"{field.key!r} requires who")
    return False, who


def _validate_offstage_value(
    field: contract.CharacterField, value: JSON
) -> JSON:
    global _VALIDATION_WORLD
    if _VALIDATION_WORLD is None:
        _VALIDATION_WORLD = core.World(schema.Schema(), clock=0)
        _VALIDATION_WORLD.add_character(
            _VALIDATION_WHO,
            core.Action(_VALIDATION_WHO, core.idle.name, None, 0, 0),
        )
    with _VALIDATION_WORLD.speculate():
        contract.WriteHandle(_VALIDATION_WORLD).set(
            field, value, _VALIDATION_WHO
        )
        return _VALIDATION_WORLD.get_table(_VALIDATION_WHO, field.key)


@dataclass(frozen=True, slots=True)
class ClaimContext:
    _world: core.World

    def _offstage(self) -> Mapping[str, JSON]:
        raw = _store.stored_value(None, _store.OFFSTAGE, self._world)
        return raw if isinstance(raw, Mapping) else EMPTY_DATA

    def _set_raw_legacy(
        self, key: str, value: JSON, who: str | None = None
    ) -> None:
        if who is None or self._world.has_character(who):
            self._world.set_table(who, key, value)
            return
        off = self._offstage()
        entry = off[who]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        self._world.set_table(
            None, _store.OFFSTAGE, map_set(off, who, map_set(base, key, value))
        )

    def characters(self) -> tuple[str, ...]:
        return tuple(sorted({*self._world.character_keys(), *self._offstage()}))

    def get_legacy(self, key: str, who: str | None = None) -> JSON:
        return _store.stored_value(who, key, self._world)

    def has_field(self, field: FieldDescriptor, who: str | None = None) -> bool:
        is_global, target = _check_field_scope(field, who)
        if is_global or self._world.has_character(target or ""):
            return self._world.has_table(target, field.key)
        assert target is not None
        entry = self._offstage().get(target)
        return isinstance(entry, Mapping) and field.key in entry

    def get_field(self, field: FieldDescriptor, who: str | None = None) -> JSON:
        _is_global, target = _check_field_scope(field, who)
        return _store.stored_value(target, field.key, self._world)

    def set_field(
        self, field: FieldDescriptor, value: JSON, who: str | None = None
    ) -> None:
        is_global, target = _check_field_scope(field, who)
        if is_global or self._world.has_character(target or ""):
            contract.WriteHandle(self._world).set(field, value, target)
            return
        assert isinstance(field, contract.CharacterField)
        assert target is not None
        checked = _validate_offstage_value(field, value)
        off = self._offstage()
        entry = off[target]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        self._world.set_table(
            None,
            _store.OFFSTAGE,
            map_set(off, target, map_set(base, field.key, checked)),
        )

    def delete_legacy(self, key: str, who: str | None = None) -> None:
        if who is None or self._world.has_character(who):
            self._world.delete_table(who, key)
            return
        off = self._offstage()
        entry = off.get(who)
        if isinstance(entry, Mapping) and key in entry:
            self._world.set_table(
                None,
                _store.OFFSTAGE,
                map_set(off, who, map_delete(entry, key)),
            )

    def delete_legacy_fields(
        self, key: str, subkeys: Iterable[str], who: str | None = None
    ) -> None:
        current = self.get_legacy(key, who)
        if not isinstance(current, Mapping):
            return
        updated: Mapping[str, JSON] = current
        changed = False
        for subkey in subkeys:
            if subkey in updated:
                updated = map_delete(updated, subkey)
                changed = True
        if not changed:
            return
        if updated:
            self._set_raw_legacy(key, updated, who)
        else:
            self.delete_legacy(key, who)


def register_migration(plugin_id: str, fn: Migration) -> Migration:
    """按插件 id 登记旧存档认领迁移函数（同名重复登记覆盖前者）"""
    if type(plugin_id) is not str or not plugin_id:
        raise TypeError(f"plugin_id must be non-empty str, got {plugin_id!r}")
    if not callable(fn):
        raise TypeError(f"migration for {plugin_id!r} must be callable")
    _MIGRATIONS[plugin_id] = fn
    return fn


def unregister_migration(plugin_id: str) -> None:
    """移除指定插件 id 的显式旧存档认领迁移函数"""
    _MIGRATIONS.pop(plugin_id, None)


def _discover_migration(
    plugin_id: str, catalog: ManifestCatalog
) -> Migration | None:
    if registered := _MIGRATIONS.get(plugin_id):
        return registered
    manifest = catalog.get(plugin_id)
    if (
        manifest is None
        or manifest.python is None
        or manifest.python.entry is None
    ):
        return None
    mod_name = manifest.python.entry.split(":", 1)[0]
    mod = sys.modules.get(mod_name)
    if mod is None:
        mod = importlib.import_module(mod_name)
    fn = getattr(mod, _MIGRATION_ATTR, None)
    return fn if callable(fn) else None


def run_claim_and_adopt(
    world: core.World,
    migrations: Mapping[str, Migration] | None = None,
    *,
    catalog: ManifestCatalog | None = None,
) -> None:
    ctx = ClaimContext(world)
    active_catalog = catalog or mounted_catalog()
    for plugin in contract.active_plugins():
        migrate = (
            migrations.get(plugin.id)
            if migrations is not None
            else _discover_migration(plugin.id, active_catalog)
        )
        if migrate is not None:
            migrate(ctx)
