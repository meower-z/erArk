"""
叙事片段即时输出、空口上折叠与分类回归测试
==========================================
- EmitNarrativePiecesTest：验证 narrative_callbacks.emit_narrative_pieces 在叙事通道输出文本与图片指令。
- DrawOutputTest：验证 DrawOutput 首次输出钩子、基础样式与 streamed/emitted 状态迁移。
- ProcessStreamResponseTest：验证非直接对话流式路径的反斜杠保留、空格保留、空流回退与中断处理。
- EmptyTalkStoryTest：验证展开后为空的口上不追加孤立换行，纯提示连续合并且无提示时不发空包。
- ReadingAndOfficialClassificationTest：验证读书常规摘要与读完提示分流，以及公务事件跳过卡正文归入剧情段。
"""

import datetime
from collections.abc import Iterable, Iterator
from unittest import mock

from Script.Config import game_config
from Script.Core import constant, game_type, io_init
from Script.Design import handle_chat_ai, talk
from Script.Frontend.Tk.paging import block
from Script.Kernel import core
from Script.Modules.domains import activity, chara_life, modes
from Script.Modules.gameplay_resolution import (
    instruct_hooks,
    narrative_hooks,
    working,
)
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    ImageOp,
    NarrativeChunk,
    NarrativeOp,
    ScriptedUiPort,
    StoryPacket,
    TextOp,
    default_first_option,
)
from Script.Protocol.narrative_payloads import Image, RichText, Text
from Script.Settle import default
from Script.UI.Moudle import draw
from Script.UI.Panel import chat_ai_panel
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import Rig

BLANK = constant.Behavior.SHARE_BLANKLY
""" 测试口上分支使用的基础行为编号。 """
TARGET = 1
""" 测试目标角色编号。 """


def ops_text(ops: tuple[NarrativeOp, ...]) -> str:
    """
    按顺序拼接叙事指令序列中全部 TextOp 的文本内容。
    Keyword arguments:
    ops -- tuple[NarrativeOp, ...]，待提取文本的叙事指令元组
    Return arguments:
    str -- 拼接后的纯文本
    """
    return "".join(op.text for op in ops if isinstance(op, TextOp))


class RecordingOutput:
    """记录 show、finish 与 flush 调用序列的轻量测试输出对象。"""

    def __init__(self) -> None:
        """初始化空调用日志列表与可见正文标记。"""
        self.log: list[tuple[str, object]] = []
        self._visible = False

    def show(self, text: str, *, full_width: bool = False) -> None:
        """记录单次文本输出调用及其全宽标志。"""
        if not full_width and text.strip():
            self._visible = True
        self.log.append(("show", (text, full_width)))

    def finish(self, interruption: str = "") -> bool:
        """记录流式收尾调用并返回是否已提交可见正文。"""
        self.log.append(("finish", interruption))
        return self._visible

    def flush(self) -> None:
        """记录刷新调用。"""
        self.log.append(("flush", None))

    def flushing[T](self, items: Iterable[T]) -> Iterator[T]:
        """逐项产出输入并在每项之后记录一次刷新。"""
        for item in items:
            yield item
            self.flush()


class EmitNarrativePiecesTest(FastTestCase):
    """narrative_callbacks.emit_narrative_pieces 通道与渲染指令测试。"""

    def test_emits_text_and_image_ops_in_narrative_channel(self) -> None:
        """验证在 panel 通道中调用 emit_narrative_pieces 仍通过叙事通道发出 TextOp 与 ImageOp。"""
        port = ScriptedUiPort(default_first_option(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))
        pieces = (
            Text("抬头\n", style="gold_enrod"),
            Image("logo.png"),
            RichText("正<bold>文</bold>", base_style="阿米娅"),
        )
        with io_init.channel("panel"):
            narrative_callbacks.emit_narrative_pieces(pieces)
        port.flush()
        self.assertEqual([type(ev) for ev in port.events], [NarrativeChunk])
        chunk = port.events[0]
        assert isinstance(chunk, NarrativeChunk)
        self.assertEqual(chunk.ops[0], TextOp("抬头\n", ("gold_enrod",)))
        self.assertEqual(chunk.ops[1], ImageOp("logo.png"))
        self.assertIn(TextOp("正", ("阿米娅",)), chunk.ops[2:])


