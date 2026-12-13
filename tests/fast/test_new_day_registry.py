"""
plugins.new_day_registry 跨日结算钩子登记表与日结流程接入测试
============================================================
验证 NewDayContext 与 NewDayRegistry 的参数校验、双阶段排序与会话活跃归属重建、
纯 SyntheticView 收集、infra 导入边界、批提交异常原子性、会话启停回滚隔离，
以及与 basement、past_day_settle 和午夜 time_hooks.new_day 的真实联动。
"""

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
    _view: contract.BaseView, _ctx: new_day_registry.NewDayContext
) -> contract.Changes:
    return ()


class NewDayRegistryUnitTest(FastTestCase):
    """纯单元校验：无需内核启动的边界校验、阶段排序与 SyntheticView 收集"""

    def test_validates_context_registration_and_handler_returns(self) -> None:
        """非法日期上下文、阶段、名称、归属、排序位及非法返回值在边界立即报错。"""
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
            (
                TypeError,
                lambda: reg.register(
                    "a", _noop, owner="a", always_on=cast(bool, 1)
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

        bad_ret = cast(new_day_registry.NewDayHandler, lambda _v, _c: [])
        base = basement.PHASE_BASE
        reg.register("a.wrong", bad_ret, phase=base, owner="a")
        reg.rebuild(("a",))
        view = contract.SyntheticView(clock=1440, characters={"0": {}})
        ctx = new_day_registry.NewDayContext(day=1, weekday=5)
        self.assertEqual(reg.active_hooks("custom"), ())
        self.assertEqual(reg.collect_phase("custom", view, ctx), ())
        with self.assertRaises(ValueError):
            reg.collect_phase("", view, ctx)
        with self.assertRaises(TypeError):
            reg.collect_phase(
                base, view, cast(new_day_registry.NewDayContext, (1, 5))
            )
        with self.assertRaises(TypeError):
            reg.collect_phase(base, view, ctx)

    def test_rebuilds_deterministically_by_order_owner_and_phase(self) -> None:
        """按开放阶段隔离、跨归属冲突拒绝、排序位与活跃归属确定性重建并收集变更。"""
        reg = new_day_registry.NewDayRegistry()
        pa = contract.Plugin("alpha")
        fa = pa.global_field("alpha.stock", contract.ValueKind.INT, 0)
        pb = contract.Plugin("beta")
        fb = pb.global_field("beta.day", contract.ValueKind.INT, 0)
        base, day = basement.PHASE_BASE, new_day_registry.PHASE_DAY

        calls: list[str] = []
        reg.register(
            "l.first",
            new_day_registry.wrap_step(lambda: calls.append("wrapped")),
            phase=base,
            owner="l",
            order=10,
            always_on=True,
        )
        reg.register(
            "l.last", _noop, phase=base, owner="l", order=30, always_on=True
        )
        reg.register(
            "a.base",
            lambda _v, c: (fa.set(c.day * 10 + c.weekday),),
            phase=base,
            owner="alpha",
            order=20,
        )
        reg.register(
            "b.tie",
            lambda _v, _c: (fb.add(1),),
            phase=base,
            owner="beta",
            order=20,
        )
        reg.register(
            "b.day",
            lambda _v, c: (fb.set(c.day),),
            phase=day,
            owner="beta",
            order=15,
        )
        reg.register("c.custom", _noop, phase="custom", owner="alpha", order=1)

        with self.assertRaises(ValueError):
            reg.register("l.first", _noop, phase=base, owner="inactive_mod")
        with self.assertRaises(ValueError):
            reg.register("b.tie", _noop, phase=base, owner="alpha")

        self.assertEqual(reg.hook_names(base), ("l.first", "l.last"))
        self.assertEqual(reg.hook_names(day), ())
        self.assertEqual(reg.hook_names("custom"), ())

        reg.rebuild(("beta", "alpha", "beta"))
        self.assertEqual(
            reg.hook_names(),
            ("l.first", "b.tie", "a.base", "l.last", "c.custom", "b.day"),
        )

        view = contract.SyntheticView(clock=2880, characters={"0": {}})
        ctx = new_day_registry.NewDayContext(day=2, weekday=6)
        self.assertEqual(
            reg.collect_phase(base, view, ctx), (fb.add(1), fa.set(26))
        )
        self.assertEqual(calls, ["wrapped"])
        self.assertEqual(reg.collect_phase(day, view, ctx), (fb.set(2),))
        self.assertEqual(reg.collect_phase("custom", view, ctx), ())

        reg.register("a.base", _noop, phase=day, owner="alpha", order=5)
        self.assertEqual(reg.hook_names(day), ("a.base", "b.day"))
        self.assertEqual(reg.hook_names(base), ("l.first", "b.tie", "l.last"))

        reg.unregister("b.tie", owner="alpha")
        self.assertIn("b.tie", reg.hook_names(base))
        reg.unregister("b.tie", owner="beta")
        self.assertNotIn("b.tie", reg.hook_names(base))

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
    """集成校验：会话重建、异常原子性、旧版双阶段接入与午夜跨日联动"""

    def tearDown(self) -> None:
        for name in (
            "test.new_day.day_hook",
            "test.new_day.base_hook",
            "test.new_day.rollback",
        ):
            new_day_registry.unregister_hook(name)
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_legacy_hooks_and_session_lifecycle(self) -> None:
        """旧版 3+15 项日结钩子常驻保序；插件钩子随会话加载、回滚与启停准确生效。"""
        base = basement.PHASE_BASE
        self.assertEqual(
            new_day_registry.hook_names(new_day_registry.PHASE_DAY),
            EXPECTED_DAY_HOOKS,
        )
        self.assertEqual(new_day_registry.hook_names(base), EXPECTED_BASE_HOOKS)

        bad_mod = types.ModuleType("test_new_day_registry_bad_mod")

        def _boom() -> None:
            raise RuntimeError("boom")

        _boom.__module__ = bad_mod.__name__
        core.on_load(_boom)
        new_day_registry.register_hook(
            "test.new_day.rollback",
            _noop,
            phase=base,
            owner=bad_mod.__name__,
            order=135,
        )
        with self.assertRaises(RuntimeError):
            core.load((bad_mod,))
        self.assertNotIn(
            "test.new_day.rollback", new_day_registry.hook_names(base)
        )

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
        session.leave_session((time_hooks,))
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
            _v: contract.BaseView, ctx: new_day_registry.NewDayContext
        ) -> contract.Changes:
            trace.append(("canteen.base", ctx.day, ctx.weekday))
            order_log.append("canteen.base")
            return (restocked.set(ctx.day),)

        def _day_hook(
            _v: contract.BaseView, ctx: new_day_registry.NewDayContext
        ) -> contract.Changes:
            trace.append(("canteen.day", ctx.day, ctx.weekday))
            order_log.append("canteen.day")
            return (day_wd.set(ctx.weekday),)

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
        contract.mount_plugins((plugin,))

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
        core.reset_state(
            core.with_data(
                core.GameState(
                    midnight,
                    Map({"0": core.Character(wait_act, p_data)}),
                    core.world().global_data(),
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
            basement.update_base_resouce_newday()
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
            self.assertEqual(contract.view(plugin.id).get(restocked), day_no)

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
