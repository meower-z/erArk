from copy import deepcopy
from unittest import mock

from Script.Kernel import core, schema, world_views
from Script.Modules.domains import _store, abilities, activity, flags, needs
from tests import chara_abilities
from tests.fast.base import FastTestCase


def world_with_character(reg: schema.Schema) -> core.World:
    w = core.World(reg)
    w.add_character("1", core.Action("1", core.idle.name, None, 0, 1))
    return w


class BoundDomainFieldsTest(FastTestCase):
    def test_positions_follow_layout_and_live_values(self) -> None:
        registry = schema.Schema()
        registry.declare_scalar(
            needs.KEYS["hit_max"], "character", schema.Int(17)
        )
        registry.declare_family(abilities.TALENT, "character", schema.Int(0))
        first = world_with_character(registry)
        first.set_family_entry("1", abilities.TALENT, "7", 31)
        held = abilities.talent(1, first)
        self.assertEqual(needs.get(1, "hit_max", first), 0)
        self.assertEqual(first.get_table("1", needs.KEYS["hit_max"]), 17)
        self.assertEqual(held[7], 31)

        registry.declare_scalar("a", "character", schema.Int(23))
        registry.declare_family("b", "character", schema.Int(0))
        second = world_with_character(registry)
        second.set_table("1", needs.KEYS["hit_max"], 42)
        second.set_family_entry("1", "b", "7", 88)
        second.set_family_entry("1", abilities.TALENT, "7", 65)
        self.assertEqual(needs.get(1, "hit_max", second), 42)
        self.assertEqual(abilities.talent(1, second)[7], 65)
        first.set_table("1", needs.KEYS["hit_max"], 2**75)
        first.set_family_entry("1", abilities.TALENT, "7", 51)
        self.assertEqual(needs.get(1, "hit_max", first), 2**75)
        self.assertEqual(held[7], 51)
        self.assertIsNone(_store.stored_value("1", "a", second))
        self.assertEqual(second.get_table("1", "a"), 23)

    def test_held_table_follows_row_reuse_rollback_and_reset(self) -> None:
        w = world_with_character(schema.default_schema())
        core.reset_world(w)
        held = abilities.talent(1)
        with w.transaction():
            needs.set(1, hit_max=80)
            flags.set(1, sleep=True)
            activity.update_behavior(1, duration=6)
            held[7] = 4
        self.assertEqual(deepcopy(held)[7], 4)
        old = w.to_game_state()
        with w.speculate():
            _store.park_character(w, "1")
            _store.unpark_character(w, "2")
            abilities.talent(2)[7] = 99
            needs.set(2, hit_max=77)
            self.assertEqual(held[7], 4)
            self.assertEqual(needs.get(1, "hit_max"), 80)
            held[7] = 15
            needs.add(1, "hit_max", 3)
            flags.set(1, sleep=False)
            _store.unpark_character(w, "1")
            self.assertEqual(held[7], 15)
            self.assertEqual(abilities.talent(2)[7], 99)
            self.assertEqual(needs.get(1, "hit_max"), 83)
            self.assertIs(flags.get(1, "sleep"), False)
            self.assertEqual(abilities.talent(1, old)[7], 4)
            self.assertEqual(needs.get(1, "hit_max", old), 80)
        self.assertEqual(held[7], 4)
        self.assertIs(flags.get(1, "sleep"), True)
        self.assertEqual(activity.duration(1), 6)
        core.reset_world(world_with_character(schema.default_schema()))
        self.assertEqual(held.copy(), {})
        self.assertEqual(needs.get(1, "hit_max"), 0)
        self.assertEqual(activity.duration(1), 0)

    def test_ability_writes_use_the_scoped_transaction(self) -> None:
        core.reset_world(world_with_character(schema.default_schema()))
        held = abilities.talent(1)
        with self.assertRaises(RuntimeError):
            held[7] = 4
        with mock.patch.dict(vars(_store)):
            chara_abilities.auto_commit_outside_step()
            held[7] = 4
            self.assertEqual(held[7], 4)
            del held[7]
            self.assertNotIn(7, held)
        with self.assertRaises(RuntimeError):
            held[7] = 8

    def test_tracking_guard_staleness_and_noop_writes(self) -> None:
        w = world_with_character(schema.default_schema())
        core.reset_world(w)
        table = abilities.talent(1)
        with w.transaction():
            table[2] = 4
            needs.set(1, hit_max=56)
            before = w.table_revisions(
                (needs.KEYS["hit_max"], abilities.TALENT)
            )
            needs.set(1, hit_max=56)
            table[2] = 4
            self.assertEqual(
                before,
                w.table_revisions((needs.KEYS["hit_max"], abilities.TALENT)),
            )
            reads: set[world_views.Slot] = set()
            view = w.read_only_view(reads=reads)
            with mock.patch.object(core, "world_read_view", return_value=view):
                self.assertEqual(table[2], 4)
                self.assertEqual(needs.get(1, "hit_max"), 56)
                self.assertEqual(activity.duration(1), 0)
            self.assertIn(("c", "1", abilities.TALENT), reads)
            self.assertIn(("c", "1", needs.KEYS["hit_max"]), reads)
            self.assertIn(("cf", "1", activity.BEHAVIOR, "duration"), reads)
            with w.read_only_guard():
                with self.assertRaises(core.ReadOnlyViolationError):
                    table[2] = 9
                with self.assertRaises(core.ReadOnlyViolationError):
                    needs.add(1, "hit_max", 2)
        with self.assertRaises(core.StaleViewError):
            needs.get(1, "hit_max", view)
        with self.assertRaises(core.StaleViewError):
            abilities.talent(1, view)[2]