class DrawOutputTest(FastTestCase):
    """chat_ai_panel.DrawOutput 首次输出回调、样式与状态标记测试。"""

    def test_first_output_gate_style_and_flags(self) -> None:
        """验证 on_first_output 仅在首次输出前触发一次，full_width 保持 standard 且不置 streamed。"""
        log: list[tuple[str, object]] = []

        def record_draw(self_draw: draw.NormalDraw) -> None:
            log.append(
                ("draw", (self_draw.text, self_draw.style, self_draw.width))
            )

        def record_print(
            text: str,
            style: str | tuple[str, ...] = "standard",
            tooltip: str = "",
        ) -> None:
            log.append(("print", (text, style)))

        self.enterContext(
            mock.patch.object(draw.NormalDraw, "draw", record_draw)
        )
        self.enterContext(mock.patch.object(io_init, "era_print", record_print))
        out = chat_ai_panel.DrawOutput(
            base_style="阿米娅",
            on_first_output=lambda: log.append(("prefix", None)),
        )
        self.assertFalse(out.emitted)
        self.assertFalse(out.streamed)
        out.show("提示", full_width=True)
        self.assertTrue(out.emitted)
        self.assertFalse(out.streamed)
        out.show("流式块")
        self.assertTrue(out.emitted)
        self.assertTrue(out.streamed)
        self.assertTrue(out.finish())
        self.assertEqual(
            log,
            [
                ("prefix", None),
                ("draw", ("提示", "standard", chat_ai_panel.window_width)),
                ("print", ("流式块", "阿米娅")),
                ("print", (" \n", "standard")),
            ],
        )

    def test_finish_without_visible_body_leaves_prefix_pending(self) -> None:
        """验证未输出可见正文时调用 finish 不触发 on_first_output 且返回 False。"""
        fired: list[str] = []
        self.enterContext(
            mock.patch.object(
                io_init,
                "era_print",
                lambda text, style="standard", tooltip="": fired.append(
                    f"print:{text}"
                ),
            )
        )
        out = chat_ai_panel.DrawOutput(
            on_first_output=lambda: fired.append("prefix")
        )
        out.show("<bold>   </bold>")
        self.assertFalse(out.finish("\n(流式生成中断)"))
        self.assertFalse(out.finish())
        self.assertFalse(out.emitted)
        self.assertFalse(out.streamed)
        self.assertEqual(fired, [])


