"""
Phase 3 Slice 2b 饥饿增长键控随机流隔离与存档种子持久化快速测试
==============================================================
验证 plugins/hunger 的 jitter_growth 严格经由 view.rng("jitter", who) 派生，
不消耗全局 random，在开关或重排无关插件以及增删其他角色时饥饿增长与全局随机流均互不漂移，
覆盖常规 TimeElapse 与时停名义结算，以及 kernel.save_seed 的新局/新周目初始化与 v36 往返。
"""

from __future__ import annotations

import datetime
import random
from unittest import mock

from immutables import Map

from plugins import clock_beat_registry, hunger as hunger_plugin
from Script.Core import constant, num
from Script.Design import character_behavior, game_time
from Script.Kernel import contract, core, schema
from Script.Modules import backend_load_order
from Script.Modules.domains import activity, hunger, modes, playthrough
from Script.Modules.gameplay_resolution import intent, time_hooks
from Script.Modules.save_load import kernel_state, upgrade
from tests import chara_abilities as ca, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class HungerKeyedRngSlice2bTest(FastTestCase):
    """验证饥饿增长随机浮动隔离到键控随机流及 save_seed 生命周期"""

    def _restore_session(
        self,
        prev_plugins: tuple[contract.Plugin, ...],
        prev_reads: dict[str, frozenset[str]],
    ) -> None:
        clock_beat_registry.unregister_beat("test.slice2b.alpha")
        clock_beat_registry.unregister_beat("test.slice2b.zeta")
        core.load(())
        if prev_plugins:
            contract.mount_plugins(prev_plugins, legacy_reads=prev_reads)

    def test_synthetic_view_jitter_matches_keyed_rng_and_ignores_global_random(
        self,
    ) -> None:
        """纯 SyntheticView 下 jitter_growth 与 KeyedRng 逐位一致且完全不触碰全局 random"""
        base = 5 * 7500
        view_a = contract.SyntheticView(
            clock=605, sub=2, save_seed=123456, plugin_id="hunger"
        )
        view_b = contract.SyntheticView(
            clock=605, sub=2, save_seed=123456, plugin_id="hunger"
        )
        expected_pct = contract.KeyedRng.derived(
            123456, 605, 2, "hunger", hunger_plugin.JITTER_TAG, "1"
        ).randint(hunger_plugin.JITTER_LOW, hunger_plugin.JITTER_HIGH)
        expected = (base * expected_pct) // 100

        random.seed(999)
        before_rng = random.getstate()
        got_a = hunger_plugin.jitter_growth(base, view_a, "1")
        self.assertEqual(random.getstate(), before_rng)

        random.seed(111)
        got_b = hunger_plugin.jitter_growth(base, view_b, "1")
        self.assertEqual(got_a, expected)
        self.assertEqual(got_b, expected)
        self.assertGreaterEqual(got_a, (base * 80) // 100)
        self.assertLessEqual(got_a, (base * 120) // 100)

        for variant in (
            contract.SyntheticView(
                clock=606, sub=2, save_seed=123456, plugin_id="hunger"
            ),
            contract.SyntheticView(
                clock=605, sub=3, save_seed=123456, plugin_id="hunger"
            ),
            contract.SyntheticView(
                clock=605, sub=2, save_seed=654321, plugin_id="hunger"
            ),
            contract.SyntheticView(
                clock=605, sub=2, save_seed=123456, plugin_id="other"
            ),
        ):
            self.assertNotEqual(
                variant.rng(hunger_plugin.JITTER_TAG, "1").seed,
                view_a.rng(hunger_plugin.JITTER_TAG, "1").seed,
            )
        self.assertNotEqual(
            view_a.rng(hunger_plugin.JITTER_TAG, "1").seed,
            view_a.rng(hunger_plugin.JITTER_TAG, "2").seed,
        )

    def _run_elapse_step(
        self,
        *,
        npc_ids: tuple[int, ...],
        extra_plugins: tuple[contract.Plugin, ...] = (),
        save_seed: int = 7777,
    ) -> tuple[dict[int, num.Num], object, int, list[tuple[str, int, int]]]:
        """在独立基线上跑完同分钟前置步与一次 TimeElapse，返回饥饿值、全局 random 状态、前置 sub 与观测视图时刻"""
        self.world.reset()
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        for cid in npc_ids:
            self.world.chara(cid, f"干员{cid}")
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        contract.mount_plugins(
            (*extra_plugins, hunger_plugin.PLUGIN),
            legacy_reads={
                hunger_plugin.PLUGIN.id: (hunger_plugin.NEEDS_LEGACY_KEY,)
            },
        )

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
                hit=num.from_int(800),
                hit_max=1000,
                mana=num.from_int(600),
                mana_max=1000,
                sanity=num.from_int(100),
                sanity_max=100,
                tired=num.from_int(10),
                urine=num.from_int(5),
                milk=num.Num(0),
                drunk=num.Num(0),
            )
            kernel_data.put(hunger.set, cid, num.from_int(20))

        from Script.Design import handle_npc_ai

        orig_jitter = hunger_plugin.jitter_growth
        seen_views: list[tuple[str, int, int]] = []

        def _spy_jitter(
            base_val: int,
            view: contract.View | contract.SyntheticView,
            who: str,
        ) -> int:
            seen_views.append((who, view.clock, view.sub))
            return orig_jitter(base_val, view, who)

        pre_elapse_sub = 0
        random.seed(2026)
        with (
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
            mock.patch.object(
                hunger_plugin, "jitter_growth", side_effect=_spy_jitter
            ),
        ):
            while core.clock() == base:
                pre_elapse_sub = core.instant()[1]
                core.step()
        after = core.world().snapshot_with_index()
        return (
            {cid: hunger.get(cid, after) for cid in (0, *npc_ids)},
            random.getstate(),
            pre_elapse_sub,
            seen_views,
        )

    def test_toggling_and_reordering_plugins_or_npcs_never_shifts_hunger_roll(
        self,
    ) -> None:
        """开关或重排无关插件及增删其他角色时，饥饿增长与无关全局 random 抽样均互不偏移"""
        prev = contract.active_plugins()
        prev_reads = {p.id: contract.legacy_reads_of(p.id) for p in prev}
        self.addCleanup(self._restore_session, prev, prev_reads)

        alpha = contract.Plugin("alpha_noise")
        zeta = contract.Plugin("zeta_noise")

        def _noisy_global_and_keyed_beat(
            view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            random.randint(1, 1000)
            if isinstance(view, contract.View):
                view.rng("noise", beat.who).randint(1, 1000)
            return ()

        self.addCleanup(
            clock_beat_registry.unregister_beat, "test.slice2b.alpha"
        )
        self.addCleanup(
            clock_beat_registry.unregister_beat, "test.slice2b.zeta"
        )

        baseline, base_rng, _, _ = self._run_elapse_step(npc_ids=(1,))
        clock_beat_registry.register_beat(
            "test.slice2b.alpha", _noisy_global_and_keyed_beat, owner=alpha.id
        )
        with_alpha, alpha_rng, _, _ = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(alpha,)
        )
        clock_beat_registry.register_beat(
            "test.slice2b.zeta", _noisy_global_and_keyed_beat, owner=zeta.id
        )
        with_both, _, _, _ = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(alpha, zeta)
        )
        clock_beat_registry.unregister_beat("test.slice2b.alpha")
        clock_beat_registry.unregister_beat("test.slice2b.zeta")
        clock_beat_registry.register_beat(
            "test.slice2b.zeta", _noisy_global_and_keyed_beat, owner=zeta.id
        )
        clock_beat_registry.register_beat(
            "test.slice2b.alpha", _noisy_global_and_keyed_beat, owner=alpha.id
        )
        reordered, _, _, _ = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(zeta, alpha)
        )
        clock_beat_registry.unregister_beat("test.slice2b.alpha")
        clock_beat_registry.unregister_beat("test.slice2b.zeta")
        extra_npc, _, _, _ = self._run_elapse_step(npc_ids=(1, 2, 3))

        self.assertEqual(with_alpha, baseline)
        self.assertEqual(with_both, baseline)
        self.assertEqual(reordered, baseline)
        self.assertEqual(extra_npc[0], baseline[0])
        self.assertEqual(extra_npc[1], baseline[1])
        self.assertNotEqual(alpha_rng, base_rng)

        self.world.reset()
        self.world.chara(0, "博士")
        base_dt = game_time.now()
        behave(0, constant.Behavior.WAIT, start_time=base_dt, duration=5)
        core.reset_state(kernel_data.reprojected(core.world()))
        with kernel_data.scratch():
            playthrough.set_setting(playthrough.DIFFICULTY, 12, 0)
            hunger.set(0, num.Num(0))
            random.seed(4242)
            before_state = random.getstate()
            start_min = game_time.minutes(base_dt)
            beat = clock_beat_registry.CharacterBeat(
                "0", start_min, start_min + 5, 5, False
            )
            changes = hunger_plugin.growth_beat(
                contract.view(hunger_plugin.PLUGIN.id), beat
            )
            contract.commit_changes(
                core.world(), changes, {hunger_plugin.PLUGIN.id: 0}
            )
            self.assertEqual(random.getstate(), before_state)
            self.assertGreater(hunger.get(0), 0)

    def test_prior_same_clock_steps_never_shift_next_elapse_hunger_roll(
        self,
    ) -> None:
        """同分钟前置事件或新增角色步数抬高 sub 后，下一步 TimeElapse 仍以 sub=0 隔离饥饿浮动"""
        prev = contract.active_plugins()
        prev_reads = {p.id: contract.legacy_reads_of(p.id) for p in prev}
        self.addCleanup(self._restore_session, prev, prev_reads)

        global_ev = contract.Plugin("slice2b_global_ev")
        global_fired = global_ev.global_field(
            "fired", contract.ValueKind.BOOL, False
        )

        def _fire_global(
            view: contract.View, _data: object
        ) -> contract.Changes:
            random.randint(1, 1000)
            return (global_fired.set(True),)

        global_ev.event(
            "once",
            watch=(global_fired,),
            priority=20,
            trigger=lambda tv: "go" if not tv.get(global_fired) else None,
            handler=_fire_global,
        )

        per_npc = contract.Plugin("slice2b_per_npc_ev")
        npc_done = per_npc.character_field(
            "done", contract.ValueKind.BOOL, False
        )
        per_npc.event(
            "per_chara",
            watch=(npc_done,),
            priority=10,
            scope="per-protagonist",
            trigger=lambda tv, who: who if not tv.get(npc_done, who) else None,
            handler=lambda view, who: (npc_done.set(who, True),),
        )

        base_clock = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        elapse_clock = base_clock + 5

        base_h, base_rng, sub_base, seen_base = self._run_elapse_step(
            npc_ids=(1,)
        )
        ev_h, ev_rng, sub_ev, seen_ev = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(global_ev,)
        )
        n1_h, _, sub_n1, seen_n1 = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(per_npc,)
        )
        n3_h, _, sub_n3, seen_n3 = self._run_elapse_step(
            npc_ids=(1, 2, 3), extra_plugins=(per_npc,)
        )
        both_h, _, sub_both, seen_both = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(global_ev, per_npc)
        )
        reord_h, _, sub_reord, seen_reord = self._run_elapse_step(
            npc_ids=(1,), extra_plugins=(per_npc, global_ev)
        )

        self.assertEqual(
            (sub_base, sub_ev, sub_n1, sub_both, sub_reord, sub_n3),
            (0, 1, 2, 3, 3, 4),
        )
        for seen in (
            seen_base,
            seen_ev,
            seen_n1,
            seen_n3,
            seen_both,
            seen_reord,
        ):
            self.assertTrue(seen)
            self.assertEqual(
                {(clk, sub) for _, clk, sub in seen}, {(elapse_clock, 0)}
            )
        self.assertEqual(ev_h, base_h)
        self.assertEqual(n1_h, base_h)
        self.assertEqual(both_h, base_h)
        self.assertEqual(reord_h, base_h)
        self.assertEqual(n3_h[0], base_h[0])
        self.assertEqual(n3_h[1], base_h[1])
        self.assertNotEqual(ev_rng, base_rng)

    def test_time_stop_hunger_roll_isolated_and_varies_by_sub(self) -> None:
        """时停名义结算经键控随机流抽饥饿浮动，不消耗全局 random 且随步次 sub 独立演化"""
        prev = contract.active_plugins()
        prev_reads = {p.id: contract.legacy_reads_of(p.id) for p in prev}
        self.addCleanup(self._restore_session, prev, prev_reads)

        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        self.world.chara(0, "博士")
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        contract.mount_plugins(
            (hunger_plugin.PLUGIN,),
            legacy_reads={
                hunger_plugin.PLUGIN.id: (hunger_plugin.NEEDS_LEGACY_KEY,)
            },
        )

        def _run_time_stop_step(
            sub_seed: int,
        ) -> tuple[num.Num, num.Num, tuple[object, object]]:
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
                        contract.SAVE_SEED_KEY: sub_seed,
                    },
                )
            )
            kernel_data.set_world(modes.set_time_stop, True)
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
            )
            kernel_data.put(hunger.set, 0, num.Num(0))
            from Script.Design import handle_npc_ai

            random.seed(555)
            before_rng = random.getstate()
            with (
                mock.patch.object(character_behavior, "end_action"),
                mock.patch.object(character_behavior, "player_after_end"),
                mock.patch.object(handle_npc_ai, "before_pick"),
                mock.patch.object(
                    handle_npc_ai, "early_end", return_value=False
                ),
            ):
                core.step()
                after_sub0 = hunger.get(0)
                with core.world().transaction():
                    core.world().set_action("0", ts_act)
                    hunger.set(0, num.Num(0))
                core.step()
                after_sub1 = hunger.get(0)
            return after_sub0, after_sub1, (before_rng, random.getstate())

        expected_pct0 = contract.KeyedRng.derived(
            9001, base, 0, "hunger", hunger_plugin.JITTER_TAG, "0"
        ).randint(hunger_plugin.JITTER_LOW, hunger_plugin.JITTER_HIGH)
        expected_pct1 = contract.KeyedRng.derived(
            9001, base, 1, "hunger", hunger_plugin.JITTER_TAG, "0"
        ).randint(hunger_plugin.JITTER_LOW, hunger_plugin.JITTER_HIGH)

        got0, got1, (rng_before, rng_after) = _run_time_stop_step(9001)
        self.assertEqual(got0, num.Num((5 * 7500 * expected_pct0) // 100))
        self.assertEqual(got1, num.Num((5 * 7500 * expected_pct1) // 100))
        self.assertEqual(rng_after, rng_before)

    def test_save_seed_new_game_roundtrip_and_legacy_fallback(self) -> None:
        """new_game 写入并持久化 kernel.save_seed，v36 编解码无损往返，旧档缺省确定性回退 0"""
        self.assertTrue(schema.default_schema().has(contract.SAVE_SEED_KEY))
        self.assertEqual(
            schema.default_schema().table(contract.SAVE_SEED_KEY).scope,
            "global",
        )

        random.seed(314159)
        expected_seed = random.getrandbits(63)
        random.seed(314159)
        core.load(())
        kernel_state.new_game(100)
        live = core.world()
        self.assertEqual(
            live.get_table(None, contract.SAVE_SEED_KEY), expected_seed
        )

        encoded = kernel_state.encode_world(live)
        self.assertEqual(encoded["version"], upgrade.CURRENT)
        self.assertEqual(upgrade.CURRENT, 36)
        self.assertEqual(encoded["data"][contract.SAVE_SEED_KEY], expected_seed)

        decoded = kernel_state.decode_world(encoded, tagged=True)
        self.assertEqual(
            decoded.get_table(None, contract.SAVE_SEED_KEY), expected_seed
        )
        core.reset_world(decoded)
        self.assertEqual(
            contract.view("hunger").rng(hunger_plugin.JITTER_TAG, "1").seed,
            contract.KeyedRng.derived(
                expected_seed, 100, 0, "hunger", hunger_plugin.JITTER_TAG, "1"
            ).seed,
        )

        preset = core.World(schema.default_schema(), clock=100)
        preset.set_table(None, contract.SAVE_SEED_KEY, 424242)
        kernel_state.new_game(100, preset)
        self.assertEqual(
            core.world().get_table(None, contract.SAVE_SEED_KEY), 424242
        )

        legacy_encoded = dict(encoded)
        legacy_data = dict(encoded["data"])
        legacy_data.pop(contract.SAVE_SEED_KEY, None)
        legacy_encoded["data"] = legacy_data
        legacy_world = kernel_state.decode_world(legacy_encoded, tagged=True)
        self.assertFalse(legacy_world.has_table(None, contract.SAVE_SEED_KEY))
        core.reset_world(legacy_world)
        self.assertEqual(
            contract.view("hunger").rng(hunger_plugin.JITTER_TAG, "1").seed,
            contract.KeyedRng.derived(
                0, 100, 0, "hunger", hunger_plugin.JITTER_TAG, "1"
            ).seed,
        )
