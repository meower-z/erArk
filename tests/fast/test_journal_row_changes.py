import weakref

from Script.Kernel import journal, schema
from Script.Kernel.world import World
from tests.fast.base import FastTestCase


class JournalRowChangesTest(FastTestCase):
    def test_independent_subscribers_follow_writes_and_undo(self) -> None:
        reg = schema.Schema()
        reg.declare_scalar("test", "character", schema.Int(0))
        world = World(reg)
        row = world.add_character("a")
        other = world.add_character("b")
        log = world.journal
        first = log.watch_row(row)
        second = log.watch_row(row)
        slot = world.layout.character.column_index[("test", None)]
        column = (journal.SCOPE_CHARACTER, slot)
        world.set_col(other, slot, 1)
        self.assertEqual(first.take(), set())
        with world.speculate():
            world.set_col(row, slot, 2)
            world.set_col(row, slot, 3)
            self.assertEqual(first.take(), {column})
            self.assertEqual(first.take(), set())
            log.drain_feed()
            self.assertEqual(second.take(), {column})
            late = log.watch_row(row)
            with world.speculate():
                world.set_col(row, slot, 4)
                self.assertEqual(first.take(), {column})
            self.assertEqual(first.take(), {column})
            self.assertEqual(world.get_col(row, slot), 3)
            self.assertEqual(late.take(), {column})
        self.assertEqual(world.get_col(row, slot), 0)
        self.assertEqual(first.take(), {column})
        self.assertEqual(late.take(), {column})
        world.remove_character("a")
        self.assertEqual(world.add_character("c"), row)
        self.assertEqual(first.take(), {(journal.SCOPE_ROSTER, 0)})
        reference = weakref.ref(first)
        del first
        self.assertIsNone(reference())

    def test_global_writes_and_undo_skip_character_zero(self) -> None:
        reg = schema.Schema()
        reg.declare_scalar("test", "global", schema.Int(0))
        world = World(reg)
        row = world.add_character("a")
        self.assertEqual(row, 0)
        changes = world.journal.watch_row(row)
        with world.speculate():
            world.set_clock(5)
            world.set_sub(2)
            world.set_global_col(0, 42)
            self.assertFalse(changes.take())
            world.journal.drain_feed()
        self.assertFalse(changes.take())

    def test_last_subscriber_releases_row(self) -> None:
        log = journal.Journal()
        first = log.watch_row(0)
        second = log.watch_row(0)
        del first
        log.record_change(journal.SCOPE_ACTION, 0, 0)
        self.assertEqual(second.take(), {(journal.SCOPE_ACTION, 0)})
        del second
        self.assertFalse(log._row_watchers)
