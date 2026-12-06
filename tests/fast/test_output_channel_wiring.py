"""
游戏输出接入叙事与交互面板双通道的单元测试。
验证结算输出、面板内剧情输出、已登记面板、嵌套面板与异常展开后各类输出落入对应通道。
验证模态选项提示、直接交互提示以及面板外按钮控件均经面板通道发送。
"""

from collections.abc import Callable
from types import SimpleNamespace
from unittest import mock

from Script.Config import normal_config
from Script.Core import constant, flow_handle, io_init
from Script.Design import handle_panel
from Script.Modules.gameplay_resolution import (
    instruct_hooks,
    narrative_hooks,
    pregnancy_hooks,
    settle_hooks,
    ui_hooks,
)
from Script.Modules.tk_ui import narrative_callbacks, player_pick
from Script.Protocol import (
    ButtonOp,
    ClearButtonsOp,
    ImageButtonOp,
    NarrativeChunk,
    PanelChunk,
    RenderChunk,
    ScriptedUiPort,
    StoryPacket,
    SummaryPacket,
    UiRequest,
    UiResponse,
    script,
)
from Script.Protocol.delta_events import DeltaEntry
from Script.Protocol.narrative_payloads import Divider, RichText, StoryPayload
from Script.UI.Moudle import draw
from Script.UI.Panel import chat_ai_panel, condom_panel, input_name_panel
from tests.fast.base import FastTestCase

OUTER = 990001
""" 测试登记的外层面板 id """
INNER = 990002
""" 测试登记的内层面板 id """


class Interrupt(BaseException):
    """测试在叙事钩子绘制期间抛出的 BaseException 子类，用于验证异常展开后的通道恢复。"""


def _text(self: draw.NormalDraw | draw.LineDraw) -> None:
    if self.text == "boom":
        raise Interrupt
    io_init.era_print(self.text)


def _image(self: draw.ImageDraw) -> None:
    if self.image_name == "boom":
        raise Interrupt
    io_init.image_print(self.image_name)


def _button(self: draw.CenterButton) -> None:
    flow_handle.print_cmd(self.text, self.return_text)


def _menu(label: str) -> str:
    io_init.era_print(f"{label} header\n")
    flow_handle.print_cmd(f"[{label}]", label)
    return flow_handle.askfor_all([label])


