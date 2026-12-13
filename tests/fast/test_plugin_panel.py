"""
主菜单可选插件管理面板与标题/读档接线快速测试
============================================
经真实 draw 绘制与 ScriptedUiPort 协议端口驱动 PluginManagePanel、title_panel 与
SeeSaveListPanel 读档回调，验证空态、三态激活（已启用/自动启用/未启用）、传递前置依赖自动启用、
级联禁用确认（取消与确认）、恢复默认、依赖冲突警告、零导入未启用插件及读档挂载回退。
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Core import constant, flow_handle, io_init
from Script.Modules import plugins
from Script.Modules.plugins import (
    OptionalPluginSpec,
    PluginRegistry,
    PluginSelection,
    PluginStore,
)
from Script.Protocol import (
    BackendEvent,
    ButtonOp,
    Choose,
    Pause,
    ScriptedUiPort,
    TextOp,
    UiRequest,
    UiResponse,
    reply,
)
from Script.UI.Moudle import draw, view
from Script.UI.Panel import plugin_panel, see_save_info_panel
from tests.fast.base import FastTestCase
from tests.world import ROOT

WIDTH = 120
""" 测试面板使用的标准列宽 """


def _collect_frame_text_and_buttons(
    events: list[BackendEvent],
) -> tuple[str, list[ButtonOp]]:
    texts: list[str] = []
    buttons: list[ButtonOp] = []
    for event in events:
        ops = getattr(event, "ops", ())
        for op in ops:
            if isinstance(op, TextOp):
                texts.append(op.text)
            elif isinstance(op, ButtonOp):
                buttons.append(op)
    return "".join(texts), buttons


class PluginPanelTest(FastTestCase):
    """PluginManagePanel、标题入口与读档挂载回调的协议端到端快速测试"""

    def setUp(self) -> None:
        """恢复真实 draw 实现并挂载脚本化 ScriptedUiPort，记录所有请求与渲染事件"""
        super().setUp()
        self.addCleanup(flow_handle.cmd_map.clear)
        spec = importlib.util.find_spec(draw.__name__)
        assert spec is not None and spec.loader is not None
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        for name, cls in vars(draw).items():
            real = getattr(getattr(live, name, None), "draw", None)
            if isinstance(cls, type) and real is not None:
                self.enterContext(mock.patch.object(cls, "draw", real))

        self.answers: list[str] = []
        self.requests: list[UiRequest] = []
        self.events: list[BackendEvent] = []
        self.frames: list[tuple[str, list[ButtonOp]]] = []

        def respond(request: UiRequest) -> UiResponse:
            self.requests.append(request)
            self.frames.append(_collect_frame_text_and_buttons(self.events))
            self.events.clear()
            if isinstance(request, Choose):
                self.assertTrue(
                    self.answers,
                    f"缺少预设选择，当前可选项为 {request.valid_ids}",
                )
                picked = self.answers.pop(0)
                self.assertIn(picked, request.valid_ids)
                return reply(request, picked)
            raise AssertionError(f"插件管理面板不应发出非选择请求: {request!r}")

        previous_port = io_init._port
        self.addCleanup(io_init.configure, previous_port)
        io_init.configure(
            ScriptedUiPort(
                respond, session_id="plugin-panel", listener=self.events.append
            )
        )

    def test_empty_state_renders_cleanly_and_exits_on_back(self) -> None:
        """无已登记可选插件时展示空态提示，仅含返回按钮且不发出 Pause 请求"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        reg = PluginRegistry()
        store = PluginStore(tmpdir / "plugins.json")
        self.answers = ["back"]

        plugin_panel.PluginManagePanel(WIDTH, registry=reg, store=store).draw()

        self.assertEqual(self.answers, [])
        self.assertFalse(any(isinstance(req, Pause) for req in self.requests))
        text, buttons = self.frames[0]
        self.assertIn("插件管理", text)
        self.assertIn("当前没有已登记的可选插件", text)
        self.assertEqual([b.command_id for b in buttons], ["back"])

    def test_three_state_auto_enable_cascade_disable_confirm_and_never_imports(
        self,
    ) -> None:
        """验证三态徽章、传递依赖自动启用、级联禁用取消与确认、恢复默认、无排序按钮与零导入"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sentinel = "_panel_never_import_sentinel"
        marker = tmpdir / "should_not_exist.flag"
        (tmpdir / f"{sentinel}.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad', encoding='utf-8')\n",
            encoding="utf-8",
        )
        sys.path.insert(0, str(tmpdir))
        self.addCleanup(sys.path.remove, str(tmpdir))
        self.addCleanup(sys.modules.pop, sentinel, None)

        store_path = tmpdir / "plugins.json"
        store = PluginStore(store_path)
        reg = PluginRegistry()
        reg.register(
            OptionalPluginSpec(
                plugin_id="clock_beat",
                display_name="节拍基础",
                description="定时推进基础层",
                kind="infra",
                modules=(sentinel,),
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="hunger",
                display_name="饥饿系统",
                description="角色饥饿增长与进食",
                kind="gameplay",
                modules=("nonexistent.hunger.mod",),
                dependencies=("clock_beat",),
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="canteen",
                display_name="食堂购餐",
                description="在食堂购买餐食",
                kind="gameplay",
                modules=("nonexistent.canteen.mod",),
                dependencies=("hunger",),
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="checker",
                display_name="状态检查",
                description="只读诊断工具",
                kind="tool",
                modules=("nonexistent.checker.mod",),
                default_enabled=True,
            )
        )

        self.answers = [
            "toggle:2",
            "toggle:0",
            "cancel_disable",
            "toggle:0",
            "confirm_disable",
            "reset",
            "back",
        ]
        plugin_panel.PluginManagePanel(WIDTH, registry=reg, store=store).draw()

        self.assertEqual(self.answers, [])
        self.assertFalse(any(isinstance(req, Pause) for req in self.requests))
        self.assertFalse(marker.exists())
        self.assertNotIn(sentinel, sys.modules)

        text0, buttons0 = self.frames[0]
        btn0 = {b.command_id: b for b in buttons0}
        self.assertIn("1. 节拍基础", text0)
        self.assertIn("2. 饥饿系统", text0)
        self.assertIn("前置依赖：节拍基础", text0)
        self.assertIn("[未启用]", btn0["toggle:0"].label)
        self.assertIn("[未启用]", btn0["toggle:1"].label)
        self.assertIn("[未启用]", btn0["toggle:2"].label)
        self.assertIn("[已启用]", btn0["toggle:3"].label)
        self.assertFalse(any(cid.startswith(("up:", "down:")) for cid in btn0))

        text1, buttons1 = self.frames[1]
        btn1 = {b.command_id: b for b in buttons1}
        self.assertIn("[自动启用]", btn1["toggle:0"].label)
        self.assertIn("[自动启用]", btn1["toggle:1"].label)
        self.assertIn("[已启用]", btn1["toggle:2"].label)
        self.assertEqual(btn1["toggle:0"].normal_style, ("gold_enrod",))
        self.assertIn("被以下插件依赖：食堂购餐、饥饿系统", text1)
        self.assertIn("被以下插件依赖：食堂购餐", text1)

        confirm_text, confirm_btns = self.frames[2]
        self.assertIn("确认禁用插件", confirm_text)
        self.assertIn("节拍基础", confirm_text)
        self.assertIn("饥饿系统", confirm_text)
        self.assertIn("食堂购餐", confirm_text)
        self.assertEqual(
            [b.command_id for b in confirm_btns],
            ["confirm_disable", "cancel_disable"],
        )

        _, buttons3 = self.frames[3]
        btn3 = {b.command_id: b for b in buttons3}
        self.assertIn("[已启用]", btn3["toggle:2"].label)
        self.assertIn("[自动启用]", btn3["toggle:0"].label)

        _, buttons5 = self.frames[5]
        btn5 = {b.command_id: b for b in buttons5}
        self.assertIn("[未启用]", btn5["toggle:0"].label)
        self.assertIn("[未启用]", btn5["toggle:1"].label)
        self.assertIn("[未启用]", btn5["toggle:2"].label)
        self.assertIn("[已启用]", btn5["toggle:3"].label)

        reloaded = PluginStore(store_path).load()
        self.assertEqual(reloaded, PluginSelection())

    def _load_title_flow(self) -> Any:
        existing = sys.modules.get("Script.UI.Flow.title_flow")
        if existing is not None:
            return existing
        self.enterContext(mock.patch.dict(constant.panel_data))
        flow_pkg: Any = ModuleType("Script.UI.Flow")
        flow_pkg.__path__ = [str(Path(ROOT) / "Script" / "UI" / "Flow")]
        with mock.patch.dict(
            sys.modules, {"Script.UI.Flow": flow_pkg}, clear=False
        ):
            mod = importlib.import_module("Script.UI.Flow.title_flow")
        self.addCleanup(sys.modules.pop, "Script.UI.Flow.title_flow", None)
        return mod

    def test_dependency_cycle_banner_and_title_panel_entry(self) -> None:
        """依赖存在环路时面板展示警告；标题菜单包含插件管理入口并可打开后返回"""
        title_flow = self._load_title_flow()
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = PluginStore(tmpdir / "plugins.json")
        store.save(PluginSelection(enabled={"c1": True, "c2": True}))
        reg = PluginRegistry()
        reg.register(
            OptionalPluginSpec(
                plugin_id="c1",
                display_name="环一",
                modules=("opt.c1",),
                dependencies=("c2",),
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="c2",
                display_name="环二",
                modules=("opt.c2",),
                dependencies=("c1",),
            )
        )

        self.enterContext(mock.patch.object(plugins, "REGISTRY", reg))
        self.enterContext(mock.patch.object(plugins, "STORE", store))

        self.answers = ["3", "back"]
        title_flow.title_panel()

        self.assertEqual(self.answers, [])
        _, title_buttons = self.frames[0]
        self.assertTrue(any("插件管理" in b.label for b in title_buttons))
        plugin_text, _ = self.frames[1]
        self.assertIn("插件管理", plugin_text)
        self.assertIn("插件依赖警告", plugin_text)

    def test_title_load_entry_mounts_before_save_list_and_cleans_up_on_cancel(
        self,
    ) -> None:
        """标题界面选择读档前挂载插件；失败阻止进存档列表，取消返回标题卸载，成功进场景保留"""
        title_flow = self._load_title_flow()
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.TITLE)
        )
        events_log: list[str] = []

        self.enterContext(
            mock.patch.object(
                plugin_panel,
                "leave_session_after_failed_load",
                side_effect=lambda: events_log.append("leave"),
            )
        )

        self.answers = ["1"]
        with (
            mock.patch.object(
                plugin_panel,
                "enter_session_or_abort",
                return_value=False,
            ),
            mock.patch.object(
                see_save_info_panel.SeeSaveListPanel, "draw"
            ) as draw_spy,
        ):
            title_flow.title_panel()
        draw_spy.assert_not_called()
        self.assertEqual(events_log, [])

        self.answers = ["1"]
        with (
            mock.patch.object(
                plugin_panel,
                "enter_session_or_abort",
                side_effect=lambda _w: (events_log.append("enter"), True)[1],
            ),
            mock.patch.object(
                see_save_info_panel.SeeSaveListPanel,
                "draw",
                side_effect=lambda: events_log.append("save_list"),
            ),
        ):
            title_flow.title_panel()
        self.assertEqual(events_log, ["enter", "save_list", "leave"])

        events_log.clear()
        self.answers = ["1"]

        def fake_load_success() -> None:
            events_log.append("save_loaded")
            view.now_panel_id = constant.Panel.IN_SCENE

        with (
            mock.patch.object(
                plugin_panel,
                "enter_session_or_abort",
                side_effect=lambda _w: (events_log.append("enter"), True)[1],
            ),
            mock.patch.object(
                see_save_info_panel.SeeSaveListPanel,
                "draw",
                side_effect=fake_load_success,
            ),
        ):
            title_flow.title_panel()
        self.assertEqual(events_log, ["enter", "save_loaded"])
        self.assertEqual(view.now_panel_id, constant.Panel.IN_SCENE)

    def test_enter_session_or_abort_handles_order_load_and_on_load_errors(
        self,
    ) -> None:
        """enter_session_or_abort 在依赖错误、导入失败与 on_load 异常时均回退基础插件并切回标题"""
        waits: list[str] = []
        self.enterContext(
            mock.patch.object(
                draw.WaitDraw,
                "draw",
                autospec=True,
                side_effect=lambda widget: waits.append(widget.text),
            )
        )
        self.enterContext(
            mock.patch.object(
                view, "now_panel_id", constant.Panel.CREATOR_CHARACTER
            )
        )
        leave_spy = mock.Mock()
        self.enterContext(
            mock.patch.object(plugins.SESSION, "leave_session", leave_spy)
        )

        with mock.patch.object(
            plugins.SESSION,
            "enter_session",
            side_effect=plugins.PluginOrderError("环路测试"),
        ):
            self.assertFalse(plugin_panel.enter_session_or_abort(WIDTH))
        self.assertEqual(view.now_panel_id, constant.Panel.TITLE)
        self.assertEqual(leave_spy.call_count, 1)
        self.assertIn("环路测试", waits[-1])

        view.now_panel_id = constant.Panel.CREATOR_CHARACTER
        with mock.patch.object(
            plugins.SESSION,
            "enter_session",
            side_effect=plugins.PluginLoadError("bad_p", "opt.bad_p"),
        ):
            self.assertFalse(plugin_panel.enter_session_or_abort(WIDTH))
        self.assertEqual(view.now_panel_id, constant.Panel.TITLE)
        self.assertEqual(leave_spy.call_count, 2)
        self.assertIn("bad_p", waits[-1])

        view.now_panel_id = constant.Panel.CREATOR_CHARACTER
        with mock.patch.object(
            plugins.SESSION,
            "enter_session",
            side_effect=RuntimeError("on_load boom"),
        ):
            self.assertFalse(plugin_panel.enter_session_or_abort(WIDTH))
        self.assertEqual(view.now_panel_id, constant.Panel.TITLE)
        self.assertEqual(leave_spy.call_count, 3)
        self.assertIn("on_load boom", waits[-1])
