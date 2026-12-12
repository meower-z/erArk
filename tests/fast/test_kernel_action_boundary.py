from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class ActionBoundaryTest(KernelTestCase):
    def test_missing_actor_cannot_start(self) -> None:
        toy = Toy()

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        started = []

        @toy.action("start")
        def act(action: core.Action) -> core.Effects:
            started.append(action.who)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(act, who, 1))

        @toy.input_hook(core.start_action)
        def replace_actor(action):
            return (core.new_action(act, "missing", 1),)

        self.start(game(0, {"1": 0}), toy)
        with self.assertRaises(KeyError):
            core.step()
        self.assertEqual(started, [])

    def test_index_before_start_stays_out_of_previous_snapshot(self) -> None:
        toy = Toy()

        @core.on_world_commit(roster=True)
        @toy.own
        def record(*args):
            pass

        seen = []

        @toy.input_hook(core.start_action)
        def write_index(action):
            core.world().set_index("lookup", "new")
            return (action,)

        @toy.action("start")
        def act(action: core.Action) -> core.Effects:
            core.world().set_table(None, "counter", 1)
            return ()

        @toy.on_commit(global_keys=("counter",))
        def observe(before, after, delta):
            seen.append((before.index.get("lookup"), after.index["lookup"]))
            self.assertEqual(before.characters["1"].action.action_id, act.name)
            return after

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(act, who, 1))

        self.start(game(0, {"1": 0}), toy)
        core.step()
        self.assertEqual(seen, [(None, "new")])