class ProcessStreamResponseTest(FastTestCase):
    """handle_chat_ai.process_stream_response 非直接对话模式流式行为测试。"""

    def test_keeps_trailing_backslash_and_spaces(self) -> None:
        """验证非直接对话流式模式保留非换行反斜杠、末尾反斜杠与空格，并将跨块字面换行转成真实换行。"""
        out = RecordingOutput()
        result = handle_chat_ai.process_stream_response(
            ["甲\\", " 乙 ", "丙\\", "n丁\\n", "尾\\"], False, lambda c: c, out
        )
        self.assertEqual(result, "甲\\ 乙 丙\\n丁\\n尾\\")
        self.assertEqual(
            "".join(
                str(args[0])
                for kind, args in out.log
                if kind == "show" and isinstance(args, tuple)
            ),
            "甲\\ 乙 丙\n丁\n尾\\",
        )
        self.assertEqual(out.log[-1], ("finish", ""))

    def test_leading_whitespace_chunk_parity(self) -> None:
        """验证首块纯空白与后续可见文本拆分和合块输出一致。"""
        split_out = RecordingOutput()
        joined_out = RecordingOutput()
        handle_chat_ai.process_stream_response(
            ["\n", "  ", "正文。"], False, lambda c: c, split_out
        )
        handle_chat_ai.process_stream_response(
            ["\n  正文。"], False, lambda c: c, joined_out
        )
        self.assertEqual(
            "".join(
                str(args[0])
                for kind, args in split_out.log
                if kind == "show" and isinstance(args, tuple)
            ),
            "".join(
                str(args[0])
                for kind, args in joined_out.log
                if kind == "show" and isinstance(args, tuple)
            ),
        )

    def test_empty_and_whitespace_only_stream_returns_empty(self) -> None:
        """验证空流与纯空白流经 DrawOutput 处理时不发射任何文本且返回空字符串以便回退原文。"""
        printed: list[str] = []

        def record_print(
            text: str,
            style: str | tuple[str, ...] = "standard",
            tooltip: str = "",
        ) -> None:
            printed.append(text)

        for chunks in ([], [None, ""], ["   ", "\n"]):
            with self.subTest(chunks=chunks):
                printed.clear()
                with mock.patch.object(io_init, "era_print", record_print):
                    out = chat_ai_panel.DrawOutput()
                    result = handle_chat_ai.process_stream_response(
                        chunks, False, lambda c: c, out
                    )
                self.assertEqual(result, "")
                self.assertEqual(printed, [])
                self.assertFalse(out.emitted)
                self.assertFalse(out.streamed)

    def test_exception_before_visible_token_returns_empty(self) -> None:
        """验证未输出可见片段前发生异常时不输出中断提示或间隔，返回空字符串以回退原文。"""

        def broken() -> Iterator[str]:
            yield "   "
            raise RuntimeError("boom")

        printed: list[str] = []
        with mock.patch.object(
            io_init,
            "era_print",
            lambda text, style="standard", tooltip="": printed.append(text),
        ):
            out = chat_ai_panel.DrawOutput()
            result = handle_chat_ai.process_stream_response(
                broken(), False, lambda c: c, out
            )
        self.assertEqual(result, "")
        self.assertEqual(printed, [])
        self.assertFalse(out.emitted)
        self.assertFalse(out.streamed)

    def test_mid_stream_exception_shows_interrupted_notice(self) -> None:
        """验证已有可见输出后流式中断时通过 finish 传入中断提示，并返回已生成片段。"""

        def broken() -> Iterator[str]:
            yield "前半段"
            raise RuntimeError("drop")

        out = RecordingOutput()
        result = handle_chat_ai.process_stream_response(
            broken(), False, lambda c: c, out
        )
        self.assertEqual(result, "前半段")
        self.assertEqual(
            [item for item in out.log if item[0] != "flush"],
            [
                ("show", ("前半段", False)),
                ("finish", "\n(流式生成中断)"),
            ],
        )


class EmptyTalkStoryTest(FastTestCase):
    """展开后为空的口上不追加孤立换行及分页合并测试。"""

    def test_empty_expanded_talk_coalesces_notices_and_suppresses_blank(
        self,
    ) -> None:
        """验证口上展开为空时带提示的两条剧情包均退化为纯提示并在 Pager 中合并，无提示时不发空包。"""
        self.world.chara(0, "博士")
        self.world.chara(TARGET, "阿米娅")
        self.enterContext(working.based_on(core.state()))
        activity.set_target(0, TARGET)
        activity.set_target(TARGET, 0)
        port = ScriptedUiPort(default_first_option(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))
        self.enterContext(
            mock.patch.object(
                narrative_hooks, "_stories", [narrative_callbacks.publish_story]
            )
        )
        with mock.patch.object(talk, "code_text_to_draw_text", return_value=""):
            talk.handle_talk_draw(
                TARGET,
                "{placeholder}",
                "",
                second_behavior_id="c_orgasm_normal",
                common_behavior_id="c_orgasm_normal",
            )
            talk.handle_talk_draw(
                TARGET,
                "{placeholder}",
                "",
                second_behavior_id="v_orgasm_normal",
                common_behavior_id="v_orgasm_normal",
            )
            talk.handle_talk_draw(
                TARGET, "{placeholder}", "", common_behavior_id=BLANK
            )
        port.flush()
        packets = [ev for ev in port.events if isinstance(ev, StoryPacket)]
        self.assertEqual(len(packets), 2)
        for pkt in packets:
            self.assertEqual(pkt.story, ())
            self.assertEqual(block(pkt).beat, "notice")
        rig = Rig(h=400)
        rig.send(*packets)
        self.assertEqual(len(rig.surface.unread()), 2)
        self.assertEqual(rig.queued(), 0)
        self.assertFalse(rig.gate.holding)


