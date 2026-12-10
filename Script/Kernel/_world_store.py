"""
内核单作用域列式存储（_ScopeStore）
===================================
维护 character 或 global 作用域的连续 array('q') 列缓冲、存在位图、
溢出表、族表、兜底表与扩展键槽位，并配合事务日志完成读写、行回收与复原。
"""

from __future__ import annotations

from array import array
from collections.abc import Iterable

from Script.Kernel import _world_structs
from Script.Kernel._world_encoding import (
    TBL_FAMILY,
    TBL_SCALAR,
    TBL_STRUCT,
    EnumInterner,
    _decode_cell,
    _encode_cell,
    _ScopeTags,
    build_scope_indices,
    encode_rat_cell,
)
from Script.Kernel.journal import MISSING, Journal, MissingType
from Script.Kernel.schema import (
    ColumnKind,
    ColumnSlot,
    Schema,
    ScopeLayout,
    TableSpec,
)
from Script.Kernel.state import JSON, _frozen_key
from Script.Kernel.world_views import ColdValue, freeze_cold


class _ScopeStore:
    """单作用域（character 或 global）的统一列式存储与日志读写内核"""

    __slots__ = (
        "tags",
        "layout",
        "cols",
        "stride",
        "col_defaults",
        "col_to_struct",
        "structs",
        "struct_index",
        "struct_count",
        "fams",
        "fam_count",
        "fam_defaults",
        "bags_meta",
        "bag_count",
        "bag_defaults",
        "scalar_tables",
        "table_slots",
        "derived_tables",
        "cells",
        "dens",
        "col_present",
        "struct_present",
        "spill",
        "struct_extras",
        "struct_raw",
        "families",
        "bags",
        "extras",
        "dirty_rows",
        "dirty_unindexed_by_row",
        "json_cache",
        "_interner",
        "_journal",
    )

    def __init__(
        self,
        schema: Schema,
        scope_layout: ScopeLayout,
        specs: Iterable[TableSpec],
        tags: _ScopeTags,
        capacity: int,
        interner: EnumInterner,
        journal: Journal,
    ) -> None:
        self.tags = tags
        self.layout = scope_layout
        self._interner = interner
        self._journal = journal
        self.cols: tuple[ColumnSlot, ...] = scope_layout.columns
        self.stride: int = len(self.cols)
        self.col_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(
                schema.table(slot.table).default
                if slot.field is None
                else slot.spec.default
            )
            for slot in self.cols
        )
        (
            self.structs,
            self.struct_index,
            self.col_to_struct,
            self.scalar_tables,
            self.table_slots,
            self.derived_tables,
        ) = build_scope_indices(specs, scope_layout)
        self.struct_count: int = len(self.structs)
        self.fams = scope_layout.families
        self.fam_count: int = len(self.fams)
        self.fam_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(schema.table(slot.table).default) for slot in self.fams
        )
        self.bags_meta = scope_layout.bags
        self.bag_count: int = len(self.bags_meta)
        self.bag_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(schema.table(slot.table).default)
            for slot in self.bags_meta
        )
        self.cells: array[int] = array("q", [0] * (capacity * self.stride))
        self.dens: array[int] = array("q", [0] * (capacity * self.stride))
        self.col_present: bytearray = bytearray(capacity * self.stride)
        self.struct_present: bytearray = bytearray(capacity * self.struct_count)
        self.spill: dict[int, ColdValue] = {}
        self.struct_extras: dict[int, dict[str, ColdValue]] = {}
        self.struct_raw: dict[int, ColdValue] = {}
        self.families: list[ColdValue | MissingType] = [MISSING] * (
            capacity * self.fam_count
        )
        self.bags: list[ColdValue | MissingType] = [MISSING] * (
            capacity * self.bag_count
        )
        self.extras: list[dict[str, ColdValue] | None] = [None] * capacity
        self.dirty_rows: set[int] = set()
        self.dirty_unindexed_by_row: dict[int, set[str]] = {}
        self.json_cache: dict[int, dict[str, JSON]] = {}

    def invalidate_json(self, row: int, key: str | None = None) -> None:
        if key is None:
            self.json_cache.pop(row, None)
        elif (row_map := self.json_cache.get(row)) is not None:
            row_map.pop(key, None)

    def mark_unindexed_dirty(self, row: int, table: str) -> None:
        """记录指定行触达的非索引表名（扩展表或结构体扩展/原始值/删除）"""
        self.dirty_rows.add(row)
        self.invalidate_json(row, table)
        self.dirty_unindexed_by_row.setdefault(row, set()).add(table)

    def grow(self, delta: int) -> None:
        """按 delta 行扩展连续列缓冲与冷槽列表（遇 BufferError 原子回滚）"""
        buffers = (
            (self.cells, len(self.cells)),
            (self.dens, len(self.dens)),
            (self.col_present, len(self.col_present)),
            (self.struct_present, len(self.struct_present)),
        )
        try:
            if self.stride:
                zeros = array("q", [0] * (delta * self.stride))
                self.cells.extend(zeros)
                self.dens.extend(zeros)
                self.col_present.extend(bytearray(delta * self.stride))
            if self.struct_count:
                self.struct_present.extend(bytearray(delta * self.struct_count))
        except BaseException:
            for buf, prev_len in buffers:
                if len(buf) > prev_len:
                    del buf[prev_len:]
            raise
        if self.fam_count:
            self.families.extend([MISSING] * (delta * self.fam_count))
        if self.bag_count:
            self.bags.extend([MISSING] * (delta * self.bag_count))
        self.extras.extend([None] * delta)

    def _set_struct_present(self, row: int, sid: int, flag: int) -> None:
        flat_st = row * self.struct_count + sid
        old = self.struct_present[flat_st]
        if old != flag:
            if self._journal.mark_depth > 0:
                self._journal.record_scalar(
                    self.tags.lane_struct_present, flat_st, old, 0
                )
            self.struct_present[flat_st] = flag
            self.dirty_rows.add(row)
            self.invalidate_json(row, self.structs[sid].key)

    def write_cell_raw(
        self,
        row: int,
        slot_id: int,
        num: int,
        den: int,
        spill_val: ColdValue | MissingType,
        *,
        mark_struct: bool = True,
    ) -> None:
        """向 (row, slot_id) 写入编码后的 (num, den, spill) 并登记日志与变更流"""
        tags = self.tags
        journal = self._journal
        if mark_struct:
            sid = self.col_to_struct[slot_id]
            if sid >= 0:
                flat_st = row * self.struct_count + sid
                self._set_struct_present(row, sid, 1)
                if flat_st in self.struct_raw:
                    old_raw = self.struct_raw.pop(flat_st)
                    if journal.mark_depth > 0:
                        journal.record_object(
                            tags.obj_struct_raw, flat_st, 0, old_raw
                        )
        flat = row * self.stride + slot_id
        old_num = self.cells[flat]
        old_den = self.dens[flat]
        old_present = self.col_present[flat]
        if journal.mark_depth > 0:
            if old_num != num or old_den != den:
                journal.record_scalar(tags.lane_cell, flat, old_num, old_den)
            if old_present != 1:
                journal.record_scalar(
                    tags.lane_col_present, flat, old_present, 0
                )
        self.cells[flat] = num
        self.dens[flat] = den
        self.col_present[flat] = 1
        old_spill = self.spill.get(flat, MISSING)
        if isinstance(spill_val, MissingType):
            if not isinstance(old_spill, MissingType):
                if journal.mark_depth > 0:
                    journal.record_object(tags.obj_spill, flat, 0, old_spill)
                del self.spill[flat]
        else:
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
            self.spill[flat] = spill_val
        journal.record_change(tags.scope_code, row, slot_id)
        self.dirty_rows.add(row)
        self.invalidate_json(row, self.cols[slot_id].table)

    def _check_slot(self, slot_id: int) -> None:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")

    def has_col(self, row: int, slot_id: int) -> bool:
        self._check_slot(slot_id)
        return bool(self.col_present[row * self.stride + slot_id])

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        self._check_slot(slot_id)
        flat = row * self.stride + slot_id
        if not self.col_present[flat]:
            return self.col_defaults[slot_id]
        return _decode_cell(
            self.cols[slot_id].spec.kind,
            self.cells[flat],
            self.dens[flat],
            flat,
            self.spill,
            self._interner,
        )

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        self._check_slot(slot_id)
        num, den, spill = _encode_cell(
            self.cols[slot_id].spec.kind, value, self._interner
        )
        self.write_cell_raw(row, slot_id, num, den, spill)

    def set_col_rat(self, row: int, slot_id: int, num: int, den: int) -> None:
        self._check_slot(slot_id)
        if self.cols[slot_id].spec.kind is not ColumnKind.NUM:
            raise TypeError("set_col_rat requires a NUM column")
        c_num, c_den, spill = encode_rat_cell(num, den)
        self.write_cell_raw(row, slot_id, c_num, c_den, spill)

    def delete_col(self, row: int, slot_id: int) -> None:
        self._check_slot(slot_id)
        flat = row * self.stride + slot_id
        old_present = self.col_present[flat]
        old_num = self.cells[flat]
        old_den = self.dens[flat]
        old_spill = self.spill.get(flat, MISSING)
        if (
            not old_present
            and old_num == 0
            and old_den == 0
            and isinstance(old_spill, MissingType)
        ):
            return
        tags = self.tags
        journal = self._journal
        if journal.mark_depth > 0:
            if old_num != 0 or old_den != 0:
                journal.record_scalar(tags.lane_cell, flat, old_num, old_den)
            if old_present:
                journal.record_scalar(
                    tags.lane_col_present, flat, old_present, 0
                )
            if not isinstance(old_spill, MissingType):
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
        self.cells[flat] = self.dens[flat] = self.col_present[flat] = 0
        self.spill.pop(flat, None)
        journal.record_change(tags.scope_code, row, slot_id)
        self.dirty_rows.add(row)
        self.invalidate_json(row, self.cols[slot_id].table)

    def _write_cold_slot(
        self,
        slots: list[ColdValue | MissingType],
        flat: int,
        row: int,
        obj_tag: int,
        change_slot: int,
        value: ColdValue | MissingType,
    ) -> None:
        old = slots[flat]
        if self._journal.mark_depth > 0:
            self._journal.record_object(obj_tag, flat, 0, old)
        slots[flat] = value
        self.dirty_rows.add(row)
        self._journal.record_change(self.tags.scope_code, row, change_slot)

    def get_family(self, row: int, key: str) -> ColdValue:
        fid = self.layout.family_index[key]
        val = self.families[row * self.fam_count + fid]
        return self.fam_defaults[fid] if isinstance(val, MissingType) else val

    def set_family(self, row: int, key: str, value: object) -> None:
        fid = self.layout.family_index[key]
        self._write_cold_slot(
            self.families,
            row * self.fam_count + fid,
            row,
            self.tags.obj_family,
            self.stride + fid,
            freeze_cold(value),
        )

    def get_bag(self, row: int, key: str) -> ColdValue:
        bid = self.layout.bag_index[key]
        val = self.bags[row * self.bag_count + bid]
        return self.bag_defaults[bid] if isinstance(val, MissingType) else val

    def set_bag(self, row: int, key: str, value: object) -> None:
        bid = self.layout.bag_index[key]
        self._write_cold_slot(
            self.bags,
            row * self.bag_count + bid,
            row,
            self.tags.obj_bag,
            self.stride + self.fam_count + bid,
            freeze_cold(value),
        )

    def has_table(self, row: int, key: str) -> bool:
        entry = self.table_slots.get(key)
        if entry is not None:
            kind, idx = entry
            if kind == TBL_SCALAR:
                return bool(self.col_present[row * self.stride + idx])
            if kind == TBL_STRUCT:
                return bool(self.struct_present[row * self.struct_count + idx])
            slots = self.families if kind == TBL_FAMILY else self.bags
            stride = self.fam_count if kind == TBL_FAMILY else self.bag_count
            return not isinstance(slots[row * stride + idx], MissingType)
        extras = self.extras[row]
        return extras is not None and key in extras

    def get_table(self, row: int, key: str) -> ColdValue:
        entry = self.table_slots.get(key)
        if entry is not None:
            kind, idx = entry
            if kind == TBL_SCALAR:
                return self.get_col(row, idx)
            if kind == TBL_STRUCT:
                return _world_structs.get_struct_view(self, row, idx)
            if kind == TBL_FAMILY:
                return self.get_family(row, key)
            return self.get_bag(row, key)
        extras = self.extras[row]
        return None if extras is None else extras.get(key, None)

    def get_stored_table(self, row: int, key: str) -> JSON:
        """读取显式存储的表值（不回退 Schema 默认值，缺失返回 None）"""
        entry = self.table_slots.get(key)
        if entry is not None:
            kind, idx = entry
            if kind == TBL_STRUCT:
                if not self.struct_present[row * self.struct_count + idx]:
                    return None
                row_cache = self.json_cache.get(row)
                if row_cache is not None and key in row_cache:
                    return row_cache[key]
                return _world_structs.get_struct_view(self, row, idx)
            if kind == TBL_SCALAR:
                flat = row * self.stride + idx
                if not self.col_present[flat]:
                    return None
                return _decode_cell(
                    self.cols[idx].spec.kind,
                    self.cells[flat],
                    self.dens[flat],
                    flat,
                    self.spill,
                    self._interner,
                )
            if kind == TBL_FAMILY:
                val = self.families[row * self.fam_count + idx]
            else:
                val = self.bags[row * self.bag_count + idx]
            return None if isinstance(val, MissingType) else val
        extras = self.extras[row]
        return None if extras is None else extras.get(key, None)

    def set_table(self, row: int, key: str, value: object) -> None:
        fixed_key = _frozen_key(key)
        entry = self.table_slots.get(fixed_key)
        if entry is not None:
            kind, idx = entry
            if kind == TBL_SCALAR:
                self.set_col(row, idx, value)
            elif kind == TBL_STRUCT:
                _world_structs.set_struct_table(self, row, idx, value)
            elif kind == TBL_FAMILY:
                self.set_family(row, fixed_key, value)
            else:
                self.set_bag(row, fixed_key, value)
            return
        frozen_val = freeze_cold(value)
        extras = self.extras[row]
        old = MISSING if extras is None else extras.get(fixed_key, MISSING)
        if self._journal.mark_depth > 0:
            self._journal.record_object(
                self.tags.obj_extra, row, fixed_key, old
            )
        if extras is None:
            extras = self.extras[row] = {}
        extras[fixed_key] = frozen_val
        self.mark_unindexed_dirty(row, fixed_key)
        self._journal.record_change(self.tags.scope_code, row, -1)

    def delete_table(self, row: int, key: str) -> None:
        fixed_key = _frozen_key(key)
        entry = self.table_slots.get(fixed_key)
        if entry is not None:
            kind, idx = entry
            if kind == TBL_SCALAR:
                self.delete_col(row, idx)
            elif kind == TBL_STRUCT:
                _world_structs.delete_struct_table(self, row, idx)
            else:
                is_fam = kind == TBL_FAMILY
                slots = self.families if is_fam else self.bags
                stride = self.fam_count if is_fam else self.bag_count
                flat = row * stride + idx
                if not isinstance(slots[flat], MissingType):
                    self._write_cold_slot(
                        slots,
                        flat,
                        row,
                        self.tags.obj_family if is_fam else self.tags.obj_bag,
                        self.stride + (idx if is_fam else self.fam_count + idx),
                        MISSING,
                    )
            return
        extras = self.extras[row]
        if extras is not None and fixed_key in extras:
            old = extras.pop(fixed_key)
            if not extras:
                self.extras[row] = None
            if self._journal.mark_depth > 0:
                self._journal.record_object(
                    self.tags.obj_extra, row, fixed_key, old
                )
            self.mark_unindexed_dirty(row, fixed_key)
            self._journal.record_change(self.tags.scope_code, row, -1)
