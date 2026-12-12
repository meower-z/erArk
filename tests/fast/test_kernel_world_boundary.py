from unittest.mock import patch

from Script.Kernel import core, schema
from Script.Modules.domains import _store, needs
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class WorldBoundaryTest(KernelTestCase):
    def test_schema_rebuild_keeps_pending_write(self) -> None:
        reg = schema.Schema()
        reg.declare_scalar("score", "character", schema.Int(0))
        with patch.object(core._world_rt, "_schema", reg):
            self.start(game(0, {"1": 0}))
            old = core.world()
            old.set_table("1", "score", 1)
            self.assertEqual(core.boundary_value("1", "score"), 1)
            old.set_table("1", "score", 2)
            reg.declare_scalar("added", "global", schema.Int(0))
            self.assertEqual(core.world().get_table("1", "score"), 2)
            self.assertEqual(core.state().characters["1"].data["score"], 2)
            with self.assertRaises(core.StaleViewError):
                old.set_table("1", "score", 3)

    def test_rolled_back_index_does_not_seed_later_snapshots(self) -> None:
        self.start(game(0, {"1": 0}))
        w = core.world()
        w.set_table(None, "count", 1)
        self.assertEqual(core.state().data["count"], 1)
        with w.speculate():
            w.set_index("lookup", "1")
            self.assertEqual(core.state().index["lookup"], "1")
        self.assertNotIn("lookup", core.state().index)
        with self.assertRaises(ValueError), w.transaction():
            w.set_index("lookup", "1")
            self.assertEqual(core.state().index["lookup"], "1")
            raise ValueError
        w.set_table(None, "count", 2)
        self.assertNotIn("lookup", core.live_state().index)
        self.assertNotIn("lookup", core.state().index)

    def test_rolled_back_index_is_absent_during_and_after_step(self) -> None:
        toy = Toy()

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(core.idle, who, 1))

        @toy.input_hook(core.start_action)
        def start(_act):
            w = core.world()
            if w.has_table(None, "count"):
                w.set_table(None, "count", 2)
                before = core.state()
                self.assertEqual(before.data["count"], 1)
                self.assertNotIn("lookup", before.index)
            return core.Intercept(())

        for rewrite in (False, True):
            with self.subTest(rewrite=rewrite):
                self.start(game(0, {"1": 0}), toy)
                core.step()
                w = core.world()
                if rewrite:
                    w.set_table(None, "count", 1)
                    self.assertEqual(core.state().data["count"], 1)
                with w.speculate():
                    w.set_index("lookup", "1")
                    self.assertEqual(core.state().index["lookup"], "1")
                core.step()
                self.assertNotIn("lookup", core.state().index)
                if rewrite:
                    self.assertEqual(core.state().data["count"], 2)

    def test_index_rollback_restores_the_next_commit_input(self) -> None:
        toy = Toy()
        seen = []

        @toy.on_commit(global_keys=("count",))
        def record(before, after, delta):
            seen.append(before.index.get("lookup"))
            return after

        self.start(game(0, {"1": 0}), toy)
        w = core.world()
        w.set_index("lookup", "outer")
        self.assertEqual(core.state().index["lookup"], "outer")
        with w.speculate():
            with w.transaction():
                w.delete_index("lookup")
                self.assertNotIn("lookup", core.state().index)
        w.set_table(None, "count", 1)
        self.assertEqual(core.state().index["lookup"], "outer")
        self.assertEqual(seen, ["outer"])

    def test_index_rollback_also_drops_temporary_character_checks(self) -> None:
        toy = Toy()
        checked = []

        def check(game, who):
            checked.append(who)
            return None

        @core.event(toy.name("check"), check, scope="per-protagonist")
        @toy.own
        def observe(_data):
            return ()

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        @toy.on_commit(global_keys=("unused",))
        def maintenance(before, after, delta):
            return after

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(core.idle, who, 1))

        for snapshot in (True, False):
            with self.subTest(snapshot=snapshot):
                self.start(game(0, {"1": 0}), toy)
                core.step()
                w = core.world()
                with w.speculate():
                    act = core.Action("2", core.idle.name, None, 0, 0)
                    w.add_character("2", act)
                    w.set_index("lookup", "2")
                    if snapshot:
                        self.assertIn("2", core.state().characters)
                    else:
                        self.assertTrue(core.boundary_has_character("2"))
                checked.clear()
                core.step()
                self.assertNotIn("2", checked)
                self.assertNotIn("lookup", core.state().index)

    def test_explicit_none_survives_spill_and_field_round_trip(self) -> None:
        toy = Toy()
        reg = schema.Schema()
        reg.declare_scalar("score", "character", schema.Int(0))
        reg.declare_struct("stats", "character", {"hits": schema.Int(0)})
        reads = []

        def watch(view: core.ReadOnlyWorldView) -> None:
            reads.append(view.get_struct_field("1", "stats", "hits"))

        @core.event(toy.name("watch"), lambda _g: None, world_trigger=watch)
        @toy.own
        def observe(_data: object) -> core.Effects:
            return ()

        @toy.input_hook(core.time_elapse)
        def elapse(start, end):
            w = core.world()
            w.set_table("1", "score", 1 << 80)
            self.assertIsNone(core.boundary_value("1", "score"))
            self.assertTrue(core.boundary_missing("1", "score"))
            w.set_struct_field("1", "stats", "hits", 1 << 80)
            w.set_struct_field("1", "stats", "hits", None)
            return start, end

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(core.idle, who, 1))

        with patch.object(core._world_rt, "_schema", reg):
            data = {"1": {"score": None, "stats": {"hits": None}}}
            self.start(game(0, {"1": 1}, data), toy)
            core.step()
            core.step()
            self.assertEqual(reads, [None])

    def test_draft_action_effects_and_clock_need_no_snapshot(self) -> None:
        toy = Toy()
        reads = []
        commits = []

        def watch(view: core.ReadOnlyWorldView) -> None:
            reads.append(view.get_struct_field("1", needs.KEY, "hit"))

        @core.event(toy.name("watch"), lambda _g: None, world_trigger=watch)
        @toy.own
        def observe(_data: object) -> core.Effects:
            return ()

        @core.on_world_commit(tables=(needs.KEY, "count"))
        @toy.own
        def record(w, feed, roster, cause):
            commits.append((cause, w.get_table(None, "count")))

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            self.assertEqual(
                core.end_pick_draft(core.begin_pick_draft()), ((), ())
            )
            return core.Intercept(core.new_action(act, who, 1))

        @toy.action("act")
        def act(_act: core.Action) -> core.Effects:
            w = core.world()
            self.assertTrue(_store.absent_at_boundary(None, "count"))
            w.set_struct_field("1", needs.KEY, "hit", 6)
            w.set_struct_field("1", needs.KEY, "hit", 4)
            self.assertFalse(_store.absent_at_boundary("1", needs.KEY))
            return (core.StateChange(None, "count", None, 1),)

        self.start(game(0, {"1": 0}, {"1": {needs.KEY: {"hit": 4}}}), toy)
        with (
            patch.object(
                core.World, "snapshot_with_index", side_effect=AssertionError
            ),
            patch.object(
                core.World, "incremental_snapshot", side_effect=AssertionError
            ),
            patch.object(
                core.World, "to_game_state", side_effect=AssertionError
            ),
        ):
            core.step()
            self.assertEqual(core.instant(), (0, 1))
            core.step()
            self.assertEqual(core.clock(), 1)
        self.assertEqual(reads, [4])
        self.assertEqual(commits, [("action_start", None), ("action_start", 1)])
        self.assertEqual(core.state().data["count"], 1)

    def test_rewinding_a_snapshot_keeps_live_struct_fields(self) -> None:
        toy = Toy()

        @core.on_world_commit(tables=(needs.KEY,))
        @toy.own
        def record(*args):
            pass

        @toy.action("act")
        def act(_act: core.Action) -> core.Effects:
            w = core.world()
            if not w.has_table("1", needs.KEY):
                w.set_struct_field("1", needs.KEY, "hit", 4)
                return ()
            w.set_struct_field("1", needs.KEY, "hunger", 7)
            old = core.value(core.state(), "1", needs.KEY)
            self.assertEqual(old, core.frozen_data({"hit": 4}))
            self.assertEqual(
                w.get_table("1", needs.KEY),
                core.frozen_data({"hit": 4, "hunger": 7}),
            )
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(act, who, 0))
        )
        self.start(game(0, {"1": 0}), toy)
        core.step()
        core.step()
        self.assertEqual(
            core.world().get_struct_field("1", needs.KEY, "hunger"), 7
        )

    def test_first_read_after_write_sees_pre_action_and_reused_row(
        self,
    ) -> None:
        toy = Toy()
        snapshots = []

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        @toy.action("act")
        def act(_act: core.Action) -> core.Effects:
            w = core.world()
            if not w.has_table(None, "flag"):
                w.set_table(None, "flag", 1)
                w.set_index("lookup", "2")
                return ()
            w.remove_character("2")
            w.add_character("3")
            w.set_index("lookup", "3")
            w.set_table(None, "flag", 2)
            w.set_struct_field("1", needs.KEY, "hit", 8)
            before = core.state()
            snapshots.append(before)
            self.assertIs(before, core.read_state())
            self.assertEqual(before.data["flag"], 1)
            self.assertEqual(before.index["lookup"], "2")
            self.assertEqual(set(before.characters), {"1", "2"})
            self.assertEqual(core.value(before, "2", "bag"), (1, 2))
            self.assertEqual(core.value(before, "1", needs.KEY), None)
            self.assertTrue(before.characters["1"].action.end_settled)
            self.assertTrue(_store.absent_at_boundary("1", needs.KEY))
            live = core.live_state()
            self.assertEqual(live.data["flag"], 2)
            self.assertEqual(live.index["lookup"], "3")
            self.assertEqual(set(live.characters), {"1", "3"})
            raise ValueError("abort")

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(act, who, 0))
        )
        self.start(game(0, {"1": 0, "2": 9}, {"2": {"bag": (1, 2)}}), toy)
        core.step()
        with self.assertRaisesRegex(ValueError, "abort"):
            core.step()
        self.assertIs(core.state(), snapshots[0])
        self.assertEqual(core.world().snapshot_with_index(), snapshots[0])

    def test_elapse_boundary_is_after_expiry_but_rollback_is_before(
        self,
    ) -> None:
        toy = Toy()
        snapshots = []

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        @toy.input_hook(core.time_elapse)
        def elapse(start, end):
            core.world().set_table(None, "new", 1)
            snapshot = core.state()
            snapshots.append(snapshot)
            self.assertEqual(
                (start, end, core.clock(), snapshot.clock), (0, 4, 4, 4)
            )
            self.assertTrue(snapshot.characters["1"].action.end_settled)
            self.assertNotIn("new", snapshot.data)
            self.assertEqual(core.live_state().data["new"], 1)
            raise ValueError("fail")

        self.start(game(0, {"1": 4}), toy)
        original = core.state()
        with self.assertRaisesRegex(ValueError, "fail"):
            core.step()
        self.assertIs(core.state(), original)
        self.assertEqual(core.world().snapshot_with_index(), original)
        self.assertEqual(snapshots[0].clock, 4)

    def test_legacy_maintainer_sees_started_action_with_pre_hook_data(
        self,
    ) -> None:
        toy = Toy()
        seen = []

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        @toy.action("start")
        def act(_act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.start_action)
        def before_start(action):
            core.world().set_table(None, "counter", 1)
            return (action,)

        @toy.on_commit(global_keys=("counter",))
        def maintain(before, after, delta):
            seen.append(before.characters["1"].action.action_id)
            self.assertNotIn("counter", before.data)
            self.assertEqual(after.data["counter"], 1)
            self.assertEqual(
                core.state().characters["1"].action.action_id, core.idle.name
            )
            return after

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(act, who, 1))
        )
        self.start(game(0, {"1": 0}), toy)
        core.step()
        self.assertEqual(seen, [act.name])
