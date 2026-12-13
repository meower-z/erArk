"""
Phase 3 Slice 2d 饥饿增长节拍、适配器语义与过期读边界快速测试
==========================================================
覆盖纯 SyntheticView 下的 growth_beat / level / sate / feed / set_level、
清单 dependencies 与 legacy_reads 会话透传、遗留适配器只读守卫/复位留存/同布可读与无冲突、
0/240 边界先增长后精液吸收顺序与 REST/SLEEP/醉酒/时停收尾的 stale_read_guard 校验。
"""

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
    clock_beat_registry,
    hunger as hunger_plugin,
)
from Script.Core import constant, num
from Script.Design import character_behavior, game_time, handle_premise
from Script.Kernel import contract, core
from Script.Modules.domains import (
    activity,
    dirty,
    hunger,
    modes,
    needs,
    playthrough,
    roster,
)
from Script.Modules.gameplay_resolution import intent, time_hooks
from Script.Settle import realtime_settle
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class HungerSlice2dSyntheticTest(FastTestCase):
    """零内核启动纯合成视图校验：增长公式、变更构造器与 legacy_reads 守卫"""

    def test_growth_beat_formula_zero_minutes_missing_needs_and_undeclared_read(
        self,
    ) -> None:
        """growth_beat 严格按步前 body.needs 与键控随机计算增量，并强制 legacy_reads 校验"""
        sv = contract.SyntheticView(
            clock=605,
            sub=0,
            save_seed=12345,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={
                "1": {
                    hunger_plugin.LEVEL: 50 * contract.NUM_SCALE,
                    "body.needs": {
                        "hit": 50 * contract.NUM_SCALE,
                        "hit_max": 100,
                        "mana": 80 * contract.NUM_SCALE,
                        "mana_max": 100,
                    },
                },
                "2": {},
            },
            legacy_reads=(hunger_plugin.NEEDS_LEGACY_KEY,),
        )
        self.assertEqual(hunger_plugin.level(sv, "1"), 50 * contract.NUM_SCALE)
        self.assertEqual(
            hunger_plugin.level(sv, "2"), hunger_plugin.DEFAULT_LEVEL
        )

        beat_zero = clock_beat_registry.CharacterBeat("1", 600, 605, 0, False)
        self.assertEqual(hunger_plugin.growth_beat(sv, beat_zero), ())

        beat = clock_beat_registry.CharacterBeat("1", 600, 605, 5, False)
        expected_jittered = hunger_plugin.jitter_growth(
            5 * hunger_plugin.HUNGER_PER_MINUTE, sv, "1"
        )
        expected_delta = (expected_jittered * 150 * 120) // (100 * 100)
        self.assertEqual(
            hunger_plugin.growth_beat(sv, beat),
            (hunger_plugin.LEVEL.add("1", expected_delta),),
        )

        beat_missing = clock_beat_registry.CharacterBeat(
            "2", 600, 605, 5, False
        )
        expected_fallback = hunger_plugin.jitter_growth(
            5 * hunger_plugin.HUNGER_PER_MINUTE, sv, "2"
        )
        self.assertEqual(
            hunger_plugin.growth_beat(sv, beat_missing),
            (hunger_plugin.LEVEL.add("2", expected_fallback),),
        )

        sv_undeclared = contract.SyntheticView(
            clock=605,
            sub=0,
            save_seed=12345,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={"1": {"body.needs": {"hit": 10, "hit_max": 100}}},
        )
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            hunger_plugin.growth_beat(sv_undeclared, beat)

        tv = sv.as_trigger(watch=("body.needs",))
        with self.assertRaises(TypeError):
            hunger_plugin.growth_beat(tv, beat)

    def test_sate_feed_set_level_constructors_and_no_dead_helpers(self) -> None:
        """sate/feed/set_level 产出精确 Change 并在非法参数或越界时立即报错，冗余入口已移除"""
        self.assertFalse(hasattr(hunger_plugin, "adjust"))
        self.assertFalse(hasattr(hunger, "add"))
        self.assertEqual(
            hunger_plugin.sate("1"),
            (hunger_plugin.LEVEL.set("1", hunger_plugin.HUNGER_MIN),),
        )
        self.assertEqual(
            hunger_plugin.feed("1", 25_000),
            (hunger_plugin.LEVEL.add("1", -25_000),),
        )
        self.assertEqual(hunger_plugin.feed("1", 0), ())
        self.assertEqual(
            hunger_plugin.set_level("1", 120 * contract.NUM_SCALE),
            (hunger_plugin.LEVEL.set("1", 120 * contract.NUM_SCALE),),
        )

        with self.assertRaises(ValueError):
            hunger_plugin.feed("1", -1)
        with self.assertRaises(TypeError):
            hunger_plugin.feed("1", cast(Any, True))
        with self.assertRaises(TypeError):
            hunger_plugin.feed("", 10)
        with self.assertRaises(ValueError):
            hunger_plugin.set_level("1", -1)
        with self.assertRaises(ValueError):
            hunger_plugin.set_level("1", hunger_plugin.HUNGER_MAX + 1)


