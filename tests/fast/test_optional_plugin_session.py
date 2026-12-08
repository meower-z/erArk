"""
可选插件对局空闲态生命周期与主循环集成快速测试
==============================================
验证 PluginSession 挂载/重排/卸载、生命周期回调异常时与内核状态同步，
以及 start_flow.start_frame 在进局、LeftGame 与退出时的挂载与卸载语义。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest import mock

from Script.Core import constant, io_init
from Script.Kernel import core
from Script.Modules import load_order, plugins
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    ManifestCatalog,
    OptionalPluginSpec,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    register_discovered_plugins,
)
from Script.Modules.tk_ui import player_pick, start_flow
from Script.Protocol import SessionCancelled
from Script.UI.Moudle import view
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _spec(pid: str, mod_name: str) -> OptionalPluginSpec:
    return OptionalPluginSpec(
        plugin_id=pid,
        display_name=pid.upper(),
        modules=(mod_name,),
    )


class OptionalPluginSessionLifecycleTest(KernelTestCase):
    """基于内核玩具插件验证对局空闲态挂载、重排、异常同步与 start_flow 集成"""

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

    def test_lifecycle_callback_error_keeps_session_synced_with_kernel(
        self,
    ) -> None:
        """on_unload 或 on_load 抛错后，PluginSession 的激活状态仍与内核已载入插件保持一致"""
        base, failing_unload, failing_load = Toy(), Toy(), Toy()

        def boom_unload() -> None:
            raise RuntimeError("unload boom")

        def boom_load() -> None:
            raise RuntimeError("load boom")

        failing_unload.on_unload(boom_unload)
        failing_load.on_load(boom_load)

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        reg.register(_spec("bad_u", failing_unload.module.__name__))
        reg.register(_spec("bad_l", failing_load.module.__name__))
        session = PluginSession(registry=reg, store=store)
        base_order = (base.module,)

        store.save(PluginSelection(enabled={"bad_u": True}))
        session.enter_session(base_order)
        self.assertTrue(session.is_active)

        with self.assertRaises(RuntimeError):
            session.leave_session(base_order)
        self.assertFalse(session.is_active)
        self.assertEqual(session.active_plugin_ids, ())
        self.assertEqual(core.loaded_plugins(), (base.module.__name__,))

        store.save(PluginSelection(enabled={"bad_u": False, "bad_l": True}))
        with self.assertRaises(RuntimeError):
            session.enter_session(base_order)
        self.assertFalse(session.is_active)
        self.assertEqual(session.active_plugin_ids, ())
        self.assertEqual(core.loaded_plugins(), (base.module.__name__,))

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

    def test_session_on_load_cascade_disable_and_partial_rollback_sync(
        self,
    ) -> None:
        """验证禁用依赖阻止桥接导入、on_load 查询准确、切换失败回滚后扩展查询与内核一致"""
        base, opt_keep, opt_drop, opt_boom = Toy(), Toy(), Toy(), Toy()
        observed: list[tuple[tuple[str, bool], ...]] = []
        never_hunger = "plugins._never_imported_session_hunger.plugin"
        never_bridge = "plugins._never_imported_session_bridge.plugin"
        for mod in (never_hunger, never_bridge):
            self.assertNotIn(mod, sys.modules)

        def boom_load() -> None:
            raise RuntimeError("arriving boom")

        opt_boom.on_load(boom_load)

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdir = tmpdir / "plugins"

        def write_opt(
            pid: str,
            mod: str,
            ext: str,
            *,
            pkg: str | None = None,
            deps: str = "",
            default_enabled: bool = False,
        ) -> None:
            folder = pdir / pid
            folder.mkdir(parents=True, exist_ok=True)
            dep_line = f"dependencies = [{deps}]\n" if deps else ""
            flag = "true" if default_enabled else "false"
            (folder / MANIFEST_FILENAME).write_text(
                f'id = "{pid}"\nversion = "0.1.0"\ndisplay_name = "{pid}"\n'
                f'{dep_line}[python]\npackage = "{pkg or pid}"\n'
                f'[python.optional]\nmodules = ["{mod}"]\n'
                f"default_enabled = {flag}\n{ext}",
                encoding="utf-8",
            )

        write_opt(
            "keep_opt",
            opt_keep.module.__name__,
            "[extensions.expr_symbols]\nk = 1\n",
        )
        write_opt(
            "drop_opt",
            opt_drop.module.__name__,
            "[extensions.expr_symbols]\nd = 1\n",
        )
        write_opt(
            "boom_opt",
            opt_boom.module.__name__,
            "[extensions.expr_symbols]\nb = 1\n",
        )
        write_opt(
            "hunger",
            never_hunger,
            "[extensions.expr_symbols]\nh = false\n",
            pkg="plugins._never_imported_session_hunger",
        )
        write_opt(
            "hunger_bridge",
            never_bridge,
            "[extensions.expr_symbols]\nhb = false\n",
            pkg="plugins._never_imported_session_bridge",
            deps='"hunger"',
            default_enabled=True,
        )
        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        cat = ManifestCatalog()
        register_discovered_plugins(pdir, reg, catalog=cat, strict=True)
        session = PluginSession(registry=reg, store=store, catalog=cat)

        base.on_load(
            lambda: observed.append(
                tuple(
                    (e.plugin_id, e.enabled)
                    for e in session.query_extensions("expr_symbols")
                )
            )
        )
        sel1 = PluginSelection(
            enabled={
                "keep_opt": True,
                "drop_opt": True,
                "hunger": False,
                "hunger_bridge": True,
            }
        )
        active = session.enter_session((base.module,), selection=sel1)
        self.assertEqual(set(active), {"keep_opt", "drop_opt"})
        self.assertEqual(
            dict(observed[-1]),
            {
                "keep_opt": True,
                "drop_opt": True,
                "boom_opt": False,
                "hunger": False,
                "hunger_bridge": False,
            },
        )
        for mod in (never_hunger, never_bridge):
            self.assertNotIn(mod, sys.modules)

        sel2 = PluginSelection(
            enabled={"keep_opt": True, "drop_opt": False, "boom_opt": True}
        )
        with self.assertRaises(RuntimeError):
            session.enter_session((base.module,), selection=sel2)
        self.assertTrue(session.is_active)
        self.assertEqual(session.active_plugin_ids, ("keep_opt",))
        self.assertEqual(
            {
                e.plugin_id: e.enabled
                for e in session.query_extensions("expr_symbols")
            },
            {
                "keep_opt": True,
                "drop_opt": False,
                "boom_opt": False,
                "hunger": False,
                "hunger_bridge": False,
            },
        )
        session.leave_session((base.module,))
        self.assertIsNone(session.active_selection)
