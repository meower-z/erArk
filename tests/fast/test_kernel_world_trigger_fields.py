from collections.abc import Mapping

from Script.Core import num
from Script.Kernel import core
from Script.Modules.domains import location, needs
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class WorldTriggerFieldsTest(KernelTestCase):
    def test_hunger_skips_hit_checks_but_hit_changes_still_fire(self) -> None:
        toy = Toy()
        hits: list[str] = []
        fired: list[str] = []
        tables: list[object] = []

        def check(view: core.ReadOnlyWorldView, who: str) -> str | None:
            hits.append(who)
            return who if needs.get(int(who), "hit", view) == 0 else None

        def restore(who: str) -> core.Effects:
            fired.append(who)
            needs.set(int(who), hit=num.from_int(5))
            return ()

        for i in range(32):
            core.event(
                toy.name(f"LowHit{i}"),
                lambda _g, _who: None,
                scope="per-protagonist",
                world_trigger=check,
                read_tables=(needs.KEY,),
            )(toy.own(restore))

        def whole(view: core.ReadOnlyWorldView) -> None:
            tables.append(view.get_table("1", needs.KEY))

        @core.event(toy.name("Whole"), lambda _g: None, world_trigger=whole)
        @toy.own
        def on_whole(_data: object) -> core.Effects:
            return ()

        @toy.action("Eat")
        def eat(_act: core.Action) -> core.Effects:
            needs.set(1, hunger=num.from_int(2))
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(eat, who, 0))
        )
        stats = {needs.KEY: {"hit": num.from_int(5), "hunger": num.from_int(1)}}
        self.start(game(0, {"1": 0, "2": 5}, {"1": stats, "2": stats}), toy)
        core.step()
        self.assertCountEqual(hits, ["1", "2"] * 32)
        hits.clear()
        core.step()
        self.assertEqual(hits, [])
        self.assertEqual(len(tables), 2)
        self.assertNotEqual(tables[0], tables[1])
        core.world().delete_struct_field("1", needs.KEY, "hit")
        core.step()
        self.assertEqual(fired, ["1"])
        self.assertEqual(needs.get(1, "hit"), num.from_int(5))
        self.assertEqual(hits, ["1", "1"])

    def test_column_reads_follow_maintainers_and_effects(self) -> None:
        toy = Toy()
        observed: list[tuple[object, object]] = []
        changes = iter(("other", "maintainer", "effect", "delete", "end"))

        def watch(view: core.ReadOnlyWorldView) -> None:
            observed.append(
                (
                    view.get_col(view.row_of("1"), hit),
                    view.get_global_col(country),
                )
            )

        @core.event(toy.name("Watch"), lambda _g: None, world_trigger=watch)
        @toy.own
        def on_watch(_data: object) -> core.Effects:
            return ()

        @toy.on_commit(char_keys=(needs.KEY,))
        def maintain(
            _before: core.GameState,
            after: core.GameState,
            _delta: core.CommitDelta,
        ) -> core.GameState:
            data = core.value(after, "1", needs.KEY)
            if isinstance(data, Mapping) and data.get("hunger") == 2:
                return core.with_value(after, "1", needs.KEY, {"hit": 4})
            return after

        @toy.action("Change")
        def change(_act: core.Action) -> core.Effects:
            w = core.world()
            match next(changes):
                case "other":
                    needs.set(1, hunger=num.Num(1))
                    w.set_struct_field(None, location.KEY, "move", None)
                case "maintainer":
                    w.set_struct_field("1", needs.KEY, "hunger", 2)
                case "effect":
                    old = w.get_table(None, location.KEY)
                    return (
                        core.StateChange(
                            None, location.KEY, old, {"country": 2}
                        ),
                    )
                case "delete":
                    w.delete_table(None, location.KEY)
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(change, who, 0))
        )
        self.start(game(0, {"1": 0}), toy)
        layout = core.world().layout
        hit = layout.character.column_index[(needs.KEY, "hit")]
        country = layout.global_.column_index[(location.KEY, "country")]
        for _ in range(5):
            core.step()
        self.assertEqual(
            observed,
            [
                (0, location.START),
                (4, location.START),
                (4, 2),
                (4, location.START),
            ],
        )
