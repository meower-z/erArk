from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import sys
from typing import cast

from Script.Kernel import contract, core
from Script.Kernel.state import EMPTY_DATA, JSON, map_delete, map_set
from Script.Modules.domains import _store
from Script.Modules.plugins import MANIFESTS

type Field = contract.CharacterField | contract.GlobalField


@dataclass(frozen=True, slots=True)
class ClaimContext:
    _world: core.World

    def _offstage(self) -> Mapping[str, JSON]:
        raw = _store.stored_value(None, _store.OFFSTAGE, self._world)
        return raw if isinstance(raw, Mapping) else EMPTY_DATA

    def characters(self) -> tuple[str, ...]:
        return tuple(sorted({*self._world.character_keys(), *self._offstage()}))

    def get_legacy(self, key: str, who: str | None = None) -> JSON:
        return _store.stored_value(who, key, self._world)

    def has_field(self, field: Field, who: str | None = None) -> bool:
        if who is None or self._world.has_character(who):
            return self._world.has_table(who, field.key)
        entry = self._offstage().get(who)
        return isinstance(entry, Mapping) and field.key in entry

    def _set(self, key: str, value: JSON, who: str | None) -> None:
        if who is None or self._world.has_character(who):
            self._world.set_table(who, key, value)
            return
        off = self._offstage()
        entry = off[who]
        base = entry if isinstance(entry, Mapping) else EMPTY_DATA
        self._world.set_table(
            None, _store.OFFSTAGE, map_set(off, who, map_set(base, key, value))
        )

    def set_field(
        self, field: Field, value: JSON, who: str | None = None
    ) -> None:
        if isinstance(field, contract.CharacterField):
            checked = field.set(cast(str, who), value).value
        elif who is not None:
            raise TypeError(f"GlobalField {field.key!r} does not accept who")
        else:
            checked = field.set(value).value
        self._set(field.key, checked, who)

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

    def delete_legacy_field(
        self, key: str, subkey: str, who: str | None = None
    ) -> None:
        current = self.get_legacy(key, who)
        if not isinstance(current, Mapping) or subkey not in current:
            return
        if updated := map_delete(current, subkey):
            self._set(key, updated, who)
        else:
            self.delete_legacy(key, who)


@dataclass(frozen=True, slots=True)
class Migration:
    claims: tuple[Callable[[ClaimContext], None], ...] = ()
    adopts: tuple[Callable[[contract.BaseView], contract.Changes], ...] = ()


def _module_migration(plugin_id: str) -> Migration | None:
    manifest = MANIFESTS.get(plugin_id)
    entry = manifest.python.entry if manifest and manifest.python else None
    mod = sys.modules.get(entry.split(":", 1)[0]) if entry else None
    if mod is None:
        return None
    claim_fn = getattr(mod, "claim_legacy", None)
    adopt_fn = getattr(mod, "adopt", None)
    claims = (claim_fn,) if callable(claim_fn) else ()
    adopts = (adopt_fn,) if callable(adopt_fn) else ()
    return Migration(claims, adopts) if (claims or adopts) else None


def run_claim_and_adopt(
    world: core.World,
    migrations: Mapping[contract.Plugin, Migration] | None = None,
) -> None:
    plugins = contract.active_plugins()
    order = {plugin.id: i for i, plugin in enumerate(plugins)}
    ctx = ClaimContext(world)
    for plugin in plugins:
        migration = (
            _module_migration(plugin.id)
            if migrations is None
            else migrations.get(plugin)
        )
        if migration is None:
            continue
        for claim in migration.claims:
            claim(ctx)
        for adopt in migration.adopts:
            view = contract.View(
                world,
                world.snapshot_with_index(),
                sub=world.sub,
                plugin_id=plugin.id,
                legacy_reads=contract.legacy_reads_of(plugin.id),
            )
            changes = adopt(view)
            if not isinstance(changes, tuple) or not all(
                contract.is_change(c) for c in changes
            ):
                raise TypeError(
                    f"{plugin.id}.adopt must return tuple[Change, ...], got {changes!r}"
                )
            if changes:
                contract.commit_changes(world, changes, order)
