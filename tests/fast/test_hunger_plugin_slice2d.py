"""
Phase 3 Slice 2d 饥饿增长节拍、插件模式与过期读边界快速测试
==========================================================
覆盖纯 SyntheticView 下的 growth_beat / level / sate / feed / set_level / adjust、
清单 dependencies 与 legacy_reads 会话透传、插件自有表拒绝原地 _store 写入、
REST/SLEEP 步前边界读取与醉酒/精液吸收/时停收尾全链路的 stale_read_guard 校验。
"""

from __future__ import annotations

import datetime
from typing import Any, cast
from unittest import mock

from immutables import Map

from plugins import clock_beat_registry, hunger as hunger_plugin
from Script.Core import constant, num
from Script.Design import character_behavior, game_time
from Script.Kernel import contract, core, schema
from Script.Modules.domains import (
    _store,
    activity,
    dirty,
    hunger,
    modes,
    needs,
    playthrough,
    roster,
)
from Script.Modules.gameplay_resolution import intent, time_hooks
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

    def test_sate_feed_set_level_and_adjust_constructors(self) -> None:
        """sate/feed/set_level/adjust 产出精确 Change 并在非法参数或越界时立即报错"""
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
        self.assertEqual(
            hunger_plugin.adjust("1", 15_000),
            (hunger_plugin.LEVEL.add("1", 15_000),),
        )
        self.assertEqual(
            hunger_plugin.adjust("1", -15_000),
            (hunger_plugin.LEVEL.add("1", -15_000),),
        )
        self.assertEqual(hunger_plugin.adjust("1", 0), ())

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
        with self.assertRaises(TypeError):
            hunger_plugin.adjust("1", cast(Any, False))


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
        self.assertIn(time_hooks.LEGACY_REALTIME_SETTLE_BEAT, names)
        self.assertIn(hunger_plugin.GROWTH_BEAT_NAME, names)
        self.assertLess(
            names.index(time_hooks.LEGACY_REALTIME_SETTLE_BEAT),
            names.index(hunger_plugin.GROWTH_BEAT_NAME),
        )

    def test_plugin_mode_rejects_in_place_store_writes_and_allows_offstage(
        self,
    ) -> None:
        """插件自有表在编拒绝一切 _store 原地写入，合法契约接口与离场停放表均正常工作"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员1")
        self.world.chara(2, "干员2")
        self.assertEqual(
            schema.default_schema().owner_of(hunger.KEY),
            hunger_plugin.PLUGIN.id,
        )

        with kernel_data.writing():
            for bad_call in (
                lambda: _store.put("1", hunger.KEY, num.from_int(10)),
                lambda: _store.delete_table("1", hunger.KEY),
                lambda: _store.set_field("1", hunger.KEY, "x", 1),
                lambda: _store.delete_field("1", hunger.KEY, "x"),
                lambda: _store.set_family_entry("1", hunger.KEY, "k", 1),
                lambda: _store.delete_family_entry("1", hunger.KEY, "k"),
            ):
                with self.assertRaises(contract.ReadOnlyViolationError):
                    bad_call()

            hunger.set(1, num.from_int(50))
            self.assertEqual(hunger.get(1), num.from_int(50))
            hunger.feed(1, num.from_int(20))
            self.assertEqual(hunger.get(1), num.from_int(30))
            hunger.feed(1, num.from_int(100))
            self.assertEqual(hunger.get(1), num.Num(0))
            hunger.add(1, num.from_int(500))
            self.assertEqual(hunger.get(1), num.from_int(240))
            hunger.sate(1)
            self.assertEqual(hunger.get(1), num.Num(0))

            roster.remove(2)
            hunger.set(2, num.from_int(77))
            self.assertEqual(hunger.get(2), num.from_int(77))
            hunger.feed(2, num.from_int(17))
            self.assertEqual(hunger.get(2), num.from_int(60))
            hunger.sate(2)
            self.assertEqual(hunger.get(2), num.Num(0))
            roster.add(2)
            self.assertEqual(hunger.get(2), num.Num(0))

    def test_growth_beat_uses_pre_write_boundary_across_rest_sleep_drunk_and_semen(
        self,
    ) -> None:
        """常规 TimeElapse 下 REST/SLEEP 读步前体力气力，醉酒与精液吸收通过 stale_read_guard"""
        base = self._prepare_elapse_world((1, 2, 3, 4), save_seed=4242)
        start_dt = game_time.at(base)
        behave(1, constant.Behavior.REST, start_time=start_dt, duration=20)
        behave(2, constant.Behavior.SLEEP, start_time=start_dt, duration=20)
        kernel_data.set_needs(3, drunk=num.from_int(30))
        with kernel_data.writing():
            with dirty.editing(4) as d:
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

        for cid in (1, 2, 3):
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
            self.assertEqual(
                hunger.get(cid, after),
                num.Num(int(hunger.get(cid, before_snap)) + int(add_op.delta)),
            )

        sv4 = contract.SyntheticView(
            clock=end,
            sub=0,
            save_seed=4242,
            plugin_id=hunger_plugin.PLUGIN.id,
            characters={
                "4": {
                    hunger_plugin.LEVEL: int(hunger.get(4, before_snap)),
                    "body.needs": cast(
                        dict[str, core.JSON], dict(needs.of(4, before_snap))
                    ),
                }
            },
            legacy_reads=(hunger_plugin.NEEDS_LEGACY_KEY,),
        )
        beat4 = clock_beat_registry.CharacterBeat("4", base, end, 5, False)
        add4 = hunger_plugin.growth_beat(sv4, beat4)[0]
        assert isinstance(add4, contract.FieldAdd)
        absorbed = 250 * 20 * 5
        self.assertEqual(
            hunger.get(4, after),
            num.Num(
                int(hunger.get(4, before_snap)) + int(add4.delta) - absorbed
            ),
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

    def test_stale_read_detector_flags_legacy_read_after_pending_hunger_write_and_rolls_back_conflicts(
        self,
    ) -> None:
        """同一步内提交饥饿变更后再经遗留接口读取会抛 StaleReadError；set 与 add 冲突原子回滚"""
        base = self._prepare_elapse_world((1,), save_seed=7)
        before_hunger = hunger.get(1)

        def _stale_reader_beat(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            if beat.who == "1":
                hunger.sate(1)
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
        self.assertEqual(core.world().clock, base)
        self.assertEqual(hunger.get(1), before_hunger)

        clock_beat_registry.unregister_beat("test.slice2d.stale_reader")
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
        self.assertEqual(core.world().clock, base)
        self.assertEqual(hunger.get(1), before_hunger)
