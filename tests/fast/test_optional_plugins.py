"""
可选插件登记表、持久化与会话生命周期快速测试
============================================
覆盖清单校验、未启用插件严格不导入、插槽与拓扑排序求解、plugins.json 原子读写与容错、
内核空闲态挂载/重排/卸载生命周期、start_flow 主循环集成，以及无界面子进程零 UI 导入。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Core import constant, io_init
from Script.Kernel import core
from Script.Modules import backend_load_order, load_order, plugins
from Script.Modules.plugins import (
    OptionalPluginSpec,
    PluginLoadError,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginSlot,
    PluginStore,
    parse_selection,
)
from Script.Modules.tk_ui import player_pick, start_flow
from Script.Protocol import SessionCancelled
from Script.UI.Moudle import view
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.ui_free_subprocess import run_ui_free

HEADLESS_PLUGINS_SCRIPT = """
from types import ModuleType
from Script.Kernel import core
from Script.Modules import backend_load_order, plugins

reg = plugins.PluginRegistry()
reg.register(plugins.OptionalPluginSpec(
    plugin_id="headless_demo", display_name="无界面插件",
    modules=("fake.headless.plugin",), slot="before_reset",
))
fake_mod = ModuleType("fake.headless.plugin")
mods = reg.resolve_modules(
    backend_load_order.BACKEND_LOAD_ORDER,
    plugins.PluginSelection(enabled={"headless_demo": True}),
    importer=lambda _name: fake_mod,
)
core.load(mods)
names = [m.__name__ for m in mods]
payload["before_reset"] = (
    names.index("fake.headless.plugin")
    == names.index("Script.Modules.save_load.reset") - 1
)
payload["loaded_ok"] = len(core.loaded_plugins()) > 1
"""
""" 无界面子进程脚本：验证 Script.Modules.plugins 在零 Tk/UI 环境下完成组装与 core.load """


def _spec(
    pid: str,
    mod: str | None = None,
    *,
    slot: PluginSlot = "outermost",
    default_enabled: bool = False,
    before: tuple[str, ...] = (),
    after: tuple[str, ...] = (),
) -> OptionalPluginSpec:
    return OptionalPluginSpec(
        plugin_id=pid,
        display_name=pid.upper(),
        modules=(mod or f"opt.{pid}",),
        default_enabled=default_enabled,
        slot=slot,
        before=before,
        after=after,
    )


class OptionalPluginRegistryAndStoreTest(FastTestCase):
    """登记表校验、严格延迟导入、顺序求解与持久化存储测试"""

    def test_registry_validation_and_selection_immutability(self) -> None:
        """校验清单字段检查、重复登记拒绝、注销操作及 PluginSelection 的只读语义"""
        reg = PluginRegistry()
        spec = _spec("alpha", "demo.alpha")
        self.assertIs(reg.register(spec), spec)
        self.assertIs(reg.get("alpha"), spec)
        self.assertEqual(reg.specs(), (spec,))
        with self.assertRaises(ValueError):
            reg.register(spec)

        invalid_kwargs: list[dict[str, Any]] = [
            {"plugin_id": "", "display_name": "x", "modules": ("m",)},
            {"plugin_id": " a ", "display_name": "x", "modules": ("m",)},
            {"plugin_id": "a", "display_name": "   ", "modules": ("m",)},
            {"plugin_id": "a", "display_name": "x", "modules": ()},
            {"plugin_id": "a", "display_name": "x", "modules": ("m", "m")},
            {"plugin_id": "a", "display_name": "x", "modules": (" m ",)},
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "slot": "bad",
            },
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "before": ("a",),
            },
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "after": ("m",),
            },
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "before": ("b",),
                "after": ("b",),
            },
        ]
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    OptionalPluginSpec(**kwargs)

        raw_map = {"alpha": True}
        sel = PluginSelection(enabled=raw_map, order=("alpha", "alpha", "beta"))
        raw_map["alpha"] = False
        self.assertTrue(sel.is_enabled(spec))
        self.assertEqual(sel.order, ("alpha", "beta"))
        bad_map: Any = sel.enabled
        with self.assertRaises(TypeError):
            bad_map["alpha"] = False
        self.assertFalse(sel.with_enabled("alpha", False).is_enabled(spec))
        self.assertTrue(sel.is_enabled(spec))
        self.assertTrue(reg.unregister("alpha"))
        self.assertFalse(reg.unregister("alpha"))
        self.assertIsNone(reg.get("alpha"))

    def test_unselected_plugin_is_never_imported_until_enabled(self) -> None:
        """未启用插件在登记、查询与组装期间绝不导入；仅在启用组装时导入，导入失败抛 PluginLoadError"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sentinel = "_opt_plugin_sentinel_lazy_test"
        broken = "_opt_plugin_broken_lazy_test"
        marker = tmpdir / "imported.flag"
        (tmpdir / f"{sentinel}.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ok', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (tmpdir / f"{broken}.py").write_text(
            "raise RuntimeError('broken plugin import')\n", encoding="utf-8"
        )
        sys.path.insert(0, str(tmpdir))
        self.addCleanup(sys.path.remove, str(tmpdir))
        self.addCleanup(sys.modules.pop, sentinel, None)
        self.addCleanup(sys.modules.pop, broken, None)

        reg = PluginRegistry()
        reg.register(_spec("lazy", sentinel))
        reg.register(_spec("broken", broken))
        base_mod = ModuleType("demo.base")

        disabled = PluginSelection(enabled={"lazy": False, "broken": False})
        self.assertEqual(len(reg.ordered_specs(disabled)), 2)
        self.assertEqual(
            reg.resolve_modules((base_mod,), disabled), (base_mod,)
        )
        self.assertFalse(marker.exists())
        self.assertNotIn(sentinel, sys.modules)
        self.assertNotIn(broken, sys.modules)

        resolved = reg.resolve_modules(
            (base_mod,), disabled.with_enabled("lazy", True)
        )
        self.assertTrue(marker.exists())
        self.assertIn(sentinel, sys.modules)
        self.assertEqual(
            (resolved[0], resolved[1].__name__), (base_mod, sentinel)
        )

        with self.assertRaises(PluginLoadError) as ctx:
            reg.resolve_modules(
                (base_mod,), disabled.with_enabled("broken", True)
            )
        self.assertEqual(ctx.exception.plugin_id, "broken")
        self.assertEqual(ctx.exception.module_name, broken)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_slot_anchors_user_order_and_constraints(self) -> None:
        """验证四个插槽在 LOAD_ORDER 与 BACKEND_LOAD_ORDER 的落位、用户顺序与显式约束"""
        reg = PluginRegistry()
        for spec in (
            _spec("p_after_inner", slot="after_inner"),
            _spec("p_before_outer", slot="before_outer"),
            _spec("p_before_reset", slot="before_reset"),
            _spec("p_outer_a", slot="outermost"),
            _spec("p_outer_b", slot="outermost"),
        ):
            reg.register(spec)
        sel = PluginSelection(
            enabled={s.plugin_id: True for s in reg.specs()},
            order=("p_outer_b", "p_outer_a"),
        )

        full = reg.plan_order(
            tuple(m.__name__ for m in load_order.LOAD_ORDER), sel
        )
        first_tk = next(
            i
            for i, n in enumerate(full)
            if n.startswith("Script.Modules.tk_ui.")
        )
        w_idx = full.index("Script.Modules.gameplay_resolution.working")
        r_idx = full.index("Script.Modules.save_load.reset")
        self.assertLess(full.index("opt.p_after_inner"), first_tk)
        self.assertGreater(full.index("opt.p_before_outer"), first_tk)
        self.assertLess(full.index("opt.p_before_outer"), w_idx)
        self.assertGreater(full.index("opt.p_before_reset"), w_idx)
        self.assertLess(full.index("opt.p_before_reset"), r_idx)
        self.assertEqual(full[r_idx + 1 :], ("opt.p_outer_b", "opt.p_outer_a"))

        base = tuple(m.__name__ for m in backend_load_order.BACKEND_LOAD_ORDER)
        backend = reg.plan_order(base, sel)
        bw = backend.index("Script.Modules.gameplay_resolution.working")
        br = backend.index("Script.Modules.save_load.reset")
        self.assertLess(backend.index("opt.p_after_inner"), bw)
        self.assertLess(backend.index("opt.p_before_outer"), bw)
        self.assertLess(backend.index("opt.p_before_reset"), br)
        self.assertEqual(backend[br + 1 :], ("opt.p_outer_b", "opt.p_outer_a"))

        creg = PluginRegistry()
        creg.register(_spec("p1", before=("opt.p2", "missing_target")))
        creg.register(
            _spec(
                "p2",
                after=("Script.Modules.save_load.settings",),
                before=("Script.Modules.save_load.reset",),
            )
        )
        planned = creg.plan_order(
            base,
            PluginSelection(
                enabled={"p1": True, "p2": True}, order=("p2", "p1")
            ),
        )
        self.assertLess(planned.index("opt.p1"), planned.index("opt.p2"))
        self.assertGreater(
            planned.index("opt.p2"),
            planned.index("Script.Modules.save_load.settings"),
        )
        self.assertLess(
            planned.index("opt.p2"),
            planned.index("Script.Modules.save_load.reset"),
        )

        cyc = PluginRegistry()
        cyc.register(_spec("c1", before=("c2",)))
        cyc.register(_spec("c2", before=("c1",)))
        with self.assertRaises(PluginOrderError):
            cyc.plan_order(
                base, PluginSelection(enabled={"c1": True, "c2": True})
            )
        self.assertEqual(
            cyc.plan_order(
                base, PluginSelection(enabled={"c1": True, "c2": False})
            )[-1],
            "opt.c1",
        )

        unsat = PluginRegistry()
        unsat.register(
            _spec(
                "u1", after=("Script.Modules.save_load.reset",), before=("u2",)
            )
        )
        unsat.register(
            _spec("u2", before=("Script.Modules.gameplay_resolution.working",))
        )
        with self.assertRaises(PluginOrderError):
            unsat.plan_order(
                base, PluginSelection(enabled={"u1": True, "u2": True})
            )

    def test_store_persistence_corruption_ghost_move_and_reset(self) -> None:
        """验证原子持久化往返、无临时文件残留、损坏容错、默认启用继承、幽灵 id 单击移动与重置"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store_path = tmpdir / "plugins.json"
        store = PluginStore(store_path)

        self.assertEqual(store.load(), PluginSelection())
        sel = PluginSelection(
            enabled={"a": True, "ghost_old": False},
            order=("ghost_head", "a", "ghost_mid", "b"),
        )
        store.save(sel)
        self.assertEqual([p.name for p in tmpdir.iterdir()], ["plugins.json"])
        mtime_first = store_path.stat().st_mtime_ns
        store.save(sel)
        self.assertEqual(store_path.stat().st_mtime_ns, mtime_first)

        reloaded = PluginStore(store_path).load()
        self.assertEqual(
            dict(reloaded.enabled), {"a": True, "ghost_old": False}
        )
        self.assertEqual(reloaded.order, ("ghost_head", "a", "ghost_mid", "b"))

        reg = PluginRegistry()
        spec_a = reg.register(_spec("a"))
        spec_b = reg.register(_spec("b", default_enabled=True))
        self.assertTrue(reloaded.is_enabled(spec_a))
        self.assertTrue(reloaded.is_enabled(spec_b))

        moved = reg.move(reloaded, "b", -1)
        self.assertEqual(
            tuple(s.plugin_id for s in reg.ordered_specs(moved)), ("b", "a")
        )
        self.assertEqual(moved.order, ("b", "a", "ghost_head", "ghost_mid"))

        store_path.write_text("{corrupt json", encoding="utf-8")
        self.assertEqual(PluginStore(store_path).load(), PluginSelection())
        self.assertEqual(
            parse_selection(
                {
                    "enabled": {"ok": True, "int_bad": 1, "  ": False},
                    "order": ["ok", "", 42, "ok", "next"],
                }
            ),
            PluginSelection(enabled={"ok": True}, order=("ok", "next")),
        )
        self.assertEqual(
            parse_selection(["not", "a", "dict"]), PluginSelection()
        )

        store.reset()
        self.assertEqual(
            json.loads(store_path.read_text(encoding="utf-8")),
            {"version": 1, "enabled": {}, "order": []},
        )

    def test_headless_subprocess_imports_no_ui_or_tk(self) -> None:
        """无界面子进程导入 Script.Modules.plugins 并组装 BACKEND_LOAD_ORDER 时零 UI/Tk 导入"""
        child = run_ui_free(HEADLESS_PLUGINS_SCRIPT)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload, {"before_reset": True, "loaded_ok": True}
        )


class OptionalPluginSessionLifecycleTest(KernelTestCase):
    """基于内核玩具插件验证对局空闲态挂载、重排、卸载与 start_flow 主循环集成"""

    def test_session_enter_leave_reorder_and_disable(self) -> None:
        """进入对局触发 on_load/钩子/事件，离开触发 on_unload 并停用；局间重排与禁用按新配置生效"""
        base, opt_a, opt_b = Toy(), Toy(), Toy()
        log: list[str] = []
        ping = core.export(base.name("Ping"))(base.own(lambda val: val))

        opt_a.on_load(lambda: log.append("load_a"))
        opt_a.on_unload(lambda: log.append("unload_a"))
        opt_a.output_hook(ping)(lambda val: f"A({val})")
        ev_a = opt_a.event(
            "EvA",
            lambda g: (
                "go" if g.data.get("go") and not g.data.get("ack") else None
            ),
        )(
            lambda _v: (
                log.append("ev_a")
                or (core.StateChange(None, "ack", None, True),)
            )
        )

        opt_b.on_load(lambda: log.append("load_b"))
        opt_b.on_unload(lambda: log.append("unload_b"))
        opt_b.output_hook(ping)(lambda val: f"B({val})")

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        reg.register(_spec("a", opt_a.module.__name__))
        reg.register(_spec("b", opt_b.module.__name__))
        session = PluginSession(registry=reg, store=store)
        base_order = (base.module,)
        init = core.with_value(game(0, {"0": 1}), None, "go", True)
        core.reset_state(init)

        store.save(PluginSelection(enabled={"a": True, "b": False}))
        self.assertEqual(session.enter_session(base_order), ("a",))
        self.assertTrue(session.is_active)
        self.assertEqual(core._events, [ev_a.name])
        self.assertEqual(ping("x"), "A(x)")
        core.step()
        self.assertEqual(log, ["load_a", "ev_a"])
        self.assertEqual(session.ensure_session_loaded(base_order), ("a",))

        session.leave_session(base_order)
        self.assertFalse(session.is_active)
        self.assertEqual(session.active_plugin_ids, ())
        self.assertEqual(core._events, [])
        self.assertEqual(ping("x"), "x")
        self.assertEqual(log, ["load_a", "ev_a", "unload_a"])
        session.leave_session(base_order)
        self.assertEqual(log, ["load_a", "ev_a", "unload_a"])

        log.clear()
        store.save(
            PluginSelection(enabled={"a": True, "b": True}, order=("a", "b"))
        )
        session.enter_session(base_order)
        self.assertEqual(log, ["load_a", "load_b"])
        self.assertEqual(ping("x"), "B(A(x))")
        session.leave_session(base_order)
        self.assertEqual(log, ["load_a", "load_b", "unload_b", "unload_a"])

        log.clear()
        store.save(
            PluginSelection(enabled={"a": True, "b": True}, order=("b", "a"))
        )
        session.enter_session(base_order)
        self.assertEqual(ping("x"), "A(B(x))")
        session.leave_session(base_order)

        log.clear()
        store.save(PluginSelection(enabled={"a": False, "b": True}))
        session.enter_session(base_order)
        self.assertEqual(log, ["load_b"])
        self.assertEqual(ping("x"), "B(x)")
        session.leave_session(base_order)
        self.assertEqual(log, ["load_b", "unload_b"])

    def test_start_flow_mounts_on_entry_and_unloads_on_left_game_and_exit(
        self,
    ) -> None:
        """start_frame 空闲态仅载基础插件，进局挂载可选插件，LeftGame 与 SessionCancelled 均卸载"""
        base, opt = Toy(), Toy()
        log: list[str] = []
        opt.on_load(lambda: log.append("opt_load"))
        opt.on_unload(lambda: log.append("opt_unload"))

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        store.save(PluginSelection(enabled={"opt": True}))
        reg = PluginRegistry()
        reg.register(_spec("opt", opt.module.__name__))
        session = PluginSession(registry=reg, store=store)

        title_visits, step_calls = [0], [0]

        def fake_title() -> None:
            title_visits[0] += 1
            self.assertFalse(session.is_active)
            self.assertEqual(core.loaded_plugins(), (base.module.__name__,))
            view.now_panel_id = constant.Panel.IN_SCENE

        def fake_step() -> None:
            step_calls[0] += 1
            self.assertTrue(session.is_active)
            self.assertIn(opt.module.__name__, core.loaded_plugins())
            if step_calls[0] == 1:
                view.now_panel_id = constant.Panel.TITLE
                raise player_pick.LeftGame
            raise SessionCancelled("window closed")

        self.enterContext(
            mock.patch.object(load_order, "LOAD_ORDER", (base.module,))
        )
        self.enterContext(mock.patch.object(plugins, "SESSION", session))
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.TITLE)
        )
        self.enterContext(
            mock.patch.dict(
                constant.panel_data, {constant.Panel.TITLE: fake_title}
            )
        )
        self.enterContext(mock.patch.object(io_init, "begin_panel_frame"))
        self.enterContext(mock.patch.object(core, "step", fake_step))

        with self.assertRaises(SessionCancelled):
            start_flow.start_frame()

        self.assertEqual((title_visits[0], step_calls[0]), (2, 2))
        self.assertFalse(session.is_active)
        self.assertEqual(core.loaded_plugins(), (base.module.__name__,))
        self.assertEqual(
            log, ["opt_load", "opt_unload", "opt_load", "opt_unload"]
        )
