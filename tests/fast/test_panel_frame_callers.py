"""
后端整帧面板边界调用方单元测试。
验证 InScenePanel 单次重绘产出单个原子 PanelChunk(replace=True) 且不被 SkipPauses 拆分，
验证 askfor_all / askfor_int 在无效输入与回调输出时追加而在面板通道返回前标记下一帧覆写，
并验证 player_pick._round 与 start_flow.start_frame 在清命令后立即开启整帧覆写。
"""

import json
import os
import subprocess
import sys
from unittest import mock

from Script.Core import constant, flow_handle, io_init, py_cmd
from Script.Modules.tk_ui import player_pick, start_flow
from Script.Protocol import (
    ButtonOp,
    ClearButtonsOp,
    NarrativeChunk,
    PanelChunk,
    Pause,
    ScriptedUiPort,
    TextOp,
    script,
)
from Script.UI.Moudle import view
from tests.fast.base import FastTestCase
from tests.world import ROOT

IN_SCENE_CHILD = """
import json
import sys
from types import ModuleType, SimpleNamespace as NS
from unittest import mock

img_cat = ModuleType("Script.Core.image_catalog")
sys.modules["Script.Core.image_catalog"] = img_cat

from Script.Config import game_config, normal_config
normal_config.init_normal_config()
game_config.config_draw_setting_option = {1: ["1"]}
normal_config.system_setting.draw_setting = {1: 0, 10: 0}
normal_config.system_setting.scene_panel_show = [0, 0, 0, 0, 0]
normal_config.system_setting.base_setting = {}

from Script.Core import constant, flow_handle, io_init
from Script.Design import (
    attr_text,
    character_behavior,
    handle_premise,
    map_handle,
)
from Script.Modules.domains import activity, identity, modes
from Script.Protocol import (
    Choose,
    PanelChunk,
    ScriptedUiPort,
    SkipPauses,
    script,
)
from Script.UI.Moudle import draw, view
from Script.UI.Panel import (
    character_info_head,
    game_info_panel,
    in_scene_panel,
    see_instruct_panel,
)

port = ScriptedUiPort(script("stay", "leave"), session_id="s")
io_init.configure(port)
view.now_panel_id = constant.Panel.IN_SCENE

class ManyInstructs:
    def __init__(self, width):
        self.return_list = ["stay", "leave"]
    def draw(self):
        for idx in range(270):
            io_init.era_print(f"cmd-{idx}\\n")
        flow_handle.print_cmd("停留", "stay", lambda: None)
        flow_handle.print_cmd("离开", "leave", self._leave)
    def _leave(self):
        view.now_panel_id = constant.Panel.TITLE

class DummyHead:
    def __init__(self, cid, width):
        self.return_list = []
        self.draw_list = []

class DummyTime:
    def __init__(self, width):
        pass
    def draw(self):
        io_init.era_print("time\\n")

with (
    mock.patch.object(see_instruct_panel, "SeeInstructPanel", ManyInstructs),
    mock.patch.object(character_info_head, "CharacterInfoHead", DummyHead),
    mock.patch.object(game_info_panel, "GameTimeInfoPanel", DummyTime),
    mock.patch.object(identity, "of", lambda cid: NS(cid=0)),
    mock.patch.object(activity, "position", lambda cid: ["a"]),
    mock.patch.object(activity, "target", lambda cid: 0),
    mock.patch.object(modes, "group_sex", lambda: False),
    mock.patch.object(
        map_handle, "get_map_system_path_str_for_list", lambda pos: "p"
    ),
    mock.patch.dict(constant.scene_data, {"p": NS()}, clear=False),
    mock.patch.object(character_behavior, "scene_characters", lambda s: []),
    mock.patch.object(attr_text, "get_scene_path_text", lambda pos: "p"),
    mock.patch.object(handle_premise, "handle_place_door_close", lambda cid: 0),
    mock.patch.object(
        handle_premise, "handle_hidden_sex_mode_ge_1", lambda cid: 0
    ),
    mock.patch.object(
        draw.NormalDraw, "draw", lambda self: io_init.era_print(self.text)
    ),
    mock.patch.object(
        draw.TitleLineDraw,
        "draw",
        lambda self: io_init.era_print("== title ==\\n"),
    ),
):
    with io_init.channel("panel"):
        in_scene_panel.InScenePanel(100).draw()

summary = [
    [
        type(ev).__name__,
        ev.replace if isinstance(ev, PanelChunk) else None,
        len(ev.ops) if isinstance(ev, PanelChunk) else None,
        ev.enabled if isinstance(ev, SkipPauses) else None,
    ]
    for ev in port.events
]
print(json.dumps(summary))
"""
"""在独立子进程中驱动 InScenePanel 单轮重绘并输出后端协议事件摘要的脚本。"""


