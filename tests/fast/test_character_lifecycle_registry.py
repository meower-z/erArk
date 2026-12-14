from __future__ import annotations

import datetime
from pathlib import Path
import types
from typing import Any, cast

from plugins import character_lifecycle_registry as cl_reg
from plugins import hunger as hunger_plugin
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Kernel.state import frozen_action
from Script.Modules.domains import roster
from Script.Modules.gameplay_resolution import roster_lifecycle_service as svc
from Script.Modules.gameplay_resolution import time_hooks
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginManifest,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PythonComponent,
)
from Script.Modules.tk_ui import player_pick
from tests import kernel_data
from tests.fast.base import FastTestCase


def _noop(
    _handle: contract.WriteHandle,
    _ctx: cl_reg.CharacterLifecycleContext,
) -> None:
    pass


class CharacterLifecycleRegistryUnitTest(FastTestCase):
    def test_validates_context_and_registration(self) -> None:
        for bad_who in ("", cast(str, 1), cast(str, None)):
            with self.assertRaises(ValueError):
                cl_reg.CharacterLifecycleContext(bad_who)

        self.assertEqual(
            [attr for attr in dir(cl_reg) if attr.startswith("PHASE")], []
        )

        reg = cl_reg.CharacterLifecycleRegistry()
        bad_h = cast(cl_reg.CharacterLifecycleHandler, 123)
        for err, fn in (
            (ValueError, lambda: reg.register("", _noop, phase="c", owner="a")),
            (ValueError, lambda: reg.register("a", _noop, phase="", owner="a")),
            (TypeError, lambda: reg.register("a", bad_h, phase="c", owner="a")),
            (ValueError, lambda: reg.register("a", _noop, phase="c", owner="")),
            (
                TypeError,
                lambda: reg.register(
                    "a", _noop, phase="c", owner="a", order=cast(int, True)
                ),
            ),
            (ValueError, lambda: reg.active_hooks("")),
            (ValueError, lambda: reg.unregister("")),
            (ValueError, lambda: reg.unregister("a", owner="")),
        ):
            with self.assertRaises(err):
                fn()

        handle = contract.WriteHandle(core.world())
        ctx = cl_reg.CharacterLifecycleContext(who="1")
        bad_ctx = cast(cl_reg.CharacterLifecycleContext, "1")
        self.assertEqual(reg.active_hooks("unused"), ())
        reg.run_phase("unused", handle, ctx)
        with self.assertRaises(ValueError):
            reg.run_phase("", handle, ctx)
        with self.assertRaises(TypeError):
            reg.run_phase("unused", handle, bad_ctx)

    def test_orders_deterministically_by_order_registration_and_phase(
        self,
    ) -> None:
        reg = cl_reg.CharacterLifecycleRegistry()
        calls: list[tuple[str, object]] = []
        reg.register(
            "l.first",
            lambda _h, c: calls.append((c.who, c.payload)),
            phase="enter",
            owner="l",
            order=10,
        )
        reg.register("l.last", _noop, phase="enter", owner="l", order=30)
        reg.register(
            "b.tie",
            lambda _h, c: calls.append(("tie", c.who)),
            phase="enter",
            owner="beta",
            order=20,
        )
        reg.register(
            "a.enter",
            lambda _h, c: calls.append(("enter", c.who)),
            phase="enter",
            owner="alpha",
            order=20,
        )
        reg.register(
            "b.leave",
            lambda _h, c: calls.append(("leave", c.who)),
            phase="leave",
            owner="beta",
            order=15,
        )
        reg.register("c.custom", _noop, phase="custom", owner="alpha", order=1)

        with self.assertRaises(ValueError):
            reg.register("l.first", _noop, phase="enter", owner="other_mod")
        with self.assertRaises(ValueError):
            reg.register("b.tie", _noop, phase="leave", owner="alpha")

        self.assertEqual(
            reg.hook_names(),
            ("c.custom", "l.first", "b.tie", "a.enter", "l.last", "b.leave"),
        )

        handle = contract.WriteHandle(core.world())
        ctx = cl_reg.CharacterLifecycleContext(who="1", payload="meta")
        reg.run_phase("enter", handle, ctx)
        self.assertEqual(calls, [("1", "meta"), ("tie", "1"), ("enter", "1")])
        reg.run_phase("leave", handle, ctx)
        reg.run_phase("custom", handle, ctx)
        self.assertEqual(calls[-1], ("leave", "1"))

        reg.register("a.enter", _noop, phase="leave", owner="alpha", order=5)
        self.assertEqual(reg.hook_names("leave"), ("a.enter", "b.leave"))
        self.assertEqual(
            reg.hook_names("enter"), ("l.first", "b.tie", "l.last")
        )

        reg.unregister("b.tie", owner="alpha")
        self.assertIn("b.tie", reg.hook_names("enter"))
        reg.unregister("b.tie", owner="beta")
        self.assertNotIn("b.tie", reg.hook_names("enter"))

    def test_nested_phase_writes_survive_later_failure(self) -> None:
        plugin = contract.Plugin("lifecycle_probe")
        meter = plugin.character_field("meter", contract.ValueKind.INT, 0)
        self.world.chara(0)
        self.world.chara(1)
        before = core.state()
        contract.mount_plugins((plugin,))
        self.addCleanup(contract.mount_plugins, ())
        core.reset_state(before)
        handle = contract.WriteHandle(core.world())
        reg = cl_reg.CharacterLifecycleRegistry()
        ctx = cl_reg.CharacterLifecycleContext("1")

        def enter(
            h: contract.WriteHandle, c: cl_reg.CharacterLifecycleContext
        ) -> None:
            h.set(meter, 7, c.who)
            reg.run_phase("nested", h, c)
            self.assertEqual(h.get(meter, c.who), 8)

        def fail(
            h: contract.WriteHandle, c: cl_reg.CharacterLifecycleContext
        ) -> None:
            self.assertEqual(h.get(meter, c.who), 8)
            h.set(meter, 9, c.who)
            raise RuntimeError("phase aborted")

        reg.register("enter", enter, phase="main", owner=plugin.id)
        reg.register(
            "increment",
            lambda h, c: h.add(meter, 1, c.who),
            phase="nested",
            owner=plugin.id,
        )
        reg.register("fail", fail, phase="main", owner=plugin.id)
        with self.assertRaises(RuntimeError):
            reg.run_phase("main", handle, ctx)
        self.assertEqual(handle.get(meter, "1"), 9)

    def test_character_lifecycle_registry_stays_within_infra_boundary(
        self,
    ) -> None:
        """character_lifecycle_registry 仅绑定 Script.Kernel.contract 与标准库。"""
        imported = [
            val.__name__
            for val in vars(cl_reg).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported, ["Script.Kernel.contract"])


