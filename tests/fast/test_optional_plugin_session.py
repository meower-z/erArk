"""
可选插件启动期一次性装载与主循环集成快速测试
==========================================
验证 PluginSession 按依赖 DAG 一次性挂载/自动启用/未启用零导入，
以及 start_flow.start_frame 在启动时挂载一次并跨 LeftGame 保持不变。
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
    PluginKind,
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


def _spec(
    pid: str,
    mod_name: str,
    *,
    kind: PluginKind = "gameplay",
    dependencies: tuple[str, ...] = (),
) -> OptionalPluginSpec:
    return OptionalPluginSpec(
        plugin_id=pid,
        display_name=pid.upper(),
        kind=kind,
        modules=(mod_name,),
        dependencies=dependencies,
    )


class OptionalPluginSessionLifecycleTest(KernelTestCase):
    """基于内核玩具插件验证启动期 DAG 挂载与 start_flow 一次性装载语义"""

    def test_session_dag_auto_enable_and_isolated_combinations(self) -> None:
        """不同独立 PluginSession 按依赖拓扑序触发 on_load/钩子/事件并自动启用前置依赖"""
        base, opt_a, opt_b = Toy(), Toy(), Toy()
        log: list[str] = []
        ping = core.export(base.name("Ping"))(base.own(lambda val: val))

        opt_a.on_load(lambda: log.append("load_a"))
        opt_a.output_hook(ping)(lambda val: f"A({val})")
        ev_a = opt_a.event(
            "EvA",
            lambda v: (
                "go"
                if v.get_table(None, "go") and not v.get_table(None, "ack")
                else None
            ),
        )(
            lambda _v: (
                log.append("ev_a")
                or (core.StateChange(None, "ack", None, True),)
            )
        )

        opt_b.on_load(lambda: log.append("load_b"))
        opt_b.output_hook(ping)(lambda val: f"B({val})")

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        reg.register(_spec("b", opt_b.module.__name__, dependencies=("a",)))
        reg.register(_spec("a", opt_a.module.__name__))
        base_order = (base.module,)
        init = core.with_value(game(0, {"0": 1}), None, "go", True)
        core.reset_state(init)

        store.save(PluginSelection(enabled={"a": True, "b": False}))
        session_a = PluginSession(registry=reg, store=store)
        self.assertEqual(session_a.enter_session(base_order), ("a",))
        self.assertTrue(session_a.is_active)
        self.assertEqual(core._events, [ev_a.name])
        self.assertEqual(ping("x"), "A(x)")
        core.step()
        self.assertEqual(log, ["load_a", "ev_a"])
        self.assertEqual(session_a.ensure_session_loaded(base_order), ("a",))

        core.load(())
        log.clear()
        store.save(PluginSelection(enabled={"b": True}))
        session_ab = PluginSession(registry=reg, store=store)
        self.assertEqual(session_ab.enter_session(base_order), ("a", "b"))
        self.assertEqual(log, ["load_a", "load_b"])
        self.assertEqual(ping("x"), "B(A(x))")

        core.load(())
        log.clear()
        store.save(PluginSelection(enabled={"a": False, "b": False}))
        session_none = PluginSession(registry=reg, store=store)
        self.assertEqual(session_none.enter_session(base_order), ())
        self.assertEqual(log, [])
        self.assertEqual(ping("x"), "x")

    def test_start_flow_mounts_once_at_startup_and_persists_across_left_game(
        self,
    ) -> None:
        """start_frame 启动时按 plugins.json 挂载一次并跨 LeftGame 保持不变，改开关待重启生效"""
        base, outer, opt = Toy(), Toy(), Toy()
        log: list[str] = []
        opt.on_load(lambda: log.append("opt_load"))

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        store.save(PluginSelection(enabled={"opt": True}))
        reg = PluginRegistry()
        reg.register(_spec("opt", opt.module.__name__))
        session = PluginSession(registry=reg, store=store)
        expected_loaded = (
            base.module.__name__,
            opt.module.__name__,
            outer.module.__name__,
        )

        title_visits, step_calls = [0], [0]

        def fake_title() -> None:
            title_visits[0] += 1
            self.assertTrue(session.is_active)
            self.assertEqual(core.loaded_plugins(), expected_loaded)
            if title_visits[0] == 2:
                store.save(PluginSelection(enabled={"opt": False}))
            view.now_panel_id = constant.Panel.IN_SCENE

        def fake_step() -> None:
            step_calls[0] += 1
            self.assertTrue(session.is_active)
            self.assertEqual(core.loaded_plugins(), expected_loaded)
            if step_calls[0] == 1:
                view.now_panel_id = constant.Panel.TITLE
                raise player_pick.LeftGame
            raise SessionCancelled("window closed")

        self.enterContext(
            mock.patch.object(
                load_order, "LOAD_ORDER", (base.module, outer.module)
            )
        )
        self.enterContext(
            mock.patch.object(
                load_order, "OUTER_BACKEND_ORDER", (outer.module,)
            )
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
        self.assertTrue(session.is_active)
        self.assertEqual(core.loaded_plugins(), expected_loaded)
        self.assertEqual(log, ["opt_load"])

    def test_session_on_load_auto_enable_and_zero_import_for_disabled(
        self,
    ) -> None:
        """验证未启用插件零导入，依赖自动启用且 on_load 中查询到的扩展状态一致"""
        base, opt_keep = Toy(), Toy()
        opt_hunger, opt_canteen = Toy(), Toy()
        observed: list[tuple[tuple[str, bool], ...]] = []
        never_off = "plugins._never_imported_session_off.plugin"
        self.assertNotIn(never_off, sys.modules)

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
                f'id = "{pid}"\nkind = "gameplay"\nversion = "0.1.0"\n'
                f'display_name = "{pid}"\n'
                f'{dep_line}[python]\npackage = "{pkg or pid}"\n'
                f'[python.optional]\nmodules = ["{mod}"]\n'
                f"default_enabled = {flag}\n{ext}",
                encoding="utf-8",
            )

        write_opt(
            "keep_opt",
            opt_keep.module.__name__,
            "[extensions.expr]\nk = 1\n",
        )
        write_opt(
            "hunger",
            opt_hunger.module.__name__,
            "[extensions.expr]\nh = false\n",
        )
        write_opt(
            "canteen",
            opt_canteen.module.__name__,
            "[extensions.expr]\nc = false\n",
            deps='"hunger"',
        )
        write_opt(
            "off_opt",
            never_off,
            "[extensions.expr]\no = false\n",
            pkg="plugins._never_imported_session_off",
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
                    for e in session.query_extensions("expr")
                )
            )
        )
        sel1 = PluginSelection(
            enabled={
                "keep_opt": True,
                "hunger": False,
                "canteen": True,
            }
        )
        active = session.enter_session((base.module,), selection=sel1)
        self.assertEqual(active, ("hunger", "canteen", "keep_opt"))
        self.assertEqual(
            dict(observed[-1]),
            {
                "keep_opt": True,
                "hunger": True,
                "canteen": True,
                "off_opt": False,
            },
        )
        self.assertNotIn(never_off, sys.modules)

    def test_enter_session_restores_active_selection_on_load_failure(
        self,
    ) -> None:
        """enter_session 在 core.load 抛错后恢复原有 active_selection，不残留失败选择"""
        base, broken = Toy(), Toy()

        def boom() -> None:
            raise RuntimeError("broken on_load")

        broken.on_load(boom)
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        reg.register(_spec("broken", broken.module.__name__))
        session = PluginSession(registry=reg, store=store)
        initial = PluginSelection(enabled={"broken": False})
        session.enter_session((base.module,), selection=initial)
        self.assertEqual(session.active_selection, initial)

        failed = PluginSelection(enabled={"broken": True})
        with self.assertRaisesRegex(RuntimeError, "broken on_load"):
            session.enter_session((base.module,), selection=failed)
        self.assertEqual(session.active_selection, initial)
        self.assertEqual(session.active_plugin_ids, ())

    def test_start_flow_falls_back_to_base_on_optional_plugin_startup_error(
        self,
    ) -> None:
        """可选插件启动报错时 start_frame 回退基础模式、提示错误并正常进入标题面板"""
        base, outer, broken = Toy(), Toy(), Toy()

        def boom() -> None:
            raise RuntimeError("plugin init failed")

        broken.on_load(boom)
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        store.save(PluginSelection(enabled={"broken": True}))
        reg = PluginRegistry()
        reg.register(_spec("broken", broken.module.__name__))
        session = PluginSession(registry=reg, store=store)
        shown: list[str] = []
        buttons: list[tuple[str, str]] = []
        asked: list[list[str]] = []
        channels: list[bool] = []

        class FakeNormalDraw:
            def __init__(self) -> None:
                self.text = ""
                self.width = 0
                self.style = ""

            def draw(self) -> None:
                channels.append(io_init.is_panel_channel())
                shown.append(self.text)

        class FakeCenterButton:
            def __init__(
                self, text: str, return_text: str, width: float
            ) -> None:
                self.text = text
                self.return_text = return_text
                self.width = width

            def draw(self) -> None:
                channels.append(io_init.is_panel_channel())
                buttons.append((self.text, self.return_text))

        def fake_askfor_all(options: list[str]) -> str:
            channels.append(io_init.is_panel_channel())
            asked.append(list(options))
            return options[0]

        title_visits = [0]

        def fake_title() -> None:
            title_visits[0] += 1
            self.assertTrue(session.is_active)
            self.assertEqual(session.active_plugin_ids, ())
            self.assertEqual(
                core.loaded_plugins(),
                (base.module.__name__, outer.module.__name__),
            )
            raise SessionCancelled("reached title")

        self.enterContext(
            mock.patch.object(
                load_order, "LOAD_ORDER", (base.module, outer.module)
            )
        )
        self.enterContext(
            mock.patch.object(
                load_order, "OUTER_BACKEND_ORDER", (outer.module,)
            )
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
        self.enterContext(
            mock.patch.object(start_flow.draw, "NormalDraw", FakeNormalDraw)
        )
        self.enterContext(
            mock.patch.object(start_flow.draw, "CenterButton", FakeCenterButton)
        )
        self.enterContext(
            mock.patch.object(
                start_flow.flow_handle, "askfor_all", fake_askfor_all
            )
        )

        with self.assertRaises(SessionCancelled):
            start_flow.start_frame()

        self.assertEqual(title_visits[0], 1)
        self.assertEqual(len(shown), 1)
        self.assertIn("plugin init failed", shown[0])
        self.assertEqual([ret for _, ret in buttons], ["continue"])
        self.assertEqual(asked, [["continue"]])
        self.assertEqual(channels, [True, True, True])
