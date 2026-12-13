"""
plugins.character_lifecycle_registry 角色生命周期钩子登记表与接入测试
====================================================================
验证 CharacterLifecycleContext 与 CharacterLifecycleRegistry 的参数校验、
开放阶段与无硬编码领域阶段常量、确定性排序与跨归属冲突拒绝、纯 SyntheticView 收集、
infra 导入边界、会话启停回滚隔离，以及与 roster_lifecycle_service 的真实联动。
"""

from __future__ import annotations

import datetime
from pathlib import Path
import types
from typing import Any, cast

from plugins import character_lifecycle_registry as cl_reg
from plugins import hunger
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
    _view: contract.BaseView,
    _ctx: cl_reg.CharacterLifecycleContext,
) -> contract.Changes:
    return ()


class CharacterLifecycleRegistryUnitTest(FastTestCase):
    """纯单元校验：无需内核启动的边界校验、开放阶段排序与 SyntheticView 收集"""

    def test_validates_context_registration_and_handler_returns(self) -> None:
        """非法上下文、阶段、名称、归属、排序位及非法返回值在边界立即报错，且无领域阶段常量。"""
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
            (
                TypeError,
                lambda: reg.register(
                    "a", _noop, phase="c", owner="a", always_on=cast(bool, 1)
                ),
            ),
            (TypeError, lambda: cl_reg.wrap_step(cast(Any, 123))),
            (ValueError, lambda: reg.active_hooks("")),
            (ValueError, lambda: reg.unregister("")),
            (ValueError, lambda: reg.unregister("a", owner="")),
        ):
            with self.assertRaises(err):
                fn()

        bad_ret = cast(cl_reg.CharacterLifecycleHandler, lambda _v, _c: [])
        reg.register("a.wrong", bad_ret, phase="enter", owner="a")
        reg.rebuild(("a",))
        view = contract.SyntheticView(clock=1440, characters={"1": {}})
        ctx = cl_reg.CharacterLifecycleContext(who="1", payload={"tag": 1})
        bad_ctx = cast(cl_reg.CharacterLifecycleContext, "1")
        self.assertEqual(reg.active_hooks("unused"), ())
        self.assertEqual(reg.collect_phase("unused", view, ctx), ())
        with self.assertRaises(ValueError):
            reg.collect_phase("", view, ctx)
        with self.assertRaises(TypeError):
            reg.collect_phase("enter", view, bad_ctx)
        with self.assertRaises(TypeError):
            reg.collect_phase("enter", view, ctx)
        with self.assertRaises(ValueError):
            reg.run_phase("", ctx)
        with self.assertRaises(TypeError):
            reg.run_phase("unused", bad_ctx)

    def test_rebuilds_deterministically_by_order_owner_and_phase(self) -> None:
        """按开放阶段隔离、跨归属冲突拒绝、排序位与活跃归属确定性重建并收集变更。"""
        reg = cl_reg.CharacterLifecycleRegistry()
        pa = contract.Plugin("alpha")
        fa = pa.character_field("alpha.ready", contract.ValueKind.INT, 0)
        pb = contract.Plugin("beta")
        fb = pb.global_field("beta.count", contract.ValueKind.INT, 0)

        calls: list[tuple[str, object]] = []
        reg.register(
            "l.first",
            cl_reg.wrap_step(lambda c: calls.append((c.who, c.payload))),
            phase="enter",
            owner="l",
            order=10,
            always_on=True,
        )
        reg.register(
            "l.last", _noop, phase="enter", owner="l", order=30, always_on=True
        )
        reg.register(
            "a.enter",
            lambda _v, c: (fa.set(c.who, 7),),
            phase="enter",
            owner="alpha",
            order=20,
        )
        reg.register(
            "b.tie",
            lambda _v, _c: (fb.add(1),),
            phase="enter",
            owner="beta",
            order=20,
        )
        reg.register(
            "b.leave",
            lambda _v, _c: (fb.set(9),),
            phase="leave",
            owner="beta",
            order=15,
        )
        reg.register("c.custom", _noop, phase="custom", owner="alpha", order=1)

        with self.assertRaises(ValueError):
            reg.register("l.first", _noop, phase="enter", owner="other_mod")
        with self.assertRaises(ValueError):
            reg.register("b.tie", _noop, phase="leave", owner="alpha")

        self.assertEqual(reg.hook_names("enter"), ("l.first", "l.last"))
        self.assertEqual(reg.hook_names("leave"), ())
        self.assertEqual(reg.hook_names("custom"), ())

        reg.rebuild(("beta", "alpha", "beta"))
        self.assertEqual(
            reg.hook_names(),
            ("c.custom", "l.first", "b.tie", "a.enter", "l.last", "b.leave"),
        )

        view = contract.SyntheticView(clock=2880, characters={"1": {}})
        ctx = cl_reg.CharacterLifecycleContext(who="1", payload="meta")
        self.assertEqual(
            reg.collect_phase("enter", view, ctx), (fb.add(1), fa.set("1", 7))
        )
        self.assertEqual(calls, [("1", "meta")])
        self.assertEqual(reg.collect_phase("leave", view, ctx), (fb.set(9),))
        self.assertEqual(reg.collect_phase("custom", view, ctx), ())

        reg.register("a.enter", _noop, phase="leave", owner="alpha", order=5)
        self.assertEqual(reg.hook_names("leave"), ("a.enter", "b.leave"))
        self.assertEqual(
            reg.hook_names("enter"), ("l.first", "b.tie", "l.last")
        )

        reg.unregister("b.tie", owner="alpha")
        self.assertIn("b.tie", reg.hook_names("enter"))
        reg.unregister("b.tie", owner="beta")
        self.assertNotIn("b.tie", reg.hook_names("enter"))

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
            "test.lifecycle.rollback",
        ):
            cl_reg.unregister_hook(name)
        contract._RUNTIME.clear_pending()
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def _replay_pick(self, chosen: player_pick.Chosen) -> None:
        data = cast(Any, frozen_action(chosen.action).action_data)
        with kernel_data.writing():
            core.replay_pick_draft(data["effects"], data["interrupts"])

    def _mount_arrival_hook(
        self,
    ) -> tuple[contract.CharacterField, list[core.JSON]]:
        plugin = contract.Plugin("arrival_probe")
        meter = plugin.character_field("meter", contract.ValueKind.INT, 80)
        arrivals: list[core.JSON] = []
        plugin.on_emit("arrival", lambda event: arrivals.append(event.payload))
        cl_reg.register_hook(
            "test.lifecycle.on_hook",
            lambda _v, ctx: (
                meter.set(ctx.who, 0),
                plugin.emit("arrival", ctx.who),
            ),
            phase=svc.PHASE_ON_LINE,
            owner=plugin.id,
        )
        self.world.chara(0, "0")
        self.world.chara(1, "1")
        with kernel_data.writing():
            svc.chara_off_line(1)
        contract.mount_plugins((hunger.PLUGIN, plugin))
        return meter, arrivals

    def test_pick_parks_arrival_change_when_operator_leaves_again(self) -> None:
        meter, arrivals = self._mount_arrival_hook()
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("panel MANAGE_BASEMENT"),
        ):
            svc.chara_on_line(1, game_time.now())
            svc.chara_off_line(1)

        self.assertEqual(arrivals, [])
        self._replay_pick(chosen.exception)
        self.assertFalse(roster.has(1))
        self.assertEqual(arrivals, ["1"])
        with kernel_data.writing():
            roster.add(1)
        self.assertEqual(contract.view().get(meter, "1"), 0)
        self.assertEqual(hunger.level(contract.view(), "1"), 0)

    def test_pick_replays_two_arrivals_of_one_operator(self) -> None:
        meter, arrivals = self._mount_arrival_hook()
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("panel MANAGE_BASEMENT"),
        ):
            svc.chara_on_line(1, game_time.now())
            svc.chara_off_line(1)
            svc.chara_on_line(1, game_time.now())
            self.assertEqual(hunger.level(contract.view(), "1"), 0)

        self.assertFalse(roster.has(1))
        self.assertEqual(arrivals, [])
        self._replay_pick(chosen.exception)
        self.assertTrue(roster.has(1))
        self.assertEqual(arrivals, ["1", "1"])
        self.assertEqual(contract.view().get(meter, "1"), 0)
        self.assertEqual(hunger.level(contract.view(), "1"), 0)

    def test_pick_cancels_or_replays_departures_in_order(self) -> None:
        plugin = contract.Plugin("draft_probe")
        count = plugin.global_field("departures", contract.ValueKind.INT, 0)
        last = plugin.global_field("last", contract.ValueKind.INT, 0)
        delivered: list[contract.Emit] = []
        plugin.on_emit("departure", delivered.append)
        cl_reg.register_hook(
            "test.lifecycle.off_hook",
            lambda _v, ctx: (
                count.add(1),
                last.set(int(ctx.who)),
                plugin.emit("departure", {"who": ctx.who}),
            ),
            phase=svc.PHASE_OFF_LINE,
            owner=plugin.id,
        )
        self.world.chara(0, "0")
        self.world.chara(1, "1")
        self.world.chara(2, "2")
        contract.mount_plugins((plugin,))
        with (
            self.assertRaises(player_pick.Back),
            player_pick.picking(),
            player_pick.drafting("cancel"),
        ):
            svc.chara_off_line(1)
            self.assertEqual(contract.view().get(count), 1)
            self.assertEqual(delivered, [])
            player_pick.back()
        self.assertTrue(roster.has(1))
        self.assertEqual(contract.view().get(count), 0)
        self.assertEqual(contract.view().get(last), 0)
        self.assertEqual(delivered, [])

        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("accept"),
        ):
            svc.chara_off_line(1)
            svc.chara_off_line(2)
            self.assertEqual(contract.view().get(last), 2)
            self.assertEqual(delivered, [])
        self.assertTrue(roster.has(1))
        self.assertTrue(roster.has(2))
        self.assertEqual(contract.view().get(count), 0)
        self.assertEqual(delivered, [])
        self._replay_pick(chosen.exception)
        self.assertFalse(roster.has(1))
        self.assertFalse(roster.has(2))
        self.assertEqual(contract.view().get(count), 2)
        self.assertEqual(contract.view().get(last), 2)
        self.assertEqual(
            delivered,
            [plugin.emit("departure", {"who": who}) for who in ("1", "2")],
        )

    def test_legacy_hooks_and_session_lifecycle(self) -> None:
        """旧版上下线钩子常驻保序；插件钩子随会话加载、回滚与启停准确生效。"""
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_OFF_LINE),
            ("legacy.roster.off_line",),
        )
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_ON_LINE),
            ("legacy.roster.on_line", "hunger.on_line"),
        )

        bad_mod = types.ModuleType("test_lifecycle_registry_bad_mod")

        def _boom() -> None:
            raise RuntimeError("boom")

        _boom.__module__ = bad_mod.__name__
        core.on_load(_boom)
        cl_reg.register_hook(
            "test.lifecycle.rollback",
            _noop,
            phase=svc.PHASE_ON_LINE,
            owner=bad_mod.__name__,
            order=20,
        )
        with self.assertRaises(RuntimeError):
            core.load((bad_mod,))
        self.assertNotIn(
            "test.lifecycle.rollback",
            cl_reg.hook_names(svc.PHASE_ON_LINE),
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
            ("legacy.roster.on_line", "test.lifecycle.on_hook"),
        )
        session.leave_session((time_hooks,))
        self.assertEqual(
            cl_reg.hook_names(svc.PHASE_ON_LINE),
            ("legacy.roster.on_line",),
        )

    def test_roster_service_runs_plugin_hooks_on_offline_and_online(
        self,
    ) -> None:
        """chara_off_line 与 chara_on_line 执行挂载插件钩子并按契约提交变更与 Emit。"""
        plugin = contract.Plugin("lifecycle_probe")
        meter = plugin.character_field(
            "lifecycle_probe.meter", contract.ValueKind.INT, default=50
        )
        off_count = plugin.global_field(
            "lifecycle_probe.off_count", contract.ValueKind.INT, default=0
        )
        delivered: list[tuple[str, object]] = []
        plugin.on_emit(
            "lifecycle.event",
            lambda ev: delivered.append((ev.topic, ev.payload)),
        )

        observed: list[tuple[str, str, bool, object]] = []

        def _on_off_line(
            view: contract.BaseView, ctx: cl_reg.CharacterLifecycleContext
        ) -> contract.Changes:
            observed.append(("off", ctx.who, view.has(ctx.who), ctx.payload))
            return (
                off_count.add(1),
                contract.emit(
                    "lifecycle.event", {"phase": "off", "who": ctx.who}
                ),
            )

        def _on_on_line(
            view: contract.BaseView, ctx: cl_reg.CharacterLifecycleContext
        ) -> contract.Changes:
            observed.append(("on", ctx.who, view.has(ctx.who), ctx.payload))
            return (
                meter.set(ctx.who, 0),
                contract.emit(
                    "lifecycle.event", {"phase": "on", "who": ctx.who}
                ),
            )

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
        contract.mount_plugins((plugin,))
        now = game_time.now()

        with kernel_data.writing():
            core.world().set_table("1", meter.key, 80)

        with kernel_data.writing():
            svc.chara_off_line(1)
        self.assertFalse(roster.has(1))
        self.assertEqual(contract.view(plugin.id).get(off_count), 1)

        with kernel_data.writing():
            svc.chara_on_line(1, now)
        self.assertTrue(roster.has(1))
        self.assertEqual(contract.view(plugin.id).get(meter, "1"), 0)
        self.assertFalse(core.world().has_table("1", hunger.KEY))

        self.assertEqual(
            observed,
            [("off", "1", True, None), ("on", "1", False, now)],
        )
        self.assertEqual(len(delivered), 2)
        self.assertEqual(delivered[0][0], "lifecycle.event")
        self.assertEqual(delivered[1][0], "lifecycle.event")

        with self.assertRaises(TypeError):
            with kernel_data.writing():
                cl_reg.run_phase(
                    svc.PHASE_ON_LINE,
                    cl_reg.CharacterLifecycleContext(
                        who="1", payload=datetime.date(2019, 3, 1)
                    ),
                )