class CharacterLifecycleSessionAndBridgeTest(FastTestCase):
    """集成校验：会话重建、回滚隔离与 roster_lifecycle_service 上下线联动"""

    def tearDown(self) -> None:
        for name in (
            "test.lifecycle.on_hook",
            "test.lifecycle.off_hook",
        ):
            cl_reg.unregister_hook(name)
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def _replay_pick(self, chosen: player_pick.Chosen) -> None:
        data = cast(Any, frozen_action(chosen.action).action_data)
        with kernel_data.writing():
            core.replay_pick_draft(data["effects"], data["interrupts"])

    def _mount_arrival_hook(self) -> contract.CharacterField:
        plugin = contract.Plugin("arrival_probe")
        arrivals = plugin.character_field("arrivals", contract.ValueKind.INT, 0)
        cl_reg.register_hook(
            "test.lifecycle.on_hook",
            lambda h, ctx: h.add(arrivals, 1, ctx.who),
            phase=svc.PHASE_ON_LINE,
            owner=plugin.id,
        )
        self.world.chara(0, "0")
        self.world.chara(1, "1")
        with kernel_data.writing():
            svc.chara_off_line(1)
        before = core.state()
        contract.mount_plugins((plugin,))
        core.reset_state(before)
        return arrivals

    def test_pick_parks_arrival_change_when_operator_leaves_again(self) -> None:
        arrivals = self._mount_arrival_hook()
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("panel MANAGE_BASEMENT"),
        ):
            svc.chara_on_line(1, game_time.now())
            svc.chara_off_line(1)

        self._replay_pick(chosen.exception)
        self.assertFalse(roster.has(1))
        with kernel_data.writing():
            roster.add(1)
        self.assertEqual(contract.ReadView(core.world()).get(arrivals, "1"), 1)

    def test_pick_replays_two_arrivals_of_one_operator(self) -> None:
        arrivals = self._mount_arrival_hook()
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("panel MANAGE_BASEMENT"),
        ):
            svc.chara_on_line(1, game_time.now())
            svc.chara_off_line(1)
            svc.chara_on_line(1, game_time.now())

        self.assertFalse(roster.has(1))
        self._replay_pick(chosen.exception)
        self.assertTrue(roster.has(1))
        self.assertEqual(contract.ReadView(core.world()).get(arrivals, "1"), 2)

    def test_pick_cancels_or_replays_departures_in_order(self) -> None:
        plugin = contract.Plugin("draft_probe")
        count = plugin.global_field("departures", contract.ValueKind.INT, 0)
        last = plugin.global_field("last", contract.ValueKind.INT, 0)

        def depart(
            handle: contract.WriteHandle, ctx: cl_reg.CharacterLifecycleContext
        ) -> None:
            handle.add(count, 1)
            handle.set(last, int(ctx.who))

        cl_reg.register_hook(
            "test.lifecycle.off_hook",
            depart,
            phase=svc.PHASE_OFF_LINE,
            owner=plugin.id,
        )
        self.world.chara(0, "0")
        self.world.chara(1, "1")
        self.world.chara(2, "2")
        before = core.state()
        contract.mount_plugins((plugin,))
        core.reset_state(before)
        with (
            self.assertRaises(player_pick.Back),
            player_pick.picking(),
            player_pick.drafting("cancel"),
        ):
            svc.chara_off_line(1)
            self.assertEqual(contract.ReadView(core.world()).get(count), 1)
            player_pick.back()
        self.assertTrue(roster.has(1))
        self.assertEqual(contract.ReadView(core.world()).get(count), 0)
        self.assertEqual(contract.ReadView(core.world()).get(last), 0)

        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("accept"),
        ):
            svc.chara_off_line(1)
            svc.chara_off_line(2)
            self.assertEqual(contract.ReadView(core.world()).get(last), 2)
        self.assertTrue(roster.has(1))
        self.assertTrue(roster.has(2))
        self.assertEqual(contract.ReadView(core.world()).get(count), 0)
        self._replay_pick(chosen.exception)
        self.assertFalse(roster.has(1))
        self.assertFalse(roster.has(2))
        self.assertEqual(contract.ReadView(core.world()).get(count), 2)
        self.assertEqual(contract.ReadView(core.world()).get(last), 2)

    def test_legacy_hooks_and_plugin_slot_order(self) -> None:
        """旧版上下线钩子保序；插件钩子按 order 插槽定位且启动装载后正常生效。"""
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_OFF_LINE),
            ("legacy.roster.off_line",),
        )
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_ON_LINE),
            (hunger_plugin.ON_LINE_HOOK_NAME, "legacy.roster.on_line"),
        )

        plugin = contract.Plugin("session_lifecycle")
        cl_reg.register_hook(
            "test.lifecycle.on_hook",
            _noop,
            phase=svc.PHASE_ON_LINE,
            owner=plugin.id,
            order=20,
        )
        fake_mod = types.ModuleType("fake_session_lifecycle_mod")
        cast(Any, fake_mod).PLUGIN = plugin

        reg, cat = PluginRegistry(), ManifestCatalog()
        manifest = PluginManifest(
            id=plugin.id,
            kind="gameplay",
            version="0.1.0",
            display_name="Session Lifecycle",
            root=Path("."),
            python=PythonComponent(
                package=fake_mod.__name__, entry=f"{fake_mod.__name__}:PLUGIN"
            ),
            default_enabled=True,
        )
        cat.register(manifest)
        spec = manifest.to_optional_spec()
        assert spec is not None
        reg.register(spec)

        session = PluginSession(registry=reg, catalog=cat)
        session.enter_session(
            (time_hooks,),
            selection=PluginSelection(enabled={plugin.id: True}),
            importer=lambda _name: fake_mod,
        )
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_ON_LINE),
            (
                hunger_plugin.ON_LINE_HOOK_NAME,
                "legacy.roster.on_line",
                "test.lifecycle.on_hook",
            ),
        )
        cl_reg.unregister_hook("test.lifecycle.on_hook")
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_ON_LINE),
            (hunger_plugin.ON_LINE_HOOK_NAME, "legacy.roster.on_line"),
        )

    def test_roster_service_runs_plugin_hooks_on_offline_and_online(
        self,
    ) -> None:
        plugin = contract.Plugin("lifecycle_probe")
        meter = plugin.character_field(
            "lifecycle_probe.meter", contract.ValueKind.INT, default=50
        )
        off_count = plugin.global_field(
            "lifecycle_probe.off_count", contract.ValueKind.INT, default=0
        )
        observed: list[tuple[str, object, object]] = []

        def _on_off_line(
            handle: contract.WriteHandle, ctx: cl_reg.CharacterLifecycleContext
        ) -> None:
            self.assertTrue(handle.has(ctx.who))
            observed.append(("off", handle.get(meter, ctx.who), ctx.payload))
            handle.add(off_count, 1)
            handle.set(meter, 7, ctx.who)

        def _on_on_line(
            handle: contract.WriteHandle, ctx: cl_reg.CharacterLifecycleContext
        ) -> None:
            self.assertTrue(handle.has(ctx.who))
            observed.append(("on", handle.get(meter, ctx.who), ctx.payload))
            handle.set(meter, 0, ctx.who)

        cl_reg.register_hook(
            "test.lifecycle.off_hook",
            _on_off_line,
            phase=svc.PHASE_OFF_LINE,
            owner=plugin.id,
            order=20,
        )
        cl_reg.register_hook(
            "test.lifecycle.on_hook",
            _on_on_line,
            phase=svc.PHASE_ON_LINE,
            owner=plugin.id,
            order=20,
        )

        self.world.chara(0, "博士")
        self.world.chara(1, "干员1")
        before = core.state()
        contract.mount_plugins((plugin,))
        core.reset_state(before)
        now = game_time.now()

        with kernel_data.writing():
            contract.WriteHandle(core.world()).set(meter, 80, "1")

        with kernel_data.writing():
            svc.chara_off_line(1)
        self.assertFalse(roster.has(1))
        self.assertEqual(contract.ReadView(core.world()).get(off_count), 1)

        with kernel_data.writing():
            svc.chara_on_line(1, now)
        self.assertTrue(roster.has(1))
        self.assertEqual(contract.ReadView(core.world()).get(meter, "1"), 0)

        self.assertEqual(observed, [("off", 80, None), ("on", 7, now)])

        with self.assertRaises(TypeError):
            with kernel_data.writing():
                cl_reg.run_phase(
                    svc.PHASE_ON_LINE,
                    contract.WriteHandle(core.world()),
                    cl_reg.CharacterLifecycleContext(
                        who="1", payload=datetime.date(2019, 3, 1)
                    ),
                )
