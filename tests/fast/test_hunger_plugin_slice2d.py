from __future__ import annotations

import datetime
from fractions import Fraction
import sys
from types import ModuleType
from typing import Any, cast
from unittest import mock

from immutables import Map

from plugins import (
    action_effect_registry,
    body_needs as body_needs_plugin,
    clock_beat_registry,
    hunger as hunger_plugin,
)
from Script.Core import constant, constant_promise, num
from Script.Design import character_behavior, game_time, handle_premise
from Script.Kernel import contract, core
from Script.Modules.domains import (
    activity,
    dirty,
    modes,
    needs,
    playthrough,
    roster,
)
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import intent, time_hooks
from Script.Settle import realtime_settle
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class HungerSlice2dRuntimeTest(FastTestCase):
    def test_growth_uses_declared_needs_and_handles_absence(self) -> None:
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.world.chara(2, "干员")
        with kernel_data.scratch() as world:
            handle = contract.WriteHandle(world).for_plugin("hunger")
            needs.set(
                1,
                hit=num.from_int(50),
                hit_max=100,
                mana=num.from_int(80),
                mana_max=100,
            )
            for stat in ("hit", "hit_max", "mana", "mana_max"):
                world.delete_table("2", needs.KEYS[stat])
            self.assertEqual(
                hunger_plugin.level(handle, "2"), hunger_plugin.DEFAULT_LEVEL
            )
            hunger_plugin.set_level(handle, "1", num.from_int(50))
            hunger_plugin.sate(handle, "2")
            idle = clock_beat_registry.CharacterBeat("1", 600, 605, 0)
            hunger_plugin.growth_beat(handle, idle)
            self.assertEqual(hunger.get(1), num.from_int(50))

            beat = clock_beat_registry.CharacterBeat("1", 600, 605, 5)
            with mock.patch.object(
                contract.KeyedRng, "randint", return_value=100
            ):
                hunger_plugin.growth_beat(handle, beat)
                hunger_plugin.growth_beat(
                    handle, clock_beat_registry.CharacterBeat("2", 600, 605, 5)
                )
            self.assertEqual(hunger.get(1), num.from_int(50) + 67_500)
            self.assertEqual(hunger.get(2), 37_500)

            needs.set(1, hit=num.from_int(250), mana=num.from_int(250))
            before = hunger.get(1)
            with mock.patch.object(
                contract.KeyedRng, "randint", return_value=100
            ):
                hunger_plugin.growth_beat(handle, beat)
                needs.set(1, mana=num.from_int(80))
                hunger_plugin.growth_beat(handle, beat)
            self.assertEqual(hunger.get(1), before)

    def test_plugin_writes_are_visible_to_existing_readers(self) -> None:
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.scratch() as world:
            handle = contract.WriteHandle(world)
            reader = contract.ReadView(world)
            hunger_plugin.set_level(handle, "1", 120_000)
            self.assertEqual(hunger_plugin.level(reader, "1"), 120_000)
            hunger_plugin.feed(handle, "1", 25_000)
            self.assertEqual(hunger.get(1), 95_000)
            hunger_plugin.feed(handle, "1", 0)
            self.assertEqual(hunger_plugin.level(reader, "1"), 95_000)
            hunger_plugin.sate(handle, "1")
            self.assertEqual(hunger.get(1), 0)

            with self.assertRaises(ValueError):
                hunger_plugin.feed(handle, "1", -1)
            with self.assertRaises(TypeError):
                hunger_plugin.feed(handle, "1", cast(Any, True))
            with self.assertRaises(TypeError):
                hunger_plugin.feed(handle, "", 10)
            with self.assertRaises(ValueError):
                hunger_plugin.set_level(handle, "1", -1)
            with self.assertRaises(ValueError):
                hunger_plugin.set_level(
                    handle, "1", hunger_plugin.HUNGER_MAX + 1
                )

    def _prepare_elapse_world(
        self, npc_ids: tuple[int, ...], *, save_seed: int = 2026
    ) -> int:
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        for cid in npc_ids:
            self.world.chara(cid, f"干员{cid}")
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, base, 20),
                    (
                        core.world().character_data(who)
                        if core.world().has_character(who)
                        else core.EMPTY_DATA
                    ),
                )
                for who in ("0", *(str(cid) for cid in npc_ids))
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                    contract.SAVE_SEED_KEY: save_seed,
                },
            )
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 11, 2
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 12, 0
        )
        for cid in (0, *npc_ids):
            ca.zero_tables(cid)
            behave(
                cid,
                constant.Behavior.WAIT,
                start_time=start_dt,
                duration=20,
            )
            kernel_data.set_needs(
                cid,
                hit=num.from_int(500),
                hit_max=1000,
                mana=num.from_int(400),
                mana_max=1000,
                sanity=num.from_int(100),
                sanity_max=100,
                tired=num.from_int(50),
                urine=num.Num(0),
                milk=num.Num(0),
                drunk=num.Num(0),
            )
            kernel_data.put(hunger.set, cid, num.from_int(100))
        return base

    def test_session_wires_body_needs_and_active_beat_order(self) -> None:
        """默认会话挂载 body_needs 与 hunger 并按序激活 growth 节拍"""
        self.assertIs(
            contract.active_plugin("body_needs"), body_needs_plugin.PLUGIN
        )
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        names = clock_beat_registry.beat_names()
        legacy = names.index(time_hooks.LEGACY_REALTIME_SETTLE_BEAT)
        growth = names.index(hunger_plugin.GROWTH_BEAT_NAME)
        post = names.index(time_hooks.LEGACY_REALTIME_POST_SETTLE_BEAT)
        self.assertLess(legacy, growth)
        self.assertLess(growth, post)
        self.assertTrue(action_effect_registry.has_effect("hunger.feed"))
        self.assertIn("hunger.feed", constant.settle_behavior_effect_data)

    def test_adapter_unclamped_set_offstage_and_read_only_guard(
        self,
    ) -> None:
        """遗留适配器支持调试越界值与离场停放，并在结算期 read_only_guard 下拒绝全部写入"""
        base = self._prepare_elapse_world((1, 2), save_seed=11)
        over_max = num.Num(num.from_int(240) + num.exact(Fraction(1, 3)))
        with kernel_data.writing():
            hunger.set(1, num.from_int(-5))
            self.assertEqual(hunger.get(1), num.from_int(-5))
            hunger.set(1, over_max)
            self.assertEqual(hunger.get(1), over_max)
            hunger.set(1, num.from_int(50))
            hunger.sate(1)
            self.assertEqual(hunger.get(1), num.Num(0))

        checked_read_only = False

        def _probe_ro_beat(
            handle: contract.WriteHandle,
            beat: clock_beat_registry.CharacterBeat,
        ) -> None:
            nonlocal checked_read_only
            if beat.who == "1":
                with core.world().read_only_guard():
                    for bad_call in (
                        lambda: hunger.set(1, num.from_int(10)),
                        lambda: hunger.sate(1),
                        lambda: hunger_plugin.feed(handle, "1", 50_000),
                    ):
                        with self.assertRaises(core.ReadOnlyViolationError):
                            bad_call()
                checked_read_only = True

        from Script.Design import handle_npc_ai

        clock_beat_registry.register_beat(
            "test.slice2d.ro_probe",
            _probe_ro_beat,
            owner=time_hooks.__name__,
        )
        self.addCleanup(
            clock_beat_registry.unregister_beat, "test.slice2d.ro_probe"
        )
        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            core.step()
        self.assertTrue(checked_read_only)
        self.assertEqual(core.world().clock, base + 5)

        with kernel_data.writing():
            roster.remove(2)
            hunger.set(2, num.from_int(77))
            self.assertEqual(hunger.get(2), num.from_int(77))
            hunger.sate(2)
            self.assertEqual(hunger.get(2), num.Num(0))
            roster.add(2)
            self.assertEqual(hunger.get(2), num.Num(0))

    def test_adapter_writes_survive_reset_world_and_reset_state(self) -> None:
        self._prepare_elapse_world((1, 2), save_seed=19)
        target_hook_ran = 0
        prev_mods = tuple(
            sys.modules[name]
            for name in core.loaded_plugins()
            if name != core.__name__
        )
        toy_name = "tests.fast._slice2d_reset_probe"
        toy = ModuleType(toy_name)
        sys.modules[toy_name] = toy

        def _reset_writer(
            game: core.GameState, why: core.Data
        ) -> tuple[core.GameState, core.Data]:
            nonlocal target_hook_ran
            if why.get("slice2d_reset_probe"):
                target_hook_ran += 1
                hunger.set(1, num.from_int(90))
                hunger_plugin.feed(
                    contract.WriteHandle(core.world()), "1", num.from_int(15)
                )
                hunger.sate(2)
            return (game, why)

        _reset_writer.__module__ = toy_name
        core.input_hook(core.reset)(_reset_writer)

        def _cleanup_reset_hook() -> None:
            core.load(prev_mods)
            sys.modules.pop(toy_name, None)

        self.addCleanup(_cleanup_reset_hook)
        core.load((*prev_mods, toy))

        snap = core.world().snapshot_with_index()
        core.reset_state(snap, {"slice2d_reset_probe": True})
        self.assertEqual(hunger.get(1), num.from_int(75))
        self.assertEqual(hunger.get(2), num.Num(0))

        kernel_data.put(hunger.set, 1, num.from_int(200))
        kernel_data.put(hunger.set, 2, num.from_int(200))
        incoming = core.World.from_game_state(
            core.world().snapshot_with_index(), core.world()._schema
        )
        core.reset_world(incoming, {"slice2d_reset_probe": True})
        self.assertEqual(target_hook_ran, 2)
        self.assertEqual(hunger.get(1), num.from_int(75))
        self.assertEqual(hunger.get(2), num.Num(0))

    def test_sate_visible_to_same_step_post_settle_legacy_reads(self) -> None:
        base = self._prepare_elapse_world((1,), save_seed=31)
        prev_mods = tuple(
            sys.modules[name]
            for name in core.loaded_plugins()
            if name != core.__name__
        )
        toy_name = "tests.fast._slice2d_sate_probe"
        toy = ModuleType(toy_name)
        sys.modules[toy_name] = toy
        act_name = "test.slice2d.sate_then_read"
        seen: list[tuple[int, float]] = []

        def _sate_and_read(_act: core.Action) -> core.Effects:
            hunger.sate(activity.target(0))
            seen.append(
                (
                    int(hunger.get(1)),
                    handle_premise.handle_premise(
                        constant_promise.Premise.TARGET_HUNGER_GE_80, 0
                    ),
                )
            )
            return ()

        def _pick_probe(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.Action(who, act_name, None, base, 5))

        _sate_and_read.__module__ = toy_name
        _pick_probe.__module__ = toy_name
        core.action(act_name)(_sate_and_read)
        core.input_hook(core.pick_next_action)(_pick_probe)

        def _cleanup_sate_probe() -> None:
            core.load(prev_mods)
            core._remove_action(act_name)
            sys.modules.pop(toy_name, None)

        self.addCleanup(_cleanup_sate_probe)
        core.load((*prev_mods, toy))

        cur = core.world().snapshot_with_index()
        done_player = core.Character(
            core.Action(
                "0",
                core.idle.name,
                None,
                base,
                0,
                core.ActionStatus.FINISHED,
                None,
                True,
            ),
            cur.characters["0"].data,
        )
        core.reset_state(
            core.GameState(
                base,
                cur.characters.set("0", done_player),
                cur.data,
            )
        )
        kernel_data.put(activity.set_target, 0, 1)
        kernel_data.put(hunger.set, 1, num.from_int(220))

        core.step()

        self.assertEqual(seen, [(0, 0)])
        self.assertEqual(hunger.get(1), num.Num(0))

    def test_growth_beat_reads_live_needs_after_legacy_settle_across_rest_sleep_drunk_and_semen(
        self,
    ) -> None:
        base = self._prepare_elapse_world((1, 2, 3, 4, 5, 6, 7), save_seed=4242)
        start_dt = game_time.at(base)
        behave(1, constant.Behavior.REST, start_time=start_dt, duration=20)
        behave(2, constant.Behavior.SLEEP, start_time=start_dt, duration=20)
        kernel_data.set_needs(3, drunk=num.from_int(10))
        kernel_data.put(hunger.set, 3, num.from_int(48))
        for cid in (5, 7):
            kernel_data.put(hunger.set, cid, num.Num(0))
        kernel_data.put(hunger.set, 6, num.Num(hunger_plugin.HUNGER_MAX))
        with kernel_data.writing():
            with dirty.editing(7) as d:
                for part in (8, 15):
                    d.body_semen[part][1] = num.from_int(600)
            for cid in (4, 5, 6):
                with dirty.editing(cid) as d:
                    d.body_semen[8] = ["腹", num.from_int(250), 1, 250]

        before_snap = core.world().snapshot_with_index()
        end = base + 5

        from Script.Design import handle_npc_ai

        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            core.step()

        after = core.world().snapshot_with_index()
        self.assertEqual(after.clock, end)
        self.assertGreater(
            needs.of(1, after)["hit"], needs.of(1, before_snap)["hit"]
        )
        self.assertGreater(
            needs.of(2, after)["hit"], needs.of(2, before_snap)["hit"]
        )
        self.assertEqual(needs.of(3, after)["drunk"], num.from_int(10) - 4000)

        def _expected_growth(cid: int) -> int:
            pct = contract.KeyedRng.derived(
                4242, end, 0, "hunger", "jitter", str(cid)
            ).randint(80, 120)
            after_needs = needs.of(cid, after)
            hit_max = after_needs["hit_max"]
            mana_max = after_needs["mana_max"]
            hit_num = 2 * hit_max - (
                int(after_needs["hit"]) // contract.NUM_SCALE
            )
            mana_num = 2 * mana_max - (
                int(after_needs["mana"]) // contract.NUM_SCALE
            )
            denom = hit_max * mana_max
            return (37_500 * pct // 100) * hit_num * mana_num // denom

        for cid in (1, 2, 3):
            self.assertEqual(
                hunger.get(cid, after),
                num.Num(
                    int(hunger.get(cid, before_snap)) + _expected_growth(cid)
                ),
            )

        absorbed = 250 * 20 * 5
        self.assertEqual(
            hunger.get(4, after),
            num.Num(
                int(hunger.get(4, before_snap)) + _expected_growth(4) - absorbed
            ),
        )
        self.assertEqual(hunger.get(7, after), num.Num(0))
        self.assertEqual(
            dirty.get(7, "absorbed_total_semen", after), num.from_int(12)
        )
        growth5 = _expected_growth(5)
        self.assertGreater(growth5, absorbed)
        self.assertEqual(hunger.get(5, after), num.Num(growth5 - absorbed))
        self.assertEqual(
            hunger.get(6, after),
            num.Num(hunger_plugin.HUNGER_MAX - absorbed),
        )

    def test_time_stop_growth_precedes_player_after_end(
        self,
    ) -> None:
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self.world.chara(0, "博士")
        ts_act = core.Action(
            "0",
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 5},
            base,
            0,
        )
        char_data = (
            core.world().character_data("0")
            if core.world().has_character("0")
            else core.EMPTY_DATA
        )
        core.reset_state(
            core.with_data(
                core.GameState(
                    base,
                    Map({"0": core.Character(ts_act, char_data)}),
                    core.world().global_data(),
                ),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                    contract.SAVE_SEED_KEY: 9001,
                },
            )
        )
        kernel_data.set_world(modes.set_time_stop, True)
        ca.zero_tables(0)
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 12, 0
        )
        kernel_data.set_world(
            activity.set_behavior,
            0,
            behavior_id=constant.Behavior.WAIT,
            start_time=game_time.at(base),
            duration=5,
        )
        kernel_data.set_needs(
            0,
            hit=num.from_int(100),
            hit_max=100,
            mana=num.from_int(100),
            mana_max=100,
            sanity=num.from_int(100),
            drunk=num.from_int(20),
        )
        kernel_data.put(hunger.set, 0, num.from_int(10))
        ts_snap = core.world().snapshot_with_index()

        expected_pct = contract.KeyedRng.derived(
            9001, base, 0, "hunger", hunger_plugin.JITTER_TAG, "0"
        ).randint(hunger_plugin.JITTER_LOW, hunger_plugin.JITTER_HIGH)
        expected_delta = (
            5 * hunger_plugin.HUNGER_PER_MINUTE * expected_pct
        ) // 100

        with mock.patch.object(character_behavior, "player_after_end"):
            core.step()

        self.assertEqual(
            hunger.get(0),
            num.Num(int(num.from_int(10)) + expected_delta),
        )

        def after_end() -> None:
            self.assertEqual(hunger.get(0), num.from_int(10) + expected_delta)
            hunger.sate(0)

        core.reset_state(ts_snap)
        with mock.patch.object(
            character_behavior, "player_after_end", after_end
        ):
            core.step()
        self.assertEqual(hunger.get(0), 0)

    def test_post_beat_absorbs_when_hunger_disabled(self) -> None:
        prev = contract.active_plugins()
        without_hunger = tuple(p for p in prev if p.id != "hunger")

        def _restore() -> None:
            if (
                hunger_plugin.GROWTH_BEAT_NAME
                not in clock_beat_registry.beat_names()
            ):
                clock_beat_registry.register_beat(
                    hunger_plugin.GROWTH_BEAT_NAME,
                    hunger_plugin.growth_beat,
                    owner=hunger_plugin.PLUGIN.id,
                )
            if not action_effect_registry.has_effect(
                hunger_plugin.FEED_EFFECT_ID
            ):
                action_effect_registry.register_effect(
                    hunger_plugin.FEED_EFFECT_ID,
                    hunger_plugin._feed_effect,
                    owner=hunger_plugin.PLUGIN.id,
                )
            if prev:
                contract.mount_plugins(prev)
            else:
                contract.mount_plugins(())
            self.world.reset()

        self.addCleanup(_restore)
        base = self._prepare_elapse_world((1,), save_seed=99)
        with kernel_data.writing():
            with dirty.editing(1) as d:
                d.body_semen[8][1] = num.from_int(250)
                d.body_semen[15][1] = num.from_int(250)
        snap = core.world().snapshot_with_index()
        stripped = Map(
            {
                who: (
                    core.Character(ch.action, ch.data.delete(hunger.KEY))
                    if hunger.KEY in ch.data
                    else ch
                )
                for who, ch in snap.characters.items()
            }
        )
        clock_beat_registry.unregister_beat(hunger_plugin.GROWTH_BEAT_NAME)
        action_effect_registry.unregister_effect(hunger_plugin.FEED_EFFECT_ID)
        contract.mount_plugins(without_hunger)
        core.reset_state(core.GameState(snap.clock, stripped, snap.data))
        self.assertIsNone(contract.active_plugin("hunger"))
        self.assertNotIn(
            hunger_plugin.GROWTH_BEAT_NAME, clock_beat_registry.beat_names()
        )
        self.assertIn(
            time_hooks.LEGACY_REALTIME_POST_SETTLE_BEAT,
            clock_beat_registry.beat_names(),
        )

        from Script.Design import handle_npc_ai

        with mock.patch.object(handle_npc_ai, "early_end", return_value=False):
            core.step()
        self.assertEqual(core.world().clock, base + 5)
        self.assertEqual(dirty.get(1, "absorbed_total_semen"), num.from_int(5))

    def test_post_beat_reduces_hunger_in_the_same_transaction(self) -> None:
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        kernel_data.put(hunger.set, 1, num.from_int(100))
        beat = clock_beat_registry.CharacterBeat("1", 600, 605, 5)
        with kernel_data.scratch() as world:
            with dirty.editing(1) as d:
                d.body_semen[8][1] = num.from_int(250)
            realtime_settle.settle_post_beat(contract.WriteHandle(world), beat)
            self.assertEqual(hunger.get(1), num.from_int(100) - 25_000)
            self.assertEqual(dirty.get(1, "absorbed_total_semen"), 25_000)
        self.assertEqual(hunger.get(1), num.from_int(100))
        self.assertEqual(dirty.get(1, "absorbed_total_semen"), 0)
