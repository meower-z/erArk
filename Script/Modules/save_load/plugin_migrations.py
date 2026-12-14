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
type StateDescriptor = (
    contract.CharacterField
    | contract.GlobalField
    | contract.CharacterMap
    | contract.GlobalMap
)
type Migration = Callable[[ClaimContext], None]

_VALIDATION_WORLD: core.World | None = None
_VALIDATION_WHO = "_"
_MIGRATION_ATTR = "migrate_legacy_save"


def _check_scope(
    field: StateDescriptor, who: str | None, *, allow_maps: bool = False
) -> tuple[bool, str | None]:
    if isinstance(field, contract.GlobalField) or (
        allow_maps and isinstance(field, contract.GlobalMap)
    ):
        if who is not None:
            raise TypeError(f"{field.key!r} does not accept who")
        return True, None
    if not (
        isinstance(field, contract.CharacterField)
        or (allow_maps and isinstance(field, contract.CharacterMap))
    ):
        expected = (
            "field or map descriptor"
            if allow_maps
            else "CharacterField or GlobalField"
        )
        raise TypeError(f"expected {expected}, got {field!r}")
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

    def has_field(self, field: StateDescriptor, who: str | None = None) -> bool:
        _is_global, target = _check_scope(field, who, allow_maps=True)
        return _store.has_table(target, field.key, self._world)

    def get_field(self, field: FieldDescriptor, who: str | None = None) -> JSON:
        _is_global, target = _check_scope(field, who)
        return _store.stored_value(target, field.key, self._world)

    def set_field(
        self, field: FieldDescriptor, value: JSON, who: str | None = None
    ) -> None:
        is_global, target = _check_scope(field, who)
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

    def put_entry(
        self, map_field: contract.GlobalMap, subkey: str, value: JSON
    ) -> None:
        """向全局映射字段写入经契约校验的单个条目。"""
        if not isinstance(map_field, contract.GlobalMap):
            raise TypeError(f"expected GlobalMap, got {map_field!r}")
        contract.WriteHandle(self._world).put(map_field, subkey, value)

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


def _discover_migration(
    plugin_id: str, catalog: ManifestCatalog
) -> Migration | None:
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
