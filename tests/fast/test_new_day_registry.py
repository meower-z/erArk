from __future__ import annotations

import datetime
from pathlib import Path
import types
from typing import Any, cast
from unittest import mock

from immutables import Map

from plugins import new_day_registry
from Script.Core import constant
from Script.Design import basement, game_time
from Script.Kernel import contract, core
from Script.Modules import backend_load_order
from Script.Modules.domains import facility
from Script.Modules.gameplay_resolution import (
    agriculture_service,
    assembly_service,
    daily_base_service,
    intent,
    prison_service,
    time_hooks,
    trade_service,
    visitor_service,
)
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginManifest,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PythonComponent,
)
from Script.Settle import past_day_settle
from Script.System.Cooking_System import cooking
from Script.System.Education_System import (
    growth_event_handle,
    semester_handle,
    sex_class_handle,
)
from Script.System.Medical_System import medical_service
from Script.System.Official_Event_System import official_event_handle
from tests import kernel_data
from tests.fast.base import FastTestCase

EXPECTED_DAY_HOOKS = (
    "legacy.day.pre_base",
    "legacy.day.basement",
    "legacy.day.post_base",
)
EXPECTED_BASE_HOOKS = (
    "legacy.basement.work_people",
    "legacy.basement.office_work",
    "legacy.basement.semen",
    "legacy.basement.milk",
    "legacy.basement.medical",
    "legacy.basement.agriculture",
    "legacy.basement.assembly",
    "legacy.basement.visitors",
    "legacy.basement.trade",
    "legacy.basement.aromatherapy",
    "legacy.basement.pink_certificate",
    "legacy.basement.health_check",
    "legacy.basement.canteen_restock",
    "legacy.basement.restaurant_restock",
    "legacy.basement.prisoners",
)
_NOOP_BASE_PATCHES = (
    (basement, "update_work_people"),
    (basement, "settle_office_work"),
    (basement, "settle_semen"),
    (basement, "settle_milk"),
    (medical_service, "settle_medical_department"),
    (agriculture_service, "settle_agriculture_line"),
    (assembly_service, "settle_assembly_line"),
    (visitor_service, "settle_visitor_arrivals_and_departures"),
    (facility, "refill_aromatherapy"),
    (basement, "settle_pink_certificate"),
    (daily_base_service, "settle_health_check"),
)


def _noop(
    _handle: contract.WriteHandle, _ctx: new_day_registry.NewDayContext
) -> None:
    pass