class PanelFrameCallersTest(FastTestCase):
    """验证后端主场景、输入询问与主流程循环的整帧面板协议行为。"""

    def setUp(self) -> None:
        """清理命令映射，避免测试间残留绑定。"""
        super().setUp()
        self.addCleanup(flow_handle.cmd_map.clear)

    def test_askfor_all_invalid_append_callback_feedback_and_valid_replace(
        self,
    ) -> None:
        """验证面板通道内 askfor_all 无效输入与回调停顿反馈均 replace=False 追加，返回后下一帧为 replace=True。"""
        port = ScriptedUiPort(script("bad", "1", "", "2"), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))

        def buy_action() -> None:
            io_init.era_print("购买成功!\n")
            flow_handle.askfor_wait()

        with io_init.channel("panel"):
            io_init.begin_panel_frame()
            flow_handle.print_cmd("购买", "1", buy_action)
            flow_handle.print_cmd("退出", "2")
            first = flow_handle.askfor_all(["1", "2"])
            py_cmd.clr_cmd()
            flow_handle.print_cmd("重绘", "2")
            second = flow_handle.askfor_all(["2"])

        self.assertEqual((first, second), ("1", "2"))
        panels = [ev for ev in port.events if isinstance(ev, PanelChunk)]
        self.assertEqual(
            [ev.replace for ev in panels], [True, False, False, True]
        )
        self.assertIn(ButtonOp("购买", "1"), panels[0].ops)
        self.assertTrue(
            any(
                isinstance(op, TextOp) and "无效" in op.text
                for op in panels[1].ops
            )
        )
        self.assertTrue(
            any(
                isinstance(op, TextOp) and "购买成功!" in op.text
                for op in panels[2].ops
            )
        )
        self.assertIn(ButtonOp("重绘", "2"), panels[3].ops)
        self.assertTrue(any(isinstance(ev, Pause) for ev in port.events))

    def test_askfor_all_preserves_unpaused_callback_feedback(self) -> None:
        """验证回调通过普通绘制输出反馈但不停顿时，askfor_all 返回不会丢弃该反馈，并随下一帧 replace=True 一起送出。"""
        port = ScriptedUiPort(script("1", "2"), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))

        def claim_bonus() -> None:
            io_init.era_print("解锁成功\n")

        with io_init.channel("panel"):
            io_init.begin_panel_frame()
            flow_handle.print_cmd("领取", "1", claim_bonus)
            flow_handle.print_cmd("返回", "2")
            first = flow_handle.askfor_all(["1", "2"])
            py_cmd.clr_cmd()
            flow_handle.print_cmd("重绘", "2")
            second = flow_handle.askfor_all(["2"])

        self.assertEqual((first, second), ("1", "2"))
        panels = [ev for ev in port.events if isinstance(ev, PanelChunk)]
        self.assertEqual([ev.replace for ev in panels], [True, True])
        self.assertTrue(
            any(
                isinstance(op, TextOp) and "解锁成功" in op.text
                for op in panels[1].ops
            )
        )
        self.assertIn(ButtonOp("重绘", "2"), panels[1].ops)

    def test_askfor_int_and_narrative_channel_behavior(self) -> None:
        """验证 askfor_int 在面板通道返回前标记下一帧覆写且保留合法选择回显，在叙事通道不触发面板覆写。"""
        panel_port = ScriptedUiPort(script("99", "1"), session_id="s")
        with mock.patch.object(io_init, "_port", panel_port):
            with io_init.channel("panel"):
                io_init.begin_panel_frame()
                io_init.era_print("pick int\n")
                picked = flow_handle.askfor_int(["1"])
                io_init.era_print("next\n")
                panel_port.flush()
        self.assertEqual(picked, "1")
        chunks = [ev for ev in panel_port.events if isinstance(ev, PanelChunk)]
        self.assertEqual([c.replace for c in chunks], [True, False, True])
        self.assertEqual(chunks[2].ops, (TextOp("1\n\n"), TextOp("next\n")))

        narr_port = ScriptedUiPort(script("1"), session_id="s")
        with mock.patch.object(io_init, "_port", narr_port):
            chosen = flow_handle.askfor_all(["1"])
            narr_port.flush()
        self.assertEqual(chosen, "1")
        self.assertEqual(
            [ev for ev in narr_port.events if isinstance(ev, NarrativeChunk)],
            [NarrativeChunk("s", 2, (TextOp("1\n"),))],
        )

    def test_in_scene_panel_emits_single_atomic_panel_chunk_per_redraw(
        self,
    ) -> None:
        """验证 InScenePanel 单轮重绘先发 SkipPauses(False)，再产出单个超过 256 条指令的 PanelChunk(replace=True)。"""
        result = subprocess.run(
            [sys.executable, "-c", IN_SCENE_CHILD],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        summary = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(
            [row[0] for row in summary],
            [
                "SkipPauses",
                "PanelChunk",
                "Choose",
                "SkipPauses",
                "PanelChunk",
                "Choose",
            ],
        )
        self.assertEqual(summary[0][3], False)
        self.assertEqual(summary[1][1], True)
        self.assertGreater(summary[1][2], 270)
        self.assertEqual(summary[3][3], False)
        self.assertEqual(summary[4][1], True)
        self.assertGreater(summary[4][2], 270)

    def test_round_and_start_frame_begin_panel_frame_after_clr_cmd(
        self,
    ) -> None:
        """验证 player_pick._round 与 start_flow.start_frame 在清命令后调用 begin_panel_frame 丢弃 ClearButtonsOp。"""
        port = ScriptedUiPort(script(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))

        def draw_game_panel() -> None:
            with io_init.channel("panel"):
                io_init.era_print("in-game\n")
                port.flush()

        self.enterContext(
            mock.patch.dict(constant.panel_data, {9991: draw_game_panel})
        )
        self.enterContext(mock.patch.object(view, "now_panel_id", 9991))
        player_pick._round()
        self.assertEqual(
            port.events,
            [PanelChunk("s", 1, (TextOp("in-game\n"),), replace=True)],
        )
        self.assertFalse(
            any(
                isinstance(op, ClearButtonsOp)
                for ev in port.events
                if isinstance(ev, PanelChunk)
                for op in ev.ops
            )
        )

        port2 = ScriptedUiPort(script(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port2))

        class Done(Exception):
            """用于单轮后结束 start_frame 循环的哨兵异常。"""

        def draw_title() -> None:
            with io_init.channel("panel"):
                io_init.era_print("title\n")
                port2.flush()
            raise Done

        from Script.Kernel import core
        from Script.Modules import load_order

        self.enterContext(mock.patch.object(core, "load", lambda *a: None))
        self.enterContext(mock.patch.object(load_order, "LOAD_ORDER", ()))
        self.enterContext(
            mock.patch.dict(
                constant.panel_data, {constant.Panel.TITLE: draw_title}
            )
        )
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.TITLE)
        )
        with self.assertRaises(Done):
            start_flow.start_frame()
        self.assertEqual(
            port2.events,
            [PanelChunk("s", 1, (TextOp("title\n"),), replace=True)],
        )
