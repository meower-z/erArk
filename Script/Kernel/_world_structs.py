"""
内核列式世界结构体表读写与单作用域对象撤销辅助
==============================================
提供结构体表的字段级与整表级读写/删除原语（含非映射原始值与未声明字段的一致性维护），
以及单作用域（character 或 global）的对象撤销记录回滚应用器。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import TYPE_CHECKING

from Script.Kernel._world_encoding import _encode_cell
from Script.Kernel.journal import MISSING, MissingType
from Script.Kernel.state import (
    _frozen_key,
    frozen_data,
    is_persistent_map,
    same_map,
)
from Script.Kernel.world_views import ColdValue, freeze_cold

if TYPE_CHECKING:
    from Script.Kernel._world_store import _ScopeStore

_STRUCT_RAW = 2


def get_struct_field(
    store: _ScopeStore, row: int, table: str, field: str
) -> ColdValue:
    """读取结构体表的已声明字段或未声明扩展字段"""
    slot_id = store.layout.column_index.get((table, field))
    if slot_id is not None:
        return store.get_col(row, slot_id)
    sid = store.struct_index.get(table)
    if sid is not None:
        extras = store.struct_extras.get(row * store.struct_count + sid)
        if extras is not None and field in extras:
            return extras[field]
    raise KeyError((table, field))


def set_struct_field(
    store: _ScopeStore, row: int, table: str, field: str, value: object
) -> None:
    """写入结构体表的已声明或未声明字段，并清除旧的非映射原始值以保持映射视图一致"""
    slot_id = store.layout.column_index.get((table, field))
    if slot_id is not None:
        store.set_col(row, slot_id, value)
        return
    sid = store.struct_index.get(table)
    if sid is None:
        raise KeyError((table, field))
    fixed_field = _frozen_key(field)
    frozen_val = freeze_cold(value)
    journal = store._journal
    tags = store.tags
    store._set_struct_present(row, sid, 1)
    flat_st = row * store.struct_count + sid
    if flat_st in store.struct_raw:
        old_raw = store.struct_raw.pop(flat_st)
        if journal.mark_depth > 0:
            journal.record_object(tags.obj_struct_raw, flat_st, 0, old_raw)
    extras = store.struct_extras.get(flat_st)
    old = MISSING if extras is None else extras.get(fixed_field, MISSING)
    if journal.mark_depth > 0:
        journal.record_object(tags.obj_struct_extra, flat_st, fixed_field, old)
    if extras is None:
        extras = {}
        store.struct_extras[flat_st] = extras
    extras[fixed_field] = frozen_val
    store.mark_unindexed_dirty(row, store.structs[sid].key)
    journal.record_change(tags.scope_code, row, -1)


def delete_struct_field(
    store: _ScopeStore, row: int, table: str, field: str
) -> None:
    """删除结构体表的已声明字段或未声明扩展字段"""
    slot_id = store.layout.column_index.get((table, field))
    if slot_id is not None:
        store.delete_col(row, slot_id)
        return
    sid = store.struct_index.get(table)
    if sid is None:
        raise KeyError((table, field))
    fixed_field = _frozen_key(field)
    flat_st = row * store.struct_count + sid
    extras = store.struct_extras.get(flat_st)
    if extras is not None and fixed_field in extras:
        old = extras.pop(fixed_field)
        if not extras:
            del store.struct_extras[flat_st]
        if store._journal.mark_depth > 0:
            store._journal.record_object(
                store.tags.obj_struct_extra, flat_st, fixed_field, old
            )
        store.mark_unindexed_dirty(row, store.structs[sid].key)
        store._journal.record_change(store.tags.scope_code, row, -1)


def _same_cold(a: object, b: object) -> bool:
    if a is b:
        return True
    if isinstance(a, MissingType) or isinstance(b, MissingType):
        return False
    if is_persistent_map(a) and is_persistent_map(b):
        return same_map(a, b)
    if type(a) is not type(b):
        return False
    if isinstance(a, float) and isinstance(b, float):
        return a == b and math.copysign(1.0, a) == math.copysign(1.0, b)
    if isinstance(a, (int, str, bool, Fraction)):
        return bool(a == b)
    return False


def present_columns(store: _ScopeStore, row: int, sid: int) -> set[int]:
    flat_st = row * store.struct_count + sid
    epoch = store.buffer_epoch
    entry = store.struct_columns.get(flat_st)
    if entry is not None and entry[0] == epoch:
        return entry[1]
    slots: set[int] = set()
    if epoch:
        base = row * store.stride
        slots = {
            slot
            for _, slot in store.structs[sid].field_slots
            if store.col_present[base + slot]
        }
    writable_export_active = epoch % 2 == 1
    if not writable_export_active:
        store.struct_columns[flat_st] = (epoch, slots)
    return slots


def get_struct_view(store: _ScopeStore, row: int, sid: int) -> ColdValue:
    """构造结构体表在指定行的深不可变持久化映射视图"""
    flat_st = row * store.struct_count + sid
    meta = store.structs[sid]
    if not store.struct_present[flat_st]:
        return meta.default_frozen
    if flat_st in store.struct_raw:
        return store.struct_raw[flat_st]
    out: dict[str, ColdValue] = {}
    for slot_id in sorted(present_columns(store, row, sid)):
        fname = store.cols[slot_id].field
        assert fname is not None
        out[fname] = store.get_col(row, slot_id)
    extras = store.struct_extras.get(flat_st)
    if extras is not None:
        for k, v in extras.items():
            out[k] = v
    return frozen_data(out)


def set_struct_table(
    store: _ScopeStore, row: int, sid: int, value: object
) -> None:
    """整表覆写结构体表，先原子预编码再按变更字段增量同步列缓冲"""
    meta = store.structs[sid]
    flat_st = row * store.struct_count + sid
    tags = store.tags
    journal = store._journal
    if isinstance(value, Mapping):
        frozen_val = frozen_data(value)
        was_present = bool(store.struct_present[flat_st])
        had_raw = flat_st in store.struct_raw
        can_skip = was_present and not had_raw
        base = row * store.stride

        incoming_extras: dict[str, ColdValue] = {}
        encoded_cols: list[tuple[int, int, int, ColdValue | MissingType]] = []
        incoming: dict[int, ColdValue] = {}
        for sk, v in frozen_val.items():
            slot = meta.field_to_slot.get(sk)
            if slot is None:
                incoming_extras[sk] = v
            else:
                incoming[slot] = v
        for slot_id in sorted(incoming):
            flat = base + slot_id
            cell, present, spill = _encode_cell(
                store.cols[slot_id].spec.kind,
                incoming[slot_id],
                store._interner,
            )
            if (
                can_skip
                and store.col_present[flat] == present
                and store.cells[flat] == cell
                and _same_cold(store.spill.get(flat, MISSING), spill)
            ):
                continue
            encoded_cols.append((slot_id, cell, present, spill))
        delete_cols = sorted(present_columns(store, row, sid) - incoming.keys())

        store._set_struct_present(row, sid, 1)
        meta_changed = not was_present
        if had_raw:
            old_raw = store.struct_raw.pop(flat_st)
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_struct_raw, flat_st, 0, old_raw)
            meta_changed = True
        for slot_id, cell, present, spill in encoded_cols:
            store.write_cell_raw(
                row, slot_id, cell, present, spill, mark_struct=False
            )
        for slot_id in delete_cols:
            store.delete_col(row, slot_id)
        old_extras = store.struct_extras.get(flat_st)
        if old_extras is not None:
            for ek in tuple(old_extras):
                if ek not in incoming_extras:
                    old_v = old_extras.pop(ek)
                    if journal.mark_depth > 0:
                        journal.record_object(
                            tags.obj_struct_extra, flat_st, ek, old_v
                        )
                    meta_changed = True
            if not old_extras:
                store.struct_extras.pop(flat_st, None)
                old_extras = None
        for sk, frozen_v in incoming_extras.items():
            old_v = (
                MISSING if old_extras is None else old_extras.get(sk, MISSING)
            )
            if _same_cold(old_v, frozen_v):
                continue
            if journal.mark_depth > 0:
                journal.record_object(tags.obj_struct_extra, flat_st, sk, old_v)
            if old_extras is None:
                old_extras = {}
                store.struct_extras[flat_st] = old_extras
            old_extras[sk] = frozen_v
            meta_changed = True
        if meta_changed:
            store.mark_unindexed_dirty(row, meta.key)
            journal.record_change(tags.scope_code, row, -1)
    else:
        frozen_raw = freeze_cold(value)
        store._set_struct_present(row, sid, _STRUCT_RAW)
        for slot_id in sorted(present_columns(store, row, sid)):
            store.delete_col(row, slot_id)
        old_extras = store.struct_extras.pop(flat_st, None)
        if old_extras is not None and journal.mark_depth > 0:
            for ek, ev in old_extras.items():
                journal.record_object(tags.obj_struct_extra, flat_st, ek, ev)
        old_raw = store.struct_raw.get(flat_st, MISSING)
        if journal.mark_depth > 0:
            journal.record_object(tags.obj_struct_raw, flat_st, 0, old_raw)
        store.struct_raw[flat_st] = frozen_raw
        store.mark_unindexed_dirty(row, meta.key)
        journal.record_change(tags.scope_code, row, -1)


def delete_struct_table(store: _ScopeStore, row: int, sid: int) -> None:
    """删除整张结构体表并清除其已声明字段、未声明扩展字段与非映射原始值"""
    tags = store.tags
    journal = store._journal
    flat_st = row * store.struct_count + sid
    changed = bool(store.struct_present[flat_st])
    for col_id in sorted(present_columns(store, row, sid)):
        changed = True
        store.delete_col(row, col_id)
    old_extras = store.struct_extras.pop(flat_st, None)
    if old_extras is not None:
        changed = True
        if journal.mark_depth > 0:
            for ek, ev in old_extras.items():
                journal.record_object(tags.obj_struct_extra, flat_st, ek, ev)
    if flat_st in store.struct_raw:
        old_raw = store.struct_raw.pop(flat_st)
        changed = True
        if journal.mark_depth > 0:
            journal.record_object(tags.obj_struct_raw, flat_st, 0, old_raw)
    store._set_struct_present(row, sid, 0)
    if changed:
        store.mark_unindexed_dirty(row, store.structs[sid].key)
        journal.record_change(tags.scope_code, row, -1)


def apply_scope_object_undo(
    store: _ScopeStore, op_tag: int, index: int, aux: object, old_value: object
) -> bool:
    """若 op_tag 属于本作用域则恢复旧值并返回 True，否则返回 False"""
    tags = store.tags
    if op_tag == tags.obj_spill:
        if isinstance(old_value, MissingType):
            store.spill.pop(index, None)
        else:
            store.spill[index] = freeze_cold(old_value)
        row = index // store.stride
        store.dirty_rows.add(row)
        return True
    if op_tag == tags.obj_family:
        store.families[index] = (
            MISSING
            if isinstance(old_value, MissingType)
            else freeze_cold(old_value)
        )
        row = index // store.fam_count
        store.dirty_rows.add(row)
        return True
    if op_tag == tags.obj_bag:
        store.bags[index] = (
            MISSING
            if isinstance(old_value, MissingType)
            else freeze_cold(old_value)
        )
        row = index // store.bag_count
        store.dirty_rows.add(row)
        return True
    if op_tag == tags.obj_extra:
        assert isinstance(aux, str)
        extras = store.extras[index]
        if isinstance(old_value, MissingType):
            if extras is not None:
                extras.pop(aux, None)
                if not extras:
                    store.extras[index] = None
        else:
            if extras is None:
                extras = {}
                store.extras[index] = extras
            extras[aux] = freeze_cold(old_value)
        store.mark_unindexed_dirty(index, aux)
        return True
    if op_tag == tags.obj_struct_extra:
        assert isinstance(aux, str)
        extras = store.struct_extras.get(index)
        if isinstance(old_value, MissingType):
            if extras is not None:
                extras.pop(aux, None)
                if not extras:
                    del store.struct_extras[index]
        else:
            if extras is None:
                extras = {}
                store.struct_extras[index] = extras
            extras[aux] = freeze_cold(old_value)
        row, sid = divmod(index, store.struct_count)
        store.mark_unindexed_dirty(row, store.structs[sid].key)
        return True
    if op_tag == tags.obj_struct_raw:
        if isinstance(old_value, MissingType):
            store.struct_raw.pop(index, None)
        else:
            store.struct_raw[index] = freeze_cold(old_value)
        row, sid = divmod(index, store.struct_count)
        store.mark_unindexed_dirty(row, store.structs[sid].key)
        return True
    return False