class NewDayRegistryUnitTest(FastTestCase):
    def test_validates_context_and_registration(self) -> None:
        for bad_day, bad_wd in (
            (-1, 0),
            (cast(int, True), 0),
            (0, -1),
            (0, 7),
            (0, cast(int, False)),
        ):
            with self.assertRaises(ValueError):
                new_day_registry.NewDayContext(bad_day, bad_wd)

        reg = new_day_registry.NewDayRegistry()
        bad_h = cast(new_day_registry.NewDayHandler, 123)
        for err, fn in (
            (ValueError, lambda: reg.register("", _noop, owner="a")),
            (
                ValueError,
                lambda: reg.register("a", _noop, phase="", owner="a"),
            ),
            (TypeError, lambda: reg.register("a", bad_h, owner="a")),
            (ValueError, lambda: reg.register("a", _noop, owner="")),
            (
                TypeError,
                lambda: reg.register(
                    "a", _noop, owner="a", order=cast(int, True)
                ),
            ),
            (TypeError, lambda: new_day_registry.wrap_step(cast(Any, 123))),
            (ValueError, lambda: reg.active_hooks("")),
            (ValueError, lambda: reg.unregister("")),
            (ValueError, lambda: reg.unregister("a", owner="")),
        ):
            with self.assertRaises(err):
                fn()

        self.assertFalse(hasattr(new_day_registry, "PHASE_BASE"))
        self.assertFalse(hasattr(new_day_registry, "PHASES"))

        handle = contract.WriteHandle(core.world())
        ctx = new_day_registry.NewDayContext(day=1, weekday=5)
        bad_ctx = cast(new_day_registry.NewDayContext, (1, 5))
        self.assertEqual(reg.active_hooks("unused"), ())
        reg.run_phase("unused", handle, ctx)
        with self.assertRaises(ValueError):
            reg.run_phase("", handle, ctx)
        with self.assertRaises(TypeError):
            reg.run_phase("unused", handle, bad_ctx)

    def test_orders_deterministically_by_order_registration_and_phase(
        self,
    ) -> None:
        reg = new_day_registry.NewDayRegistry()
        base, day = basement.PHASE_BASE, new_day_registry.PHASE_DAY

        calls: list[str] = []
        reg.register(
            "l.first",
            new_day_registry.wrap_step(lambda: calls.append("wrapped")),
            phase=base,
            owner="l",
            order=10,
        )
        reg.register("l.last", _noop, phase=base, owner="l", order=30)
        reg.register(
            "b.tie",
            lambda _h, _c: calls.append("tie"),
            phase=base,
            owner="beta",
            order=20,
        )
        reg.register(
            "a.base",
            lambda _h, c: calls.append(f"base {c.day} {c.weekday}"),
            phase=base,
            owner="alpha",
            order=20,
        )
        reg.register(
            "b.day",
            lambda _h, c: calls.append(f"day {c.day}"),
            phase=day,
            owner="beta",
            order=15,
        )
        reg.register("c.custom", _noop, phase="custom", owner="alpha", order=1)

        with self.assertRaises(ValueError):
            reg.register("l.first", _noop, phase=base, owner="inactive_mod")
        with self.assertRaises(ValueError):
            reg.register("b.tie", _noop, phase=base, owner="alpha")

        self.assertEqual(
            reg.hook_names(),
            ("l.first", "b.tie", "a.base", "l.last", "c.custom", "b.day"),
        )

        handle = contract.WriteHandle(core.world())
        ctx = new_day_registry.NewDayContext(day=2, weekday=6)
        reg.run_phase(base, handle, ctx)
        self.assertEqual(calls, ["wrapped", "tie", "base 2 6"])
        reg.run_phase(day, handle, ctx)
        reg.run_phase("custom", handle, ctx)
        self.assertEqual(calls, ["wrapped", "tie", "base 2 6", "day 2"])

        reg.register("a.base", _noop, phase=day, owner="alpha", order=5)
        self.assertEqual(reg.hook_names(day), ("a.base", "b.day"))
        self.assertEqual(reg.hook_names(base), ("l.first", "b.tie", "l.last"))

        reg.unregister("b.tie", owner="alpha")
        self.assertIn("b.tie", reg.hook_names(base))
        reg.unregister("b.tie", owner="beta")
        self.assertNotIn("b.tie", reg.hook_names(base))

    def test_nested_phase_reads_live_writes_and_stops_on_failure(self) -> None:
        plugin = contract.Plugin("day_probe")
        count = plugin.global_field("count", contract.ValueKind.INT, 0)
        before = core.state()
        contract.mount_plugins((plugin,))
        self.addCleanup(contract.mount_plugins, ())
        core.reset_state(before)
        reg = new_day_registry.NewDayRegistry()
        handle = contract.WriteHandle(core.world())
        ctx = new_day_registry.NewDayContext(day=4, weekday=3)

        def settle(
            h: contract.WriteHandle, c: new_day_registry.NewDayContext
        ) -> None:
            h.set(count, c.day)
            reg.run_phase("base", h, c)
            self.assertEqual(h.get(count), 7)
            raise RuntimeError("phase aborted")

        reg.register("settle", settle, owner=plugin.id)
        reg.register(
            "increment",
            lambda h, c: h.add(count, c.weekday),
            phase="base",
            owner=plugin.id,
        )
        reg.register("after", lambda h, c: h.set(count, 0), owner=plugin.id)
        with self.assertRaises(RuntimeError):
            reg.run_phase(new_day_registry.PHASE_DAY, handle, ctx)
        self.assertEqual(handle.get(count), 7)

    def test_new_day_registry_stays_within_infra_boundary(self) -> None:
        """new_day_registry 仅绑定 Script.Kernel.contract 与标准库。"""
        imported = [
            val.__name__
            for val in vars(new_day_registry).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported, ["Script.Kernel.contract"])


