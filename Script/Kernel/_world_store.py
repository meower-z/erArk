"""
内核单作用域列式存储（_ScopeStore）
===================================
维护 character 或 global 作用域的连续 array('q') 列缓冲、存在位图、
溢出表、族表、兜底表与扩展键槽位，并配合事务日志完成读写、行回收与复原。
"""

from __future__ import annotations

from array import array
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from Script.Kernel import _world_structs
from Script.Kernel._world_encoding import (
    COL_ABSENT,
    COL_INLINE,
    EnumInterner,
    _decode_cell,
    _encode_cell,
    _ScopeTags,
    _StructMeta,
)
from Script.Kernel.journal import MISSING, Journal, MissingType
from Script.Kernel.schema import (
    ColumnKind,
    ColumnSlot,
    Schema,
    ScopeLayout,
    TableSpec,
)
from Script.Kernel.state import _frozen_key
from Script.Kernel.world_views import ColdValue, freeze_cold


class _ScopeStore:
    """单作用域（character 或 global）的统一列式存储与日志读写内核"""

    __slots__ = (
        "tags",
        "layout",
        "cols",
        "stride",
        "col_defaults",
        "integer_cols",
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
        "derived_tables",
        "cells",
        "col_present",
        "struct_columns",
        "buffer_epoch",
        "struct_present",
        "spill",
        "struct_extras",
        "struct_raw",
        "families",
        "bags",
        "extras",
        "dirty_rows",
        "dirty_unindexed_by_row",
        "table_revs",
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
        integers = (ColumnKind.INT, ColumnKind.TIME, ColumnKind.NUM)
        self.integer_cols = tuple(
            slot.spec.kind in integers for slot in self.cols
        )
        self.col_defaults: tuple[ColdValue, ...] = tuple(
            freeze_cold(
                schema.table(slot.table).default
                if slot.field is None
                else slot.spec.default
            )
            for slot in self.cols
        )
        spec_list = sorted(specs, key=lambda item: item.key)
        metas: list[_StructMeta] = []
        s_idx: dict[str, int] = {}
        c2s = [-1] * self.stride
        for spec in spec_list:
            if spec.shape != "struct":
                continue
            sid = len(metas)
            s_idx[spec.key] = sid
            pairs = tuple(
                (fname, scope_layout.column_index[(spec.key, fname)])
                for fname in sorted(spec.fields)
            )
            for _, slot_id in pairs:
                c2s[slot_id] = sid
            metas.append(
                _StructMeta(
                    sid,
                    spec.key,
                    pairs,
                    MappingProxyType(dict(pairs)),
                    freeze_cold(spec.default),
                    spec.derived,
                )
            )
        self.structs: tuple[_StructMeta, ...] = tuple(metas)
        self.struct_index: Mapping[str, int] = MappingProxyType(s_idx)
        self.struct_count: int = len(metas)
        self.col_to_struct: tuple[int, ...] = tuple(c2s)
        self.derived_tables: frozenset[str] = frozenset(
            spec.key for spec in spec_list if spec.derived
        )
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
        self.scalar_tables: Mapping[str, int] = MappingProxyType(
            {slot.table: slot.id for slot in self.cols if slot.field is None}
        )
        self.cells: array[int] = array("q", [0] * (capacity * self.stride))
        self.col_present: bytearray = bytearray(capacity * self.stride)
        self.struct_columns: dict[int, tuple[int, set[int]]] = {}
        self.buffer_epoch = 0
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
        self.table_revs: dict[str, int] = {}

    def bump_table_rev(self, table: str) -> None:
        """递增指定表名的单调写计数"""
        self.table_revs[table] = self.table_revs.get(table, 0) + 1

    def bump_object_undo_rev(self, op_tag: int, index: int) -> bool:
        """对象撤销若命中本作用域的溢出/族/兜底槽，则递增对应表写计数并返回 True"""
        tags = self.tags
        if op_tag == tags.obj_spill:
            self.bump_table_rev(self.cols[index % self.stride].table)
            return True
        if op_tag == tags.obj_family:
            self.bump_table_rev(self.fams[index % self.fam_count].table)
            return True
        if op_tag == tags.obj_bag:
            self.bump_table_rev(self.bags_meta[index % self.bag_count].table)
            return True
        return False

    def mark_unindexed_dirty(self, row: int, table: str) -> None:
        """记录指定行触达的非索引表名（扩展表或结构体扩展/原始值/删除）"""
        self.dirty_rows.add(row)
        self.dirty_unindexed_by_row.setdefault(row, set()).add(table)
        self.bump_table_rev(table)

    def grow(self, delta: int) -> None:
        """按 delta 行扩展连续列缓冲与冷槽列表（遇 BufferError 原子回滚）"""
        buffers = (
            (self.cells, len(self.cells)),
            (self.col_present, len(self.col_present)),
            (self.struct_present, len(self.struct_present)),
        )
        try:
            if self.stride:
                self.cells.extend(array("q", [0] * (delta * self.stride)))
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
            if self._journal.recording:
                self._journal.record_scalar(
                    self.tags.lane_struct_present, flat_st, old, 0
                )
            self.struct_present[flat_st] = flag
            self.dirty_rows.add(row)
            self.bump_table_rev(self.structs[sid].key)

    def set_presence(self, flat: int, present: int) -> None:
        changed = bool(self.col_present[flat]) != bool(present)
        self.col_present[flat] = present
        if changed:
            row, slot = divmod(flat, self.stride)
            sid = self.col_to_struct[slot]
            if sid >= 0:
                slots = _world_structs.present_columns(self, row, sid)
                if present:
                    slots.add(slot)
                else:
                    slots.discard(slot)

    def write_cell_raw(
        self,
        row: int,
        slot_id: int,
        cell: int,
        present: int,
        spill_val: ColdValue | MissingType,
        *,
        mark_struct: bool = True,
    ) -> None:
        """向 (row, slot_id) 写入编码后的 (cell, present, spill) 并登记日志与变更流"""
        tags = self.tags
        journal = self._journal
        if mark_struct:
            sid = self.col_to_struct[slot_id]
            if sid >= 0:
                flat_st = row * self.struct_count + sid
                self._set_struct_present(row, sid, 1)
                if flat_st in self.struct_raw:
                    old_raw = self.struct_raw.pop(flat_st)
                    if journal.recording:
                        journal.record_object(
                            tags.obj_struct_raw, flat_st, 0, old_raw
                        )
        flat = row * self.stride + slot_id
        old_cell = self.cells[flat]
        old_present = self.col_present[flat]
        if journal.recording and (old_cell != cell or old_present != present):
            journal.record_scalar(tags.lane_cell, flat, old_cell, old_present)
        self.cells[flat] = cell
        self.set_presence(flat, present)
        old_spill = self.spill.get(flat, MISSING)
        if isinstance(spill_val, MissingType):
            if not isinstance(old_spill, MissingType):
                if journal.recording:
                    journal.record_object(tags.obj_spill, flat, 0, old_spill)
                del self.spill[flat]
        else:
            if journal.recording:
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
            self.spill[flat] = spill_val
        journal.record_change(tags.scope_code, row, slot_id)
        self.dirty_rows.add(row)
        self.bump_table_rev(self.cols[slot_id].table)

    def _check_slot(self, slot_id: int) -> None:
        if slot_id < 0 or slot_id >= self.stride:
            raise IndexError(f"column slot {slot_id} out of range")

    def has_col(self, row: int, slot_id: int) -> bool:
        self._check_slot(slot_id)
        return bool(self.col_present[row * self.stride + slot_id])

    def get_col(self, row: int, slot_id: int) -> ColdValue:
        self._check_slot(slot_id)
        flat = row * self.stride + slot_id
        present = self.col_present[flat]
        if present == COL_ABSENT:
            return self.col_defaults[slot_id]
        if present == COL_INLINE and self.integer_cols[slot_id]:
            return self.cells[flat]
        return _decode_cell(
            self.cols[slot_id].spec.kind,
            self.cells[flat],
            present,
            flat,
            self.spill,
            self._interner,
        )

    def set_col(self, row: int, slot_id: int, value: object) -> None:
        self._check_slot(slot_id)
        cell, present, spill = _encode_cell(
            self.cols[slot_id].spec.kind, value, self._interner
        )
        self.write_cell_raw(row, slot_id, cell, present, spill)

    def delete_col(self, row: int, slot_id: int) -> None:
        self._check_slot(slot_id)
        flat = row * self.stride + slot_id
        old_present = self.col_present[flat]
        old_cell = self.cells[flat]
        old_spill = self.spill.get(flat, MISSING)
        if (
            old_present == COL_ABSENT
            and old_cell == 0
            and isinstance(old_spill, MissingType)
        ):
            return
        tags = self.tags
        journal = self._journal
        if journal.recording:
            if old_cell != 0 or old_present != COL_ABSENT:
                journal.record_scalar(
                    tags.lane_cell, flat, old_cell, old_present
                )
            if not isinstance(old_spill, MissingType):
                journal.record_object(tags.obj_spill, flat, 0, old_spill)
        self.cells[flat] = 0
        self.set_presence(flat, COL_ABSENT)
        self.spill.pop(flat, None)
        journal.record_change(tags.scope_code, row, slot_id)
        self.dirty_rows.add(row)
        self.bump_table_rev(self.cols[slot_id].table)

    def _write_cold_slot(
        self,
        slots: list[ColdValue | MissingType],
        flat: int,
        row: int,
        obj_tag: int,
        change_slot: int,
        value: ColdValue | MissingType,
        table: str,
    ) -> None:
        old = slots[flat]
        if self._journal.recording:
            self._journal.record_object(obj_tag, flat, 0, old)
        slots[flat] = value
        self.dirty_rows.add(row)
        self.bump_table_rev(table)
        self._journal.record_change(self.tags.scope_code, row, change_slot)

    def get_family(self, row: int, key: str) -> ColdValue:
        fid = self.layout.family_index[key]
        val = self.families[row * self.fam_count + fid]
        return self.fam_defaults[fid] if isinstance(val, MissingType) else val

    def set_family(self, row: int, key: str, value: object) -> None:
        self.set_family_at(row, self.layout.family_index[key], value)

    def set_family_at(self, row: int, fid: int, value: object) -> None:
        self._write_cold_slot(
            self.families,
            row * self.fam_count + fid,
            row,
            self.tags.obj_family,
            self.stride + fid,
            freeze_cold(value),
            self.fams[fid].table,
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
            key,
        )

    def has_table(self, row: int, key: str) -> bool:
        if (slot_id := self.scalar_tables.get(key)) is not None:
            return bool(self.col_present[row * self.stride + slot_id])
        if (sid := self.struct_index.get(key)) is not None:
            return bool(self.struct_present[row * self.struct_count + sid])
        if (fid := self.layout.family_index.get(key)) is not None:
            return not isinstance(
                self.families[row * self.fam_count + fid], MissingType
            )
        if (bid := self.layout.bag_index.get(key)) is not None:
            return not isinstance(
                self.bags[row * self.bag_count + bid], MissingType
            )
        extras = self.extras[row]
        return extras is not None and key in extras

    def get_table(self, row: int, key: str) -> ColdValue:
        if (slot_id := self.scalar_tables.get(key)) is not None:
            return self.get_col(row, slot_id)
        if (sid := self.struct_index.get(key)) is not None:
            return _world_structs.get_struct_view(self, row, sid)
        if key in self.layout.family_index:
            return self.get_family(row, key)
        if key in self.layout.bag_index:
            return self.get_bag(row, key)
        extras = self.extras[row]
        return None if extras is None else extras.get(key, None)

    def set_table(self, row: int, key: str, value: object) -> None:
        fixed_key = _frozen_key(key)
        if (slot_id := self.scalar_tables.get(fixed_key)) is not None:
            self.set_col(row, slot_id, value)
            return
        if (sid := self.struct_index.get(fixed_key)) is not None:
            _world_structs.set_struct_table(self, row, sid, value)
            return
        if fixed_key in self.layout.family_index:
            self.set_family(row, fixed_key, value)
            return
        if fixed_key in self.layout.bag_index:
            self.set_bag(row, fixed_key, value)
            return
        frozen_val = freeze_cold(value)
        extras = self.extras[row]
        old = MISSING if extras is None else extras.get(fixed_key, MISSING)
        if self._journal.recording:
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
        if (slot_id := self.scalar_tables.get(fixed_key)) is not None:
            self.delete_col(row, slot_id)
            return
        if (sid := self.struct_index.get(fixed_key)) is not None:
            _world_structs.delete_struct_table(self, row, sid)
            return
        if (fid := self.layout.family_index.get(fixed_key)) is not None:
            flat = row * self.fam_count + fid
            if not isinstance(self.families[flat], MissingType):
                self._write_cold_slot(
                    self.families,
                    flat,
                    row,
                    self.tags.obj_family,
                    self.stride + fid,
                    MISSING,
                    fixed_key,
                )
            return
        if (bid := self.layout.bag_index.get(fixed_key)) is not None:
            flat = row * self.bag_count + bid
            if not isinstance(self.bags[flat], MissingType):
                self._write_cold_slot(
                    self.bags,
                    flat,
                    row,
                    self.tags.obj_bag,
                    self.stride + self.fam_count + bid,
                    MISSING,
                    fixed_key,
                )
            return
        extras = self.extras[row]
        if extras is not None and fixed_key in extras:
            old = extras.pop(fixed_key)
            if not extras:
                self.extras[row] = None
            if self._journal.recording:
                self._journal.record_object(
                    self.tags.obj_extra, row, fixed_key, old
                )
            self.mark_unindexed_dirty(row, fixed_key)
            self._journal.record_change(self.tags.scope_code, row, -1)
