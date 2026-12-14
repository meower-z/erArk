from __future__ import annotations

from fractions import Fraction

from Script.Kernel._contract_errors import NumericBound
from Script.Kernel._contract_fields import (
    AnyField,
    AnyMap,
    clamp_numeric,
    require_non_empty_str,
    validate_add_delta,
    validate_column_value,
)
from Script.Kernel._contract_view import ReadView, check_scope
from Script.Kernel._world_draft import interrupt_world
from Script.Kernel.state import JSON


class WriteHandle(ReadView):
    __slots__ = ()

    def for_plugin(self, plugin_id: str) -> WriteHandle:
        from Script.Kernel._contract_runtime import RUNTIME

        return WriteHandle(
            self._fresh_world(),
            self._boundary,
            sub=self._sub,
            plugin_id=plugin_id,
            legacy_reads=RUNTIME.legacy_reads_of(plugin_id),
        )

    def set(self, field: AnyField, value: JSON, who: str | None = None) -> None:
        check_scope(field, who)
        checked = validate_column_value(
            field.column,
            value,
            min_value=field.min_value,
            max_value=field.max_value,
        )
        self._fresh_world().set_table(who, field.key, checked)

    def add(
        self, field: AnyField, delta: NumericBound, who: str | None = None
    ) -> None:
        validate_add_delta(field.column, delta)
        current = self.get(field, who)
        if type(current) is bool or not isinstance(
            current, int | float | Fraction
        ):
            raise TypeError(f"non-numeric value for {field.key!r}: {current!r}")
        value = clamp_numeric(current + delta, field.min_value, field.max_value)
        self._fresh_world().set_table(who, field.key, value)

    def put(
        self, field: AnyMap, subkey: str, value: JSON, who: str | None = None
    ) -> None:
        check_scope(field, who)
        require_non_empty_str(subkey, "subkey")
        checked = validate_column_value(field.value_column, value)
        self._fresh_world().set_family_entry(who, field.key, subkey, checked)

    def delete(
        self, field: AnyMap, subkey: str, who: str | None = None
    ) -> None:
        check_scope(field, who)
        require_non_empty_str(subkey, "subkey")
        self._fresh_world().delete_family_entry(who, field.key, subkey)

    def interrupt(self, who: str) -> None:
        from Script.Kernel import core

        world = self._fresh_world()
        current = (
            core._context.current_action
            if core._world_rt._world is world
            else None
        )
        interrupt_world(world, who, current)
