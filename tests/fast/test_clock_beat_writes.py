from __future__ import annotations

from immutables import Map

from plugins import clock_beat_registry
from Script.Kernel import contract, core
from tests.fast.base import FastTestCase


def _reset_idle_world(clock: int = 100) -> None:
    idle = core.Action("0", "kernel.Idle", {}, clock, 1)
    core.reset_state(
        core.GameState(
            clock,
            Map({"0": core.Character(idle, core.EMPTY_DATA)}),
            Map({contract.SAVE_SEED_KEY: 42}),
        )
    )


class ClockBeatWritesTest(FastTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.alpha = contract.Plugin("beat_alpha")
        self.beta = contract.Plugin("beat_beta")
        self.score = self.alpha.character_field(
            "score", contract.ValueKind.INT, default=0
        )
        contract.mount_plugins((self.alpha, self.beta))
        self.addCleanup(contract.mount_plugins, ())
        _reset_idle_world()
        self.beat = clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        self.handle = contract.WriteHandle(core.world())
        self.reg = clock_beat_registry.BeatRegistry()

    def test_later_handler_reads_writes_and_uses_own_rng(self) -> None:
        rolls: list[int] = []

        def first(
            handle: contract.WriteHandle,
            beat: clock_beat_registry.CharacterBeat,
        ) -> None:
            rolls.append(handle.rng("tick", beat.who).seed)
            handle.set(self.score, 10, beat.who)
            handle.add(self.score, beat.active_minutes, beat.who)

        def second(
            handle: contract.WriteHandle,
            beat: clock_beat_registry.CharacterBeat,
        ) -> None:
            rolls.append(handle.rng("tick", beat.who).seed)
            self.assertEqual(handle.get(self.score, beat.who), 15)
            handle.set(self.score, 30, beat.who)

        self.reg.run_character_beat(self.handle, self.beat)
        self.assertEqual(self.handle.get(self.score, "0"), 0)
        self.reg.register("first", first, owner=self.alpha.id)
        self.reg.register("second", second, owner=self.beta.id)
        self.reg.run_character_beat(self.handle, self.beat)
        self.assertEqual(self.handle.get(self.score, "0"), 30)
        self.assertEqual(
            rolls,
            [
                contract.KeyedRng.derived(42, 100, 0, owner, "tick", "0").seed
                for owner in (self.alpha.id, self.beta.id)
            ],
        )

    def test_failure_stops_dispatch_without_undoing_writes(self) -> None:
        def fail(
            _handle: contract.WriteHandle,
            _beat: clock_beat_registry.CharacterBeat,
        ) -> None:
            raise ValueError

        self.reg.register(
            "first",
            lambda h, b: h.set(self.score, 10, b.who),
            owner=self.alpha.id,
        )
        self.reg.register("fail", fail, owner=self.beta.id)
        self.reg.register(
            "last",
            lambda h, b: h.set(self.score, 20, b.who),
            owner=self.alpha.id,
        )
        with self.assertRaises(ValueError):
            self.reg.run_character_beat(self.handle, self.beat)
        self.assertEqual(self.handle.get(self.score, "0"), 10)