class ReadingAndOfficialClassificationTest(FastTestCase):
    """读书结算摘要与读完提示分流，及公务事件跳过卡正文分类测试。"""

    def test_reading_summary_vs_completion_notice_and_debug_completion(
        self,
    ) -> None:
        """验证常规读书与已读完重读发摘要包，正常读完与 debug 读完发纯提示剧情包。"""
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        book_id = min(game_config.config_book)
        activity.set_behavior(0, behavior_id="read_book", book_id=book_id)
        now = datetime.datetime(2025, 1, 1)

        cases = (
            (0, False, "summary", "阅读进度增加了"),
            (99, False, "story", "读完了这本书"),
            (10, True, "story", "读完了这本书"),
            (100, False, "summary", "已经读完过了"),
        )
        for start, debug_on, kind, expected in cases:
            with self.subTest(start=start, debug_on=debug_on):
                self.world.stories.clear()
                self.world.summaries.clear()
                chara_life.read_book_progress.set_item(0, book_id, start)
                with mock.patch.object(modes, "debug", return_value=debug_on):
                    default.handle_read_add_adjust(
                        0, 1, game_type.CharacterStatusChange(), now
                    )
                if kind == "summary":
                    self.assertEqual(len(self.world.summaries), 1)
                    piece = self.world.summaries[0].pieces[0]
                    assert isinstance(piece, Text)
                    self.assertEqual(piece.style, "gold_enrod")
                    self.assertIn(expected, piece.text)
                    self.assertFalse(
                        any(
                            isinstance(p, Text) and expected in p.text
                            for s in self.world.stories
                            for p in s.notice
                        )
                    )
                else:
                    self.assertEqual(self.world.summaries, [])
                    self.assertGreaterEqual(len(self.world.stories), 1)
                    self.assertEqual(self.world.stories[0].story, ())
                    piece = self.world.stories[0].notice[0]
                    assert isinstance(piece, Text)
                    self.assertEqual(piece.style, "gold_enrod")
                    self.assertIn(expected, piece.text)

    def test_official_closed_event_places_body_in_story_beat(self) -> None:
        """验证无可选选项的公务事件把正文、跳过提示与分隔线放入 story 段并被分页归为 story 拍。"""
        port = ScriptedUiPort(default_first_option(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", port))
        self.enterContext(
            mock.patch.object(
                narrative_hooks, "_stories", [narrative_callbacks.publish_story]
            )
        )
        key = "closed_story_probe"
        with mock.patch.dict(
            game_config.config_official_event,
            {key: {"cid": key, "department": 15, "text": "公务剧情正文。"}},
        ):
            chosen = instruct_hooks.ask_official_option({"uid": key})
        self.assertEqual(chosen, 0)
        port.flush()
        self.assertEqual([type(ev) for ev in port.events], [StoryPacket])
        pkt = port.events[0]
        assert isinstance(pkt, StoryPacket)
        self.assertIn("【公务事件】", ops_text(pkt.notice))
        self.assertNotIn("公务剧情正文。", ops_text(pkt.notice))
        self.assertIn("公务剧情正文。", ops_text(pkt.story))
        self.assertIn("已经不需要你来决定了", ops_text(pkt.story))
        self.assertEqual(block(pkt).beat, "story")
