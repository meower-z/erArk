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

    def test_beats_run_by_phase_then_registration(self) -> None:
        order: list[str] = []

        def record(name: str) -> clock_beat_registry.BeatHandler:
            return lambda _v, _b: order.append(name)

        reg = clock_beat_registry.BeatRegistry()
        reg.register("late", record("late"), owner="beta", phase=1)
        reg.register("mid", record("mid"), owner="beta")
        reg.register("z", record("z"), owner="alpha")
        reg.register("a", record("a"), owner="alpha", phase=0)
        reg.register("early", record("early"), owner="alpha", phase=-1)
        beat = clock_beat_registry.CharacterBeat("0", 5, 10, 5)
        reg.run_character_beat(contract.WriteHandle(core.world()), beat)
        self.assertEqual(order, ["early", "mid", "z", "a", "late"])
        reg.register("late", record("late"), owner="beta", phase=-2)
        self.assertEqual(reg.beat_names(), ("late", "early", "mid", "z", "a"))
        reg.unregister("mid")
        self.assertEqual(reg.beat_names(), ("late", "early", "z", "a"))
        for bad_phase in (True, 1.5, "1"):
            with self.assertRaises(TypeError):
                reg.register(
                    "bad_phase",
                    record("bad_phase"),
                    owner="alpha",
                    phase=cast(Any, bad_phase),
                )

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
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def test_legacy_and_plugin_beats_ordered_by_phase(self) -> None:
        """旧版主节拍（phase=-1）、插件节拍（phase=0）与收尾节拍（phase=1）按阶段有序。"""
        names = clock_beat_registry.beat_names()
        self.assertIn(self.legacy, names)
        self.assertIn(self.post, names)
        self.assertLess(names.index(self.legacy), names.index(self.post))

        clock_beat_registry.register_beat(
            "test.contract.beat",
            lambda _v, _b: None,
            owner="demo_beat",
        )
        updated = clock_beat_registry.beat_names()
        self.assertLess(
            updated.index(self.legacy), updated.index("test.contract.beat")
        )
        self.assertLess(
            updated.index("test.contract.beat"), updated.index(self.post)
        )

    def test_plugin_session_startup_mounts_contract_beat(
        self,
    ) -> None:
        """PluginSession 启动装载契约插件时按阶段顺序激活其节拍。"""
        plugin = contract.Plugin("session_beat")
        clock_beat_registry.register_beat(
            "test.contract.beat",
            lambda _v, _b: None,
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
        names = clock_beat_registry.beat_names()
        self.assertIn("test.contract.beat", names)
        self.assertLess(
            names.index(self.legacy), names.index("test.contract.beat")
        )
        self.assertLess(
            names.index("test.contract.beat"), names.index(self.post)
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
            handle: contract.WriteHandle,
            beat: clock_beat_registry.CharacterBeat,
        ) -> None:
            roll = handle.rng("probe", beat.who).randint(1, 100)
            observed.append((beat, roll))
            handle.add(acc, beat.active_minutes, beat.who)

        legacy_beats = {
            name: item
            for name, item in clock_beat_registry._REGISTRY._entries.items()
            if item[1].owner == time_hooks.__name__
        }
        self.addCleanup(clock_beat_registry._REGISTRY._refresh)
        self.enterContext(
            mock.patch.dict(
                clock_beat_registry._REGISTRY._entries,
                legacy_beats,
                clear=True,
            )
        )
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
