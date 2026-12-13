from unittest.mock import patch

from Script.Kernel import _world_codec, core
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

        @toy.on_world_commit(tables=("counter",))
        def observe(w, _feed, _roster, _cause):
            seen.append(
                (core.state().index.get("lookup"), w.get_index("lookup"))
            )
            self.assertEqual(w.action("1").action_id, act.name)

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(act, who, 1))

        self.start(game(0, {"1": 0}), toy)
        core.step()
        self.assertEqual(seen, [(None, "new")])

    def test_event_reuses_committed_step_start(self) -> None:
        """事件触发器连续读取已提交的状态，超过增量历史长度也不重建整场。"""
        toy = Toy()
        checks = []
        key = toy.name("counter")

        @core.on_world_commit(tables=(key,))
        @toy.own
        def record(*args):
            pass

        def check(view: core.ReadOnlyWorldView) -> None:
            checks.append(view.get_table(None, key))

        @toy.event("observe", check)
        def observe(data):
            self.fail("unexpected event")

        @toy.action("increment")
        def increment(action):
            old = core.world().get_table(None, key)
            assert isinstance(old, int)
            return (core.StateChange(None, key, old, old + 1),)

        @toy.input_hook(core.pick_next_action)
        def pick(who):
            return core.Intercept(core.new_action(increment, who, 1))

        initial = core.with_value(game(0, {"a": 0, "b": 1000}), None, key, 0)
        self.start(initial, toy)
        with patch.object(
            _world_codec, "world_to_game_state", side_effect=AssertionError
        ):
            for __ in range(160):
                core.step()
        self.assertEqual(checks, list(range(81)))
