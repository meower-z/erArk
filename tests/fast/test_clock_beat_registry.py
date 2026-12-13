"""
plugins.clock_beat_registry 角色时间流逝节拍登记表与 time_hooks 接入测试
=============================================================
验证 CharacterBeat 与 overlap_minutes 边界约束、BeatRegistry 按会话活跃归属就地重建与卸载隔离、
纯 SyntheticView 收集、以及常规 TimeElapse 与时停 settle_time_stop_action 两条路径上的真实联动。
"""

from __future__ import annotations

import datetime
from pathlib import Path
import types
from typing import Any, cast
from unittest import mock

from immutables import Map

from plugins import clock_beat_registry
from Script.Core import constant, num
from Script.Design import character_behavior, game_time
from Script.Kernel import contract, core
from Script.Modules import backend_load_order
from Script.Modules.domains import activity, modes
from Script.Modules.gameplay_resolution import (
    intent,
    time_hooks,
)
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginManifest,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PythonComponent,
)
from Script.Settle import realtime_settle
from tests import kernel_data
from tests.fast.base import FastTestCase


class ClockBeatUnitTest(FastTestCase):
    """纯单元校验：无需启动内核的边界校验、顺序重建与 SyntheticView 收集"""

    def test_overlap_minutes_handles_edge_windows(self) -> None:
        """区间重叠计算覆盖缺失起点、零时长、不相交、部分重叠与全包含。"""
        self.assertEqual(clock_beat_registry.overlap_minutes(None, 10, 0, 5), 0)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 0, 10, 20), 0)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, -5, 10, 20), 0)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 10, 20, 20), 0)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 10, 25, 30), 0)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 10, 5, 15), 5)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 10, 12, 18), 6)
        self.assertEqual(clock_beat_registry.overlap_minutes(10, 10, 5, 25), 10)

    def test_character_beat_validates_inputs(self) -> None:
        """非法角色键、倒置时间窗或负活动时长在构造边界立即报错。"""
        with self.assertRaises(ValueError):
            clock_beat_registry.CharacterBeat("", 0, 5, 5)
        with self.assertRaises(ValueError):
            clock_beat_registry.CharacterBeat("0", -1, 5, 5)
        with self.assertRaises(ValueError):
            clock_beat_registry.CharacterBeat("0", 10, 5, 0)
        with self.assertRaises(ValueError):
            clock_beat_registry.CharacterBeat("0", 5, 10, -1)

    def test_registry_rebuilds_in_active_owner_order_and_collects_synthetic(
        self,
    ) -> None:
        """独立登记表按活跃归属顺序重建并可通过 SyntheticView 纯函数式收集变更。"""
        reg = clock_beat_registry.BeatRegistry()
        plugin_a = contract.Plugin("alpha")
        counter_a = plugin_a.character_field(
            "alpha.score", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("beta")
        counter_b = plugin_b.character_field(
            "beta.score", contract.ValueKind.INT, default=0
        )

        reg.register(
            "beta.tick",
            lambda view, beat: (counter_b.add(beat.who, beat.active_minutes),),
            owner="beta",
        )
        reg.register(
            "alpha.tick",
            lambda view, beat: (
                counter_a.add(beat.who, beat.active_minutes * 2),
            ),
            owner="alpha",
        )
        self.assertEqual(reg.beat_names(), ())

        reg.rebuild(("alpha", "beta"))
        self.assertEqual(reg.beat_names(), ("alpha.tick", "beta.tick"))

        view = contract.SyntheticView(clock=100, characters={"0": {}})
        beat = clock_beat_registry.CharacterBeat(
            "0", 95, 100, 5, time_stop=False
        )
        changes = reg.collect_beat(view, beat)
        self.assertEqual(
            changes,
            (counter_a.add("0", 10), counter_b.add("0", 5)),
        )

        reg.rebuild(("beta",))
        self.assertEqual(reg.beat_names(), ("beta.tick",))

        reg.unregister("beta.tick")
        self.assertEqual(reg.beat_names(), ())

    def test_beats_run_by_phase_then_owner_then_registration(self) -> None:
        """节拍按 phase 升序、再按会话活跃归属序、最后按同归属登记序执行并校验 phase 类型。"""

        def emit(name: str) -> clock_beat_registry.BeatHandler:
            return lambda _v, _b: (contract.emit(name),)

        reg = clock_beat_registry.BeatRegistry()
        reg.register("late", emit("late"), owner="beta", phase=1)
        reg.register("z", emit("z"), owner="alpha")
        reg.register("a", emit("a"), owner="alpha", phase=0)
        reg.register("mid", emit("mid"), owner="beta")
        reg.rebuild(("beta", "alpha"))
        reg.register("early", emit("early"), owner="alpha", phase=-1)
        view = contract.SyntheticView(clock=10, characters={"0": {}})
        beat = clock_beat_registry.CharacterBeat("0", 5, 10, 5)
        order = ("early", "mid", "z", "a", "late")
        self.assertEqual(reg.beat_names(), order)
        self.assertEqual(
            reg.collect_beat(view, beat),
            tuple(map(contract.emit, order)),
        )
        reg.register("late", emit("late"), owner="beta", phase=-2)
        self.assertEqual(reg.beat_names(), ("late", "early", "mid", "z", "a"))
        for bad_phase in (True, 1.5, "1"):
            with self.assertRaises(TypeError):
                reg.register(
                    "bad_phase",
                    emit("bad_phase"),
                    owner="alpha",
                    phase=cast(Any, bad_phase),
                )

    def test_invalid_handler_return_raises_type_error(self) -> None:
        """节拍处理函数未返回 tuple[Change, ...] 时在收集边界抛出 TypeError。"""
        reg = clock_beat_registry.BeatRegistry()
        bad_handler = cast(clock_beat_registry.BeatHandler, lambda _v, _b: [])
        reg.register("bad", bad_handler, owner="alpha")
        reg.rebuild(("alpha",))
        view = contract.SyntheticView(clock=10, characters={"0": {}})
        beat = clock_beat_registry.CharacterBeat("0", 5, 10, 5)
        with self.assertRaises(TypeError):
            reg.collect_beat(view, beat)

    def test_clock_beat_registry_module_stays_within_infra_boundary(
        self,
    ) -> None:
        """clock_beat_registry 仅绑定 Script.Kernel.contract 与标准库，不引入任何玩法模块。"""
        imported_scripts = [
            val.__name__
            for val in vars(clock_beat_registry).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported_scripts, ["Script.Kernel.contract"])


class ClockBeatSessionAndTimeHooksTest(FastTestCase):
    """集成校验：会话重建、卸载/回滚隔离、常规 TimeElapse 与时停名义结算"""

    legacy = time_hooks.LEGACY_REALTIME_SETTLE_BEAT
    post = time_hooks.LEGACY_REALTIME_POST_SETTLE_BEAT

    def tearDown(self) -> None:
        clock_beat_registry.unregister_beat("test.contract.beat")
        clock_beat_registry.unregister_beat("test.rollback.beat")
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_session_rebuild_across_core_load_mount_and_rollback(self) -> None:
        """core.load、on_load 回滚、mount_plugins 与 unmount_plugins 均准确重建节拍表。"""
        core.load(())
        self.assertNotIn(self.legacy, clock_beat_registry.beat_names())
        self.assertNotIn(self.post, clock_beat_registry.beat_names())

        core.load((time_hooks,))
        loaded = clock_beat_registry.beat_names()
        self.assertIn(self.legacy, loaded)
        self.assertIn(self.post, loaded)

        bad_mod = types.ModuleType("test_clock_beat_registry_bad_mod")

        def _fail_load() -> None:
            raise RuntimeError("boom")

        _fail_load.__module__ = bad_mod.__name__
        core.on_load(_fail_load)
        clock_beat_registry.register_beat(
            "test.rollback.beat",
            lambda _v, _b: (),
            owner=bad_mod.__name__,
        )
        with self.assertRaises(RuntimeError):
            core.load((time_hooks, bad_mod))
        self.assertEqual(clock_beat_registry.beat_names(), loaded)

        plugin = contract.Plugin("demo_beat")
        clock_beat_registry.register_beat(
            "test.contract.beat",
            lambda _v, _b: (),
            owner=plugin.id,
        )
        self.assertNotIn("test.contract.beat", clock_beat_registry.beat_names())

        contract.mount_plugins((plugin,))
        self.assertEqual(
            clock_beat_registry.beat_names(),
            (self.legacy, "test.contract.beat", self.post),
        )

        contract.unmount_plugins()
        self.assertEqual(
            clock_beat_registry.beat_names(),
            (self.legacy, self.post),
        )

        core.unload()
        self.assertEqual(clock_beat_registry.beat_names(), ())

    def test_plugin_session_enter_and_leave_rebuilds_contract_beat(
        self,
    ) -> None:
        """PluginSession.enter_session / leave_session 切换契约插件时自动启停其节拍。"""
        plugin = contract.Plugin("session_beat")
        clock_beat_registry.register_beat(
            "test.contract.beat",
            lambda _v, _b: (),
            owner=plugin.id,
        )
        fake_mod = types.ModuleType("fake_session_beat_mod")
        cast(Any, fake_mod).PLUGIN = plugin

        reg = PluginRegistry()
        cat = ManifestCatalog()
        manifest = PluginManifest(
            id=plugin.id,
            kind="gameplay",
            version="0.1.0",
            display_name="Session Beat",
            root=Path("."),
            python=PythonComponent(
                package=fake_mod.__name__,
                entry=f"{fake_mod.__name__}:PLUGIN",
            ),
            default_enabled=True,
        )
        cat.register(manifest)
        spec = manifest.to_optional_spec()
        self.assertIsNotNone(spec)
        assert spec is not None
        reg.register(spec)
        session = PluginSession(registry=reg, catalog=cat)
        session.enter_session(
            (time_hooks,),
            selection=PluginSelection(enabled={plugin.id: True}),
            importer=lambda name: fake_mod,
        )
        self.assertEqual(
            clock_beat_registry.beat_names(),
            (self.legacy, "test.contract.beat", self.post),
        )

        session.leave_session((time_hooks,))
        self.assertEqual(
            clock_beat_registry.beat_names(),
            (self.legacy, self.post),
        )

    def test_contract_beat_fires_in_normal_elapse_and_time_stop(self) -> None:
        """挂载的契约节拍与旧 realtime_settle 在常规 TimeElapse 与时停结算中均按序触发。"""
        plugin = contract.Plugin("beat_probe")
        acc = plugin.character_field(
            "beat_probe.minutes",
            contract.ValueKind.INT,
            default=0,
            min_value=0,
        )
        observed: list[tuple[clock_beat_registry.CharacterBeat, int]] = []

        def _probe_beat(
            view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            roll = (
                view.rng("probe", beat.who).randint(1, 100)
                if isinstance(view, contract.View)
                else 0
            )
            observed.append((beat, roll))
            return (acc.add(beat.who, beat.active_minutes),)

        clock_beat_registry.register_beat(
            "test.contract.beat", _probe_beat, owner=plugin.id
        )

        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        npc_id = self.world.chara(1, "干员").cid
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        contract.mount_plugins((plugin,))

        p_act = core.Action(
            "0",
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 10},
            base,
            10,
        )
        n_act = core.Action(
            str(npc_id),
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 10},
            base,
            10,
        )
        characters = Map(
            {
                "0": core.Character(
                    p_act,
                    (
                        core.world().character_data("0")
                        if core.world().has_character("0")
                        else core.EMPTY_DATA
                    ),
                ),
                str(npc_id): core.Character(
                    n_act,
                    (
                        core.world().character_data(str(npc_id))
                        if core.world().has_character(str(npc_id))
                        else core.EMPTY_DATA
                    ),
                ),
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                    contract.SAVE_SEED_KEY: 42,
                },
            )
        )
        for cid in (0, npc_id):
            kernel_data.set_world(
                activity.set_behavior,
                cid,
                behavior_id=constant.Behavior.WAIT,
                start_time=start_dt,
                duration=10,
            )
            kernel_data.set_needs(
                cid,
                hit=num.from_int(100),
                hit_max=100,
                mana=num.from_int(100),
                mana_max=100,
                sanity=num.from_int(100),
            )

        legacy_calls: list[tuple[int, int, int]] = []

        def _spy_legacy(
            cid: int, now_dt: datetime.datetime, since_dt: datetime.datetime
        ) -> None:
            legacy_calls.append(
                (cid, game_time.minutes(since_dt), game_time.minutes(now_dt))
            )

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(
                realtime_settle, "character_aotu_change_value", _spy_legacy
            ),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(character_behavior, "end_action"),
            mock.patch.object(character_behavior, "player_after_end"),
            mock.patch.object(handle_npc_ai, "before_pick"),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()
            self.assertEqual(
                legacy_calls,
                [(0, base, base + 5), (npc_id, base, base + 5)],
            )
            self.assertEqual(
                [b for b, _ in observed],
                [
                    clock_beat_registry.CharacterBeat(
                        "0", base, base + 5, 5, False
                    ),
                    clock_beat_registry.CharacterBeat(
                        str(npc_id), base, base + 5, 5, False
                    ),
                ],
            )
            self.assertEqual(
                core.world().get_table("0", "beat_probe.minutes"), 5
            )
            self.assertEqual(
                core.world().get_table(str(npc_id), "beat_probe.minutes"), 5
            )

            observed.clear()
            legacy_calls.clear()
            now = core.world().clock
            kernel_data.set_world(modes.set_time_stop, True)
            kernel_data.set_world(
                activity.set_behavior,
                0,
                behavior_id=constant.Behavior.WAIT,
                start_time=game_time.at(now),
                duration=7,
            )
            ts_act = core.Action(
                "0",
                intent.action_id_for(constant.Behavior.WAIT),
                {"behavior_id": constant.Behavior.WAIT, "minutes": 7},
                now,
                0,
            )
            core.reset_state(
                core.GameState(
                    now,
                    core.world()
                    .snapshot()
                    .characters.set(
                        "0",
                        core.Character(
                            ts_act, core.world().character_data("0")
                        ),
                    ),
                    core.world().global_data(),
                )
            )
            core.step()
            self.assertEqual(legacy_calls, [(0, now, now + 7)])
            self.assertEqual(
                [b for b, _ in observed],
                [clock_beat_registry.CharacterBeat("0", now, now + 7, 7, True)],
            )
            self.assertEqual(
                core.world().get_table("0", "beat_probe.minutes"), 12
            )

    def test_session_activation_consistency_and_dedup(self) -> None:
        reg = clock_beat_registry.BeatRegistry()
        reg.register("beat_a", lambda _v, _b: (), owner="mod_a")
        reg.rebuild(("mod_a", "mod_a", "mod_b"))
        self.assertEqual(reg.beat_names(), ("beat_a",))

        seen: list[tuple[str, ...]] = []
        contract.on_activate(seen.append)
        try:
            self.assertEqual(seen[-1], contract.active_owners())
            self.assertNotIn("Script.Kernel.core", seen[-1])
            dup_mod = types.ModuleType("clock_beat_registry_dup_mod")
            core.load((dup_mod, dup_mod))
            self.assertEqual(seen[-1], contract.active_owners())
            self.assertEqual(seen[-1].count("clock_beat_registry_dup_mod"), 1)
            self.assertNotIn("Script.Kernel.core", seen[-1])
            probe = contract.Plugin("activation_probe", schema_version=1)
            contract.mount_plugins((probe,))
            self.assertEqual(seen[-1], contract.active_owners())
            self.assertNotIn("Script.Kernel.core", seen[-1])
            contract.unmount_plugins()
            self.assertEqual(seen[-1], contract.active_owners())
            self.assertNotIn("Script.Kernel.core", seen[-1])
        finally:
            contract._SESSION_ACTIVATION._listeners.remove(seen.append)

    def test_contract_view_flushes_idle_writes_and_marks_trigger_untracked(
        self,
    ) -> None:
        from Script.Kernel.world_views import UNTRACKED, Slot

        probe = contract.Plugin("view_flush_probe", schema_version=1)
        counter = probe.global_field("count", contract.ValueKind.INT, 0)
        contract.mount_plugins((probe,))
        self.addCleanup(contract.unmount_plugins)
        core.reset_state(core.GameState(100, Map(), Map()))
        contract.submit((counter.set(7),))
        self.assertEqual(contract.view(probe.id).get(counter), 7)

        reads: set[Slot] = set()
        raw_view = core.world().read_only_view(reads=reads)
        prev = core._world_rt._active_world_view
        core._world_rt._active_world_view = raw_view
        try:
            _ = contract.view(probe.id).get(counter)
        finally:
            core._world_rt._active_world_view = prev
        self.assertIn(UNTRACKED, reads)