class OutputChannelWiringTest(FastTestCase):
    """验证游戏输出在叙事、面板内剧情、已登记面板、嵌套展开、交互提示与面板外控件下均进入对应协议通道。"""

    def setUp(self) -> None:
        """
        调用父类准备方法，将 NormalDraw、WaitDraw 与 LineDraw 的 draw 替换为 _text。
        将 ImageDraw 与 CenterButton 的 draw 分别替换为 _image 与 _button。
        隔离 constant.panel_data，并创建由 self.answers 按序应答的 ScriptedUiPort。
        将 io_init._port 临时替换为该测试端口。
        """
        super().setUp()
        for cls in (
            draw.NormalDraw,
            draw.WaitDraw,
            draw.LineDraw,
        ):
            self.enterContext(mock.patch.object(cls, "draw", _text))
        self.enterContext(mock.patch.object(draw.ImageDraw, "draw", _image))
        self.enterContext(mock.patch.object(draw.CenterButton, "draw", _button))
        self.enterContext(mock.patch.dict(constant.panel_data))
        self.port = ScriptedUiPort(self._answer)
        self.answers: list[str] = []
        self.enterContext(mock.patch.object(io_init, "_port", self.port))

    def _answer(self, request: UiRequest) -> UiResponse:
        return script(self.answers.pop(0))(request)

    def _register(self, panel: int, body: Callable[[], object]) -> None:
        handle_panel.add_panel(panel)(body)

    def _channels(self) -> dict[str, str]:
        self.port.flush()
        found: dict[str, str] = {}
        for event in self.port.events:
            if isinstance(event, RenderChunk):
                self.assertIn(type(event), (NarrativeChunk, PanelChunk))
            elif not isinstance(event, StoryPacket | SummaryPacket):
                continue
            for op in event.ops:
                if isinstance(event, NarrativeChunk):
                    self.assertNotIsInstance(
                        op, ButtonOp | ImageButtonOp | ClearButtonsOp
                    )
                key = next(
                    (
                        getattr(op, name)
                        for name in ("text", "label", "asset_id", "color")
                        if hasattr(op, name)
                    ),
                    None,
                )
                if key is not None:
                    found[str(key).strip()] = type(event).__name__
        return found

    def test_settlement_output_plays_on_narrative_channel(self) -> None:
        """
        验证提示文本与分隔线落入 StoryPacket，结算文本落入数值包 SummaryPacket。
        验证普通文本、图片与背景色各自实际出现在 NarrativeChunk 中。
        验证随后调用 ui_hooks.clear_buttons() 单独产出一条仅含 ClearButtonsOp(None) 的 PanelChunk。
        """
        narrative_hooks.emit_notice_text("notice line")
        settle_hooks.emit_settle_text("settle line")
        io_init.era_print("story line")
        narrative_hooks.emit_story(StoryPayload(notice=(Divider("="),)))
        io_init.image_print("portrait")
        io_init.set_background("#000")
        ui_hooks.clear_buttons()
        self.port.flush()
        chunks = [e for e in self.port.events if isinstance(e, RenderChunk)]
        self.assertIsInstance(chunks[-1], PanelChunk)
        self.assertEqual(chunks[-1].ops, (ClearButtonsOp(None),))
        self.assertTrue(
            all(type(chunk) is NarrativeChunk for chunk in chunks[:-1])
        )
        channels = self._channels()
        self.assertEqual(channels["notice line"], "StoryPacket")
        self.assertEqual(channels["settle line"], "SummaryPacket")
        self.assertEqual(channels["story line"], "NarrativeChunk")
        self.assertEqual(
            channels["=" * normal_config.config_normal.text_width],
            "StoryPacket",
        )
        for key in ("portrait", "#000"):
            self.assertEqual(channels[key], "NarrativeChunk", key)

    def test_narrative_inside_panel_goes_to_narrative_channel(self) -> None:
        """
        验证面板内发出的图片落入 NarrativeChunk，
        提示、分隔线、富文本口上、补齐提示与文本AI流式预览落入 StoryPacket，数值变化与结算落入 SummaryPacket。
        验证叙事钩子抛出 BaseException 子类 Interrupt 后，外层面板继续绘制的标题与按钮仍留在 PanelChunk。
        验证面板运行前后的普通文本均落入 NarrativeChunk。
        """

        def body() -> None:
            _menu("open")
            narrative_hooks.emit_notice_text("panel notice")
            ui_hooks.emit_delta(
                (DeltaEntry("A", "hp", 1),), source="t", summary_text="delta"
            )
            narrative_hooks.emit_story(
                StoryPayload(
                    notice=(Divider("~"),), story=(RichText("talk line"),)
                )
            )
            ui_hooks.emit_image("scene picture")
            settle_hooks.emit_settle_text("settle in panel")
            narrative_callbacks.publish_filled("filled notice")
            with narrative_hooks.story_group():
                chat_ai_panel.DrawOutput().show("ai line")
            with self.assertRaises(Interrupt):
                ui_hooks.emit_image("boom")
            _menu("still")

        self._register(OUTER, body)
        self.answers.extend(["open", "still"])
        io_init.era_print("before\n")
        constant.panel_data[OUTER]()
        io_init.era_print("after\n")
        channels = self._channels()
        narrative = (
            "scene picture",
            "before",
            "after",
        )
        for key in narrative:
            self.assertEqual(channels[key], "NarrativeChunk", key)
        for key in ("delta", "settle in panel"):
            self.assertEqual(channels[key], "SummaryPacket", key)
        for key in (
            "panel notice",
            "~" * normal_config.config_normal.text_width,
            "talk line",
            "filled notice",
            "ai line",
        ):
            self.assertEqual(channels[key], "StoryPacket", key)
        for key in ("open header", "[open]", "still header", "[still]"):
            self.assertEqual(channels[key], "PanelChunk", key)

    def test_direct_ai_chat_reply_goes_to_narrative_channel(self) -> None:
        """
        验证直接对话界面 direct_chat_with_ai 作为已登记面板运行时，AI 回复文本落入 StoryPacket。
        验证同一界面内的 [返回] 按钮保持在 PanelChunk。
        """
        settings = SimpleNamespace(ai_chat_setting={14: 0})
        patches = (
            mock.patch.object(
                chat_ai_panel.handle_premise,
                "handle_ai_chat_on",
                return_value=True,
            ),
            mock.patch.object(
                chat_ai_panel.panel.AskForOneMessage, "draw", return_value="hi"
            ),
            mock.patch.object(
                chat_ai_panel.handle_chat_ai,
                "judge_use_text_ai",
                return_value="ai reply",
            ),
            mock.patch.object(normal_config, "ai_setting", settings),
        )
        for patch in patches:
            self.enterContext(patch)
        self._register(OUTER, chat_ai_panel.direct_chat_with_ai)
        self.answers.append("返回")
        constant.panel_data[OUTER]()
        channels = self._channels()
        replies = [key for key in channels if key.endswith("ai reply")]
        self.assertEqual(len(replies), 1)
        self.assertEqual(channels[replies[0]], "StoryPacket")
        self.assertEqual(channels["[返回]"], "PanelChunk")

    def test_registered_panel_draws_on_panel_channel(self) -> None:
        """
        验证带草稿缓冲的面板 id 与主场景、标题两个 UNDRAFTED 面板 id 均在面板通道内绘制。
        验证面板内的标题文本与按钮均落入 PanelChunk。
        验证面板运行前后的普通文本均落入 NarrativeChunk。
        """
        for panel in (OUTER, constant.Panel.IN_SCENE, constant.Panel.TITLE):
            self.port.events.clear()
            self._register(panel, lambda: _menu("go"))
            self.answers.append("go")
            io_init.era_print("before\n")
            constant.panel_data[panel]()
            io_init.era_print("after\n")
            channels = self._channels()
            self.assertEqual(channels["before"], "NarrativeChunk", panel)
            self.assertEqual(channels["go header"], "PanelChunk", panel)
            self.assertEqual(channels["[go]"], "PanelChunk", panel)
            self.assertEqual(channels["after"], "NarrativeChunk", panel)

    def test_nested_panel_and_prompt_keep_panel_channel(self) -> None:
        """
        验证外层面板打开内层面板且内层弹出确认提示时，各层内容与返回外层后的输出都保持在 PanelChunk。
        验证退出外层面板后，之后的普通文本恢复为 NarrativeChunk。
        验证四条预设应答在流程结束后全部被消耗。
        """

        def outer() -> None:
            flow_handle.print_cmd("[open]", "open", constant.panel_data[INNER])
            flow_handle.askfor_all(["open"])
            io_init.era_print("outer tail\n")
            _menu("done")

        def inner() -> None:
            _menu("inner")
            ui_hooks.emit_confirm("sure?")

        self._register(OUTER, outer)
        self._register(INNER, inner)
        self.answers.extend(["open", "inner", "确定", "done"])
        constant.panel_data[OUTER]()
        io_init.era_print("after\n")
        channels = self._channels()
        for key in ("[open]", "[inner]", "sure?", "[确定]", "outer tail"):
            self.assertEqual(channels[key], "PanelChunk", key)
        self.assertEqual(channels["[done]"], "PanelChunk")
        self.assertEqual(channels["after"], "NarrativeChunk")
        self.assertEqual(self.answers, [])

    def test_unwind_restores_enclosing_channel(self) -> None:
        """
        验证内层面板抛出 BaseException 子类 Back 并被外层捕获后，外层输出仍保持在 PanelChunk。
        验证外层面板抛出 LeftGame 展开退出后，之后的普通文本恢复为 NarrativeChunk。
        """

        def inner() -> None:
            _menu("inner")
            raise player_pick.Back

        def outer() -> None:
            try:
                constant.panel_data[INNER]()
            except player_pick.Back:
                pass
            _menu("still")
            raise player_pick.LeftGame

        self._register(OUTER, outer)
        self._register(INNER, inner)
        self.answers.extend(["inner", "still"])
        with self.assertRaises(player_pick.LeftGame):
            constant.panel_data[OUTER]()
        io_init.era_print("after\n")
        channels = self._channels()
        self.assertEqual(channels["still header"], "PanelChunk")
        self.assertEqual(channels["[still]"], "PanelChunk")
        self.assertEqual(channels["after"], "NarrativeChunk")

    def test_controls_outside_panel_go_to_panel_channel(self) -> None:
        """
        验证在任意面板作用域之外发送的文本按钮、图片按钮与清除按钮操作仍进入 PanelChunk。
        验证穿插在按钮操作前后的普通文本输出均保持在 NarrativeChunk。
        """
        io_init.era_print("story\n")
        io_init.io_print_cmd("[stray]", "stray")
        io_init.io_print_image_cmd("icon", "stray")
        io_init.io_clear_cmd("stray")
        io_init.era_print("more story\n")
        channels = self._channels()
        self.assertEqual(
            channels,
            {
                "story": "NarrativeChunk",
                "[stray]": "PanelChunk",
                "icon": "PanelChunk",
                "more story": "NarrativeChunk",
            },
        )

    def test_settlement_choice_prompt_draws_on_panel_channel(self) -> None:
        """
        验证结算文本之间由 ui_hooks.emit_confirm 弹出的确认提示及 [确定]、[返回] 按钮进入 PanelChunk。
        验证该确认提示返回 True。
        验证确认提示前后的结算文本均保持在 NarrativeChunk。
        """
        self.answers.append("确定")
        io_init.era_print("settle before\n")
        self.assertTrue(ui_hooks.emit_confirm("sure?"))
        io_init.era_print("settle after\n")
        channels = self._channels()
        self.assertEqual(channels["settle before"], "NarrativeChunk")
        self.assertEqual(channels["sure?"], "PanelChunk")
        self.assertEqual(channels["[确定]"], "PanelChunk")
        self.assertEqual(channels["[返回]"], "PanelChunk")
        self.assertEqual(channels["settle after"], "NarrativeChunk")

    def test_direct_prompts_draw_on_panel_channel(self) -> None:
        """
        验证替换底层绘制后，pregnancy_hooks.ask_name 与 instruct_hooks.select_condom 均在 PanelChunk 输出。
        验证两个回调分别返回预期应答。
        验证两次调用之间与之后的普通文本均保持在 NarrativeChunk。
        """
        self.answers.extend(["name", "condom"])
        name_panel = mock.patch.object(
            input_name_panel,
            "input_name_func",
            lambda ask_text, validator=None: _menu("name"),
        )
        condom_draw = mock.patch.object(
            condom_panel.Condom_Select_Panel,
            "draw",
            lambda self: {"op": _menu("condom")},
        )
        with name_panel, condom_draw:
            self.assertEqual(
                pregnancy_hooks.ask_name("child?", lambda name: None), "name"
            )
            io_init.era_print("between\n")
            self.assertEqual(
                instruct_hooks.select_condom("drink"), {"op": "condom"}
            )
        io_init.era_print("after\n")
        channels = self._channels()
        for key in ("[name]", "name header", "[condom]", "condom header"):
            self.assertEqual(channels[key], "PanelChunk", key)
        self.assertEqual(channels["between"], "NarrativeChunk")
        self.assertEqual(channels["after"], "NarrativeChunk")
