"""
主菜单可选插件管理面板与标题/读档接线快速测试
============================================
经真实 draw 绘制与 ScriptedUiPort 协议端口驱动 PluginManagePanel、title_panel 与
SeeSaveListPanel 读档回调，验证空态、切换开关、上下重排（含幽灵旧 id）、恢复默认、
顺序冲突警告、严格不导入未启用插件，以及读档前挂载与失败回退卸载。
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

from Script.Config import normal_config
from Script.Core import constant, flow_handle, io_init, save_handle
from Script.Modules import plugins
from Script.Modules.domains import country, playthrough
from Script.Modules.plugins import (
    OptionalPluginSpec,
    PluginRegistry,
    PluginSelection,
    PluginStore,
)
from Script.Modules.save_load import index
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
from tests import kernel_data, npc_templates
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

    def test_toggle_reorder_with_ghosts_reset_and_never_imports(self) -> None:
        """验证面板展示名称/描述/插槽/徽章、即时持久化开关、含幽灵 id 单击重排、恢复默认与零导入"""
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
        store.save(
            PluginSelection(
                enabled={"p1": False},
                order=("ghost_top", "p1", "ghost_mid", "p2"),
            )
        )
        reg = PluginRegistry()
        reg.register(
            OptionalPluginSpec(
                plugin_id="p1",
                display_name="诊断插件",
                description="检查运行期状态异常",
                modules=(sentinel,),
                slot="before_reset",
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="p2",
                display_name="遥测插件",
                description="统计对局步数",
                modules=("nonexistent.telemetry.mod",),
                default_enabled=True,
                slot="outermost",
            )
        )

        self.answers = ["toggle:0", "up:1", "down:0", "reset", "back"]
        plugin_panel.PluginManagePanel(WIDTH, registry=reg, store=store).draw()

        self.assertEqual(self.answers, [])
        self.assertFalse(any(isinstance(req, Pause) for req in self.requests))
        self.assertFalse(marker.exists())
        self.assertNotIn(sentinel, sys.modules)

        text0, buttons0 = self.frames[0]
        self.assertIn("1. 诊断插件 [复位前]", text0)
        self.assertIn("检查运行期状态异常", text0)
        self.assertIn("2. 遥测插件 [最外层]", text0)
        self.assertIn("统计对局步数", text0)
        btn0_by_val = {b.command_id: b for b in buttons0}
        self.assertIn("[未启用]", btn0_by_val["toggle:0"].label)
        self.assertEqual(btn0_by_val["toggle:0"].normal_style, ("standard",))
        self.assertIn("[已启用]", btn0_by_val["toggle:1"].label)
        self.assertEqual(btn0_by_val["toggle:1"].normal_style, ("gold_enrod",))
        self.assertNotIn("up:0", btn0_by_val)
        self.assertIn("down:0", btn0_by_val)
        self.assertIn("up:1", btn0_by_val)
        self.assertNotIn("down:1", btn0_by_val)

        _, buttons1 = self.frames[1]
        btn1_by_val = {b.command_id: b for b in buttons1}
        self.assertIn("[已启用]", btn1_by_val["toggle:0"].label)
        self.assertEqual(btn1_by_val["toggle:0"].normal_style, ("gold_enrod",))

        text2, _ = self.frames[2]
        self.assertIn("1. 遥测插件 [最外层]", text2)
        self.assertIn("2. 诊断插件 [复位前]", text2)

        text3, _ = self.frames[3]
        self.assertIn("1. 诊断插件 [复位前]", text3)
        self.assertIn("2. 遥测插件 [最外层]", text3)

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

    def test_order_conflict_banner_and_title_panel_entry(self) -> None:
        """顺序约束存在环路时面板展示警告；标题菜单包含插件管理入口并可打开后返回"""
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
                before=("c2",),
            )
        )
        reg.register(
            OptionalPluginSpec(
                plugin_id="c2",
                display_name="环二",
                modules=("opt.c2",),
                before=("c1",),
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
        self.assertIn("顺序约束警告", plugin_text)

    def test_save_list_panel_before_load_and_on_load_failed_hooks(self) -> None:
        """SeeSaveListPanel 在读档前调用 before_load，出错阻止读档；SaveRefused 后调用 on_load_failed"""
        self.enterContext(npc_templates.only(npc_templates.template()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))
        self.enterContext(
            mock.patch.object(
                save_handle,
                "_get_save_info_path",
                lambda: str(Path(folder) / "save_info.json"),
            )
        )
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "max_save", 3)
        )
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "save_page", 3)
        )
        self.enterContext(mock.patch.object(view, "back_save_panel", False))
        self.world.chara(0, "博士")
        kernel_data.written(country.fill)
        kernel_data.written(playthrough.reset_difficulty_and_birth)
        save_handle.establish_save("0")
        save_handle.establish_save("auto")

        waits: list[str] = []
        self.enterContext(
            mock.patch.object(
                draw.WaitDraw,
                "draw",
                autospec=True,
                side_effect=lambda widget: waits.append(widget.text),
            )
        )

        events_log: list[str] = []
        self.answers = ["0", "0", "0", "返回"]
        with mock.patch.object(save_handle, "input_load_save") as load_spy:
            see_save_info_panel.SeeSaveListPanel(
                WIDTH,
                False,
                before_load=lambda: "插件冲突测试原因",
                on_load_failed=lambda: events_log.append("cleanup"),
            ).draw()
        load_spy.assert_not_called()
        self.assertEqual(events_log, [])
        self.assertEqual(len(waits), 1)
        self.assertIn("插件冲突测试原因", waits[0])

        waits.clear()
        self.answers = ["auto", "0", "0", "返回"]
        with mock.patch.object(
            save_handle,
            "input_load_save",
            side_effect=index.SaveRefused("测试损坏"),
        ):
            see_save_info_panel.SeeSaveListPanel(
                WIDTH,
                False,
                before_load=lambda: (events_log.append("before_auto"), None)[1],
                on_load_failed=lambda: events_log.append("failed_auto"),
            ).draw()
        self.assertEqual(events_log, ["before_auto", "failed_auto"])
        self.assertEqual(len(waits), 1)
        self.assertIn("测试损坏", waits[0])

    def test_enter_session_or_abort_handles_order_and_load_errors(self) -> None:
        """enter_session_or_abort 在插件顺序冲突或导入失败时回退基础插件并切回标题面板"""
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
