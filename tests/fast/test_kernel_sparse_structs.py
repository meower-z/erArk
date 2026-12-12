from typing import Any

from Script.Kernel import journal, schema
from Script.Kernel.state import frozen_data
from Script.Kernel.world import World
from tests.fast.base import FastTestCase


class _ColumnReads(bytearray):
    def __getitem__(self, key: Any) -> Any:
        self.reads.append(key)
        return super().__getitem__(key)

    reads: list[int]


def _world(unused: int = 0) -> World:
    reg = schema.Schema()
    fields = {f"padding{i}": schema.Int(0) for i in range(unused)}
    fields.update({"a": schema.Int(7), "y": schema.Int(0), "z": schema.Int(0)})
    reg.declare_struct("c", "character", fields, sparse=True)
    reg.declare_struct("g", "global", fields, sparse=True)
    world = World(reg)
    world.add_character("0")
    return world


class SparseStructTest(FastTestCase):
    def test_empty_columns_do_not_add_work(self) -> None:
        for width in (21, 84, 4096):
            w = _world(width - 3)
            store = w._char_store
            reads = _ColumnReads(store.col_present)
            reads.reads = []
            store.col_present = reads
            w.set_table("0", "c", {"z": None, "x": 9, "a": 7})
            with w.vm_buffer_export():
                snapshot = w.get_table("0", "c")
            w.set_table("0", "c", {"y": 4, "z": None})
            self.assertEqual(
                w.get_table("0", "c"), frozen_data({"y": 4, "z": None})
            )
            w.set_table("0", "c", 1)
            w.set_struct_field("0", "c", "z", 2)
            self.assertFalse(w._struct_is_empty("0", "c"))
            w.delete_table("0", "c")
            self.assertFalse(w.has_table("0", "c"))
            self.assertEqual(snapshot, frozen_data({"a": 7, "z": None, "x": 9}))
            self.assertEqual(set(reads.reads), {0, width - 2, width - 1})

    def test_only_stored_empty_mapping_is_empty(self) -> None:
        w = _world()
        for who, key in (("0", "c"), (None, "g")):
            self.assertFalse(w._struct_is_empty(who, key))
            w.set_table(who, key, 0)
            self.assertFalse(w._struct_is_empty(who, key))
            w.set_table(who, key, {"a": 7, "extra": None})
            self.assertFalse(w._struct_is_empty(who, key))
            with w.speculate():
                w.delete_struct_field(who, key, "a")
                self.assertFalse(w._struct_is_empty(who, key))
                w.delete_struct_field(who, key, "extra")
                self.assertTrue(w._struct_is_empty(who, key))
            w.delete_struct_field(who, key, "extra")
            self.assertFalse(w._struct_is_empty(who, key))
            w.delete_struct_field(who, key, "a")
            self.assertTrue(w._struct_is_empty(who, key))

    def test_replacement_preserves_change_order_and_rollback(self) -> None:
        w = _world()
        w.set_table("0", "c", {"y": 3, "a": 7, "extra": 1})
        w.set_table(None, "g", {"z": None})
        before = w.snapshot()
        w.journal.clear()
        with w.speculate():
            w.set_table("0", "c", {"z": 2, "a": 1})
            self.assertEqual(
                w.journal.peek_feed(),
                tuple(
                    (journal.SCOPE_CHARACTER, 0, col) for col in (0, 2, 1, -1)
                ),
            )
            with w.transaction():
                w.delete_global_col(2)
                w.set_global_col(1, 8)
                w.remove_character("0")
                w.add_character("1")
                w.set_table("1", "c", {"y": 4})
                self.assertEqual(w.get_table("1", "c"), frozen_data({"y": 4}))
            self.assertEqual(w.get_table(None, "g"), frozen_data({"y": 8}))
        self.assertEqual(w.snapshot(), before)
        self.assertEqual(
            w.get_table("0", "c"), before.characters["0"].data["c"]
        )

    def test_writable_export_updates_both_scopes(self) -> None:
        w = _world()
        w.set_struct_field("0", "c", "a", 5)
        with w.lock_buffers(), w.vm_buffer_export(writable=True) as buf:
            buf.char_cells[0] = buf.char_col_present[0] = 0
            buf.char_cells[2] = 13
            buf.char_col_present[2] = 1
            self.assertEqual(w.get_table("0", "c"), frozen_data({"z": 13}))
            buf.char_cells[1] = 11
            buf.char_col_present[1] = 1
            buf.global_cells[1] = 16
            buf.global_col_present[1] = buf.global_struct_present[0] = 1
        self.assertEqual(w.get_table("0", "c"), frozen_data({"y": 11, "z": 13}))
        self.assertEqual(w.get_table(None, "g"), frozen_data({"y": 16}))
        w.set_table("0", "c", {})
        w.delete_table(None, "g")
        self.assertFalse(w.has_col(0, 2))
        self.assertFalse(w.has_global_col(1))