class HungerSlice2dRuntimeTest(FastTestCase):
    """集成校验：会话挂载、插件模式拦截、步前边界对齐、stale_read_guard 与时停收尾"""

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

    def test_session_wires_legacy_reads_and_active_beat_order(self) -> None:
        """默认会话通过 manifest 自动为 hunger 挂载 legacy_reads 并按序激活 growth 节拍"""
        self.assertEqual(
            contract.legacy_reads_of(hunger_plugin.PLUGIN.id),
            frozenset({hunger_plugin.NEEDS_LEGACY_KEY}),
        )
        names = clock_beat_registry.beat_names()
        legacy = names.index(time_hooks.LEGACY_REALTIME_SETTLE_BEAT)
        growth = names.index(hunger_plugin.GROWTH_BEAT_NAME)
        post = names.index(time_hooks.LEGACY_REALTIME_POST_SETTLE_BEAT)
        self.assertLess(legacy, growth)
        self.assertLess(growth, post)
        self.assertTrue(
            action_effect_registry.has_effect(hunger_plugin.FEED_EFFECT_ID)
        )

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
            hunger.feed(1, num.from_int(20))
            self.assertEqual(hunger.get(1), num.from_int(30))
            hunger.feed(1, num.from_int(100))
            self.assertEqual(hunger.get(1), num.Num(0))
            hunger.sate(1)
            self.assertEqual(hunger.get(1), num.Num(0))

        checked_read_only = False

        def _probe_ro_beat(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            nonlocal checked_read_only
            if beat.who == "1":
                with core.world().read_only_guard():
                    for bad_call in (
                        lambda: hunger.set(1, num.from_int(10)),
                        lambda: hunger.sate(1),
                        lambda: hunger.feed(1, num.from_int(5)),
                        lambda: hunger.feed(1, num.Num(0)),
                    ):
                        with self.assertRaises(core.ReadOnlyViolationError):
                            bad_call()
                checked_read_only = True
            return ()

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
            hunger.feed(2, num.from_int(17))
            self.assertEqual(hunger.get(2), num.from_int(60))
            hunger.sate(2)
            self.assertEqual(hunger.get(2), num.Num(0))
            roster.add(2)
            self.assertEqual(hunger.get(2), num.Num(0))

    def test_adapter_writes_survive_reset_world_and_reset_state(self) -> None:
        """Reset 钩子内调用 hunger.set / sate / feed 在 reset_world 与 reset_state 后均留存"""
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
                hunger.feed(1, num.from_int(15))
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
        """同一步内 hunger.sate 对后续遗留前提与事件读取立即可见且不触发 StaleReadError"""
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
        seen: list[tuple[int, int]] = []

        def _sate_and_read(_act: core.Action) -> core.Effects:
            hunger.sate(activity.target(0))
            seen.append(
                (
                    int(hunger.get(1)),
                    handle_premise.handle_target_hunger_ge_80(0),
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

        with contract.stale_read_guard(True):
            core.step()

        self.assertEqual(seen, [(0, 0)])
        self.assertEqual(hunger.get(1), num.Num(0))

    def test_growth_beat_uses_pre_write_boundary_across_rest_sleep_drunk_and_semen(
        self,
    ) -> None:
        """常规 TimeElapse 保持先增长后夹紧再精液吸收的顺序（含 0/240 边界）并通过 stale_read_guard"""
        base = self._prepare_elapse_world((1, 2, 3, 4, 5, 6, 7), save_seed=4242)
        start_dt = game_time.at(base)
        behave(1, constant.Behavior.REST, start_time=start_dt, duration=20)
        behave(2, constant.Behavior.SLEEP, start_time=start_dt, duration=20)
        kernel_data.set_needs(3, drunk=num.from_int(30))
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

        with (
            contract.stale_read_guard(True),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()

        after = core.world().snapshot_with_index()
        self.assertEqual(after.clock, end)
        self.assertGreater(
            needs.of(1, after)["hit"], needs.of(1, before_snap)["hit"]
        )
        self.assertGreater(
            needs.of(2, after)["hit"], needs.of(2, before_snap)["hit"]
        )
        self.assertLess(
            needs.of(3, after)["drunk"], needs.of(3, before_snap)["drunk"]
        )

        def _expected_growth(cid: int) -> int:
            sv = contract.SyntheticView(
                clock=end,
                sub=0,
                save_seed=4242,
                plugin_id=hunger_plugin.PLUGIN.id,
                characters={
                    str(cid): {
                        hunger_plugin.LEVEL: int(hunger.get(cid, before_snap)),
                        "body.needs": cast(
                            dict[str, core.JSON],
                            dict(needs.of(cid, before_snap)),
                        ),
                    }
                },
                legacy_reads=(hunger_plugin.NEEDS_LEGACY_KEY,),
            )
            beat = clock_beat_registry.CharacterBeat(
                str(cid), base, end, 5, False
            )
            expected_changes = hunger_plugin.growth_beat(sv, beat)
            self.assertEqual(len(expected_changes), 1)
            add_op = expected_changes[0]
            self.assertIsInstance(add_op, contract.FieldAdd)
            assert isinstance(add_op, contract.FieldAdd)
            return int(add_op.delta)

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

    def test_time_stop_action_end_passes_stale_read_guard_and_commits_hunger(
        self,
    ) -> None:
        """时停 0 分钟行动收尾在 stale_read_guard 下零误报，并准确提交饥饿增长"""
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

        with (
            contract.stale_read_guard(True),
            mock.patch.object(character_behavior, "player_after_end"),
        ):
            core.step()

        self.assertEqual(
            hunger.get(0),
            num.Num(int(num.from_int(10)) + expected_delta),
        )

        core.reset_state(ts_snap)
        with (
            contract.stale_read_guard(True),
            mock.patch.object(
                character_behavior,
                "player_after_end",
                side_effect=lambda: hunger.sate(0),
            ),
        ):
            core.step()
        self.assertEqual(hunger.get(0), num.Num(expected_delta))

    def test_stale_read_detector_flags_legacy_read_after_pending_hunger_write_and_rolls_back_conflicts(
        self,
    ) -> None:
        """同一步内提交契约饥饿变更后再经遗留接口读取会抛 StaleReadError；set 与 add 冲突原子回滚"""
        self._prepare_elapse_world((1,), save_seed=7)
        snap = core.world().snapshot_with_index()
        before_hunger = hunger.get(1)

        def _stale_reader_beat(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            if beat.who == "1":
                contract.submit(hunger_plugin.sate("1"))
                _ = hunger.get(1)
            return ()

        def _conflicting_beat(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            if beat.who == "1":
                return hunger_plugin.sate("1")
            return ()

        from Script.Design import handle_npc_ai

        clock_beat_registry.register_beat(
            "test.slice2d.stale_reader",
            _stale_reader_beat,
            owner=time_hooks.__name__,
        )
        self.addCleanup(
            clock_beat_registry.unregister_beat, "test.slice2d.stale_reader"
        )
        with (
            contract.stale_read_guard(True),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            self.assertRaises(contract.StaleReadError),
        ):
            core.step()
        self.assertEqual(hunger.get(1), before_hunger)

        clock_beat_registry.unregister_beat("test.slice2d.stale_reader")
        core.reset_state(snap)
        clock_beat_registry.register_beat(
            "test.slice2d.conflict",
            _conflicting_beat,
            owner=hunger_plugin.PLUGIN.id,
        )
        self.addCleanup(
            clock_beat_registry.unregister_beat, "test.slice2d.conflict"
        )
        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            self.assertRaises(contract.ConflictingWrites),
        ):
            core.step()
        self.assertEqual(hunger.get(1), before_hunger)

    def test_semen_absorb_and_post_beat_work_when_hunger_disabled(self) -> None:
        """hunger 插件卸载后，时间流逝与直接 semen_absorb 仍正常吸收精液且安全跳过饥饿扣减"""
        prev = contract.active_plugins()
        prev_reads = {
            p.id: contract.legacy_reads_of(p.id)
            for p in prev
            if contract.legacy_reads_of(p.id)
        }
        without_hunger = tuple(p for p in prev if p.id != "hunger")
        without_reads = {
            pid: keys for pid, keys in prev_reads.items() if pid != "hunger"
        }

        def _restore() -> None:
            if not action_effect_registry.has_effect(
                hunger_plugin.FEED_EFFECT_ID
            ):
                action_effect_registry.register_effect(
                    hunger_plugin.FEED_EFFECT_ID,
                    hunger_plugin._feed_effect,
                    owner=hunger_plugin.PLUGIN.id,
                )
            if (
                hunger_plugin.GROWTH_BEAT_NAME
                not in clock_beat_registry.beat_names()
            ):
                clock_beat_registry.register_beat(
                    hunger_plugin.GROWTH_BEAT_NAME,
                    hunger_plugin.growth_beat,
                    owner=hunger_plugin.PLUGIN.id,
                )
            if prev:
                contract.mount_plugins(prev, legacy_reads=prev_reads)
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
                    core.Character(ch.action, ch.data.delete(hunger_plugin.KEY))
                    if hunger_plugin.KEY in ch.data
                    else ch
                )
                for who, ch in snap.characters.items()
            }
        )
        action_effect_registry.unregister_effect(hunger_plugin.FEED_EFFECT_ID)
        clock_beat_registry.unregister_beat(hunger_plugin.GROWTH_BEAT_NAME)
        contract.mount_plugins(without_hunger, legacy_reads=without_reads)
        core.reset_state(core.GameState(snap.clock, stripped, snap.data))
        self.assertIsNone(contract.active_plugin("hunger"))
        self.assertFalse(
            action_effect_registry.has_effect(hunger_plugin.FEED_EFFECT_ID)
        )
        self.assertNotIn(
            hunger_plugin.GROWTH_BEAT_NAME, clock_beat_registry.beat_names()
        )
        self.assertIn(
            time_hooks.LEGACY_REALTIME_POST_SETTLE_BEAT,
            clock_beat_registry.beat_names(),
        )

        from Script.Design import handle_npc_ai

        with (
            contract.stale_read_guard(True),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()
        self.assertEqual(core.world().clock, base + 5)
        self.assertEqual(dirty.get(1, "absorbed_total_semen"), num.from_int(5))

        with kernel_data.writing():
            realtime_settle.semen_absorb(1, 5, 8)
        self.assertGreater(
            dirty.get(1, "absorbed_total_semen"), num.from_int(5)
        )

    def test_direct_semen_absorb_commits_hunger_feed_when_enabled(
        self,
    ) -> None:
        """在 hunger 启用时，直接于 writing 事务内调用 semen_absorb 会通过 hunger.feed 扣减饥饿"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        kernel_data.put(hunger.set, 1, num.from_int(100))
        with kernel_data.writing():
            with dirty.editing(1) as d:
                d.body_semen[8][1] = num.from_int(250)
            realtime_settle.semen_absorb(1, 5, 8)
        self.assertEqual(
            hunger.get(1),
            num.Num(num.from_int(100) - 250 * 20 * 5),
        )
