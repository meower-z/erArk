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