class NewDayRegistrySessionAndLegacyBridgeTest(FastTestCase):
    def tearDown(self) -> None:
        for name in (
            "test.new_day.day_hook",
            "test.new_day.base_hook",
        ):
            new_day_registry.unregister_hook(name)
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def test_legacy_hooks_and_plugin_slot_order(self) -> None:
        """旧版 3+15 项日结钩子保序；插件钩子按 order 插槽定位且启动装载后正常生效。"""
        base = basement.PHASE_BASE
        self.assertEqual(
            new_day_registry.hook_names(new_day_registry.PHASE_DAY),
            EXPECTED_DAY_HOOKS,
        )
        self.assertEqual(new_day_registry.hook_names(base), EXPECTED_BASE_HOOKS)

        plugin = contract.Plugin("session_new_day")
        new_day_registry.register_hook(
            "test.new_day.base_hook",
            _noop,
            phase=base,
            owner=plugin.id,
            order=135,
        )
        fake_mod = types.ModuleType("fake_session_new_day_mod")
        cast(Any, fake_mod).PLUGIN = plugin

        reg, cat = PluginRegistry(), ManifestCatalog()
        manifest = PluginManifest(
            id=plugin.id,
            kind="gameplay",
            version="0.1.0",
            display_name="Session NewDay",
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
        names = new_day_registry.hook_names(base)
        self.assertEqual(
            names.index("legacy.basement.restaurant_restock"),
            names.index("legacy.basement.canteen_restock") + 1,
        )
        self.assertEqual(
            names.index("test.new_day.base_hook"),
            names.index("legacy.basement.restaurant_restock") + 1,
        )
        self.assertEqual(
            names.index("legacy.basement.prisoners"),
            names.index("test.new_day.base_hook") + 1,
        )
        new_day_registry.unregister_hook("test.new_day.base_hook")
        self.assertEqual(new_day_registry.hook_names(base), EXPECTED_BASE_HOOKS)

    def test_basement_and_midnight_step_run_plugin_hooks_in_order(self) -> None:
        """基地直调与午夜 NewDay 事件均按精确顺序调用插件钩子并提交契约状态变更。"""
        plugin = contract.Plugin("canteen_probe")
        restocked = plugin.global_field(
            "canteen_probe.restocked_day", contract.ValueKind.INT, -1
        )
        day_wd = plugin.global_field(
            "canteen_probe.day_weekday", contract.ValueKind.INT, -1
        )
        trace: list[tuple[str, int, int]] = []
        order_log: list[str] = []

        def _base_hook(
            handle: contract.WriteHandle, ctx: new_day_registry.NewDayContext
        ) -> None:
            trace.append(("canteen.base", ctx.day, ctx.weekday))
            order_log.append("canteen.base")
            handle.set(restocked, ctx.day)

        def _day_hook(
            handle: contract.WriteHandle, ctx: new_day_registry.NewDayContext
        ) -> None:
            trace.append(("canteen.day", ctx.day, ctx.weekday))
            order_log.append("canteen.day")
            self.assertEqual(handle.get(restocked), ctx.day)
            handle.set(day_wd, ctx.weekday)

        new_day_registry.register_hook(
            "test.new_day.base_hook",
            _base_hook,
            phase=basement.PHASE_BASE,
            owner=plugin.id,
            order=135,
        )
        new_day_registry.register_hook(
            "test.new_day.day_hook",
            _day_hook,
            phase=new_day_registry.PHASE_DAY,
            owner=plugin.id,
            order=25,
        )

        self.world.chara(0, "博士")
        core.load(backend_load_order.BACKEND_LOAD_ORDER)

        midnight = game_time.minutes(datetime.datetime(2019, 3, 2, 0, 0))
        day_no = game_time.day(midnight)
        wd = game_time.clock_day_of_week(midnight)
        wait_act = core.Action(
            "0",
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 5},
            midnight,
            5,
        )
        p_data = (
            core.world().character_data("0")
            if core.world().has_character("0")
            else core.EMPTY_DATA
        )
        globals_before = core.world().global_data()
        contract.mount_plugins((plugin,))
        core.reset_state(
            core.with_data(
                core.GameState(
                    midnight,
                    Map({"0": core.Character(wait_act, p_data)}),
                    globals_before,
                ),
                {
                    time_hooks.TICKED: midnight,
                    time_hooks.SETTLED_DAY: day_no - 1,
                },
            )
        )

        for mod, attr in _NOOP_BASE_PATCHES:
            self.enterContext(mock.patch.object(mod, attr))
        self.enterContext(
            mock.patch.object(
                trade_service,
                "daily_supply_demand_fluctuation",
                return_value=[],
            )
        )
        self.enterContext(
            mock.patch.object(
                semester_handle, "settle_semester_change", return_value=[]
            )
        )
        for mod, attr, lbl in (
            (sex_class_handle, "clean_expired_temp_class", "clean"),
            (cooking, "restock_canteen", "canteen_restock"),
            (cooking, "restock_restaurants", "restaurant_restock"),
            (prison_service, "settle_prisoners", "prisoners"),
            (growth_event_handle, "push_birthday_event", "birthday"),
            (official_event_handle, "check_new_day_official_event", "official"),
        ):
            self.enterContext(
                mock.patch.object(
                    mod,
                    attr,
                    lambda *_a, _lbl=lbl, **_kw: order_log.append(_lbl),
                )
            )

        with kernel_data.scratch():
            basement.update_base_resouce_newday(
                contract.WriteHandle(core.world())
            )
            self.assertEqual(trace, [("canteen.base", day_no, wd)])
            self.assertEqual(
                order_log,
                [
                    "canteen_restock",
                    "restaurant_restock",
                    "canteen.base",
                    "prisoners",
                ],
            )
            self.assertEqual(
                contract.ReadView(core.world()).get(restocked), day_no
            )

        trace.clear()
        order_log.clear()
        core.step()
        self.assertEqual(
            trace, [("canteen.base", day_no, wd), ("canteen.day", day_no, wd)]
        )
        self.assertEqual(
            order_log,
            [
                "clean",
                "canteen_restock",
                "restaurant_restock",
                "canteen.base",
                "prisoners",
                "canteen.day",
                "birthday",
                "official",
            ],
        )
        self.assertEqual(
            core.world().get_table(None, "canteen_probe.restocked_day"), day_no
        )
        self.assertEqual(
            core.world().get_table(None, "canteen_probe.day_weekday"), wd
        )
        self.assertEqual(time_hooks.settled_day(), day_no)
        self.assertEqual(
            past_day_settle.update_new_day.__name__, "update_new_day"
        )
