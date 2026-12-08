"""
叙事片段即时输出、空口上折叠与分类回归测试
==========================================
- DrawOutputTest：验证 DrawOutput 通过 stream_story 发出提示段、正文段、中断段与间距控制。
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
from Script.Modules.gameplay_resolution import instruct_hooks, narrative_hooks
from plugins import working_buffer as working
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    NarrativeOp,
    ScriptedUiPort,
    StoryPacket,
    TextOp,
    default_first_option,
)
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.Settle import default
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


class DrawOutputTest(FastTestCase):
    """chat_ai_panel.DrawOutput 经 stream_story 输出提示、正文、样式与中断段的测试。"""

    def test_hint_spacing_style_and_interruption_segments(self) -> None:
        """验证有提示时不补前导换行、无提示时补前导换行，且中断提示落入 notice 分段。"""
        previews: list[StoryPayload] = []
        self.enterContext(
            mock.patch.object(narrative_hooks, "_previews", [previews.append])
        )
        self.enterContext(mock.patch.object(narrative_hooks, "_stories", []))
        with narrative_hooks.story_group():
            out = chat_ai_panel.DrawOutput(base_style="阿米娅")
            self.assertFalse(out.streamed)
            out.show("", full_width=True)
            out.show("提示", full_width=True)
            self.assertFalse(out.streamed)
            out.show("流式块")
            self.assertTrue(out.streamed)
            self.assertTrue(out.finish("\n(流式生成中断)"))
        self.assertEqual(
            previews,
            [
                StoryPayload(notice=(Text("提示", use_text_width=True),)),
                StoryPayload(story=(Text("流式块", "阿米娅"),)),
                StoryPayload(
                    notice=(Text("\n(流式生成中断)"),),
                    story=(Text(" \n"),),
                ),
            ],
        )

        previews.clear()
        with narrative_hooks.story_group():
            out2 = chat_ai_panel.DrawOutput(base_style="阿米娅")
            out2.show("无提示首块")
            self.assertTrue(out2.finish())
        self.assertEqual(
            previews,
            [
                StoryPayload(story=(Text("\n"), Text("无提示首块", "阿米娅"))),
                StoryPayload(story=(Text(" \n"),)),
            ],
        )

    def test_finish_without_visible_body_emits_nothing(self) -> None:
        """验证未输出可见正文时调用 finish 不触发 stream_story 且幂等返回 False。"""
        previews: list[StoryPayload] = []
        self.enterContext(
            mock.patch.object(narrative_hooks, "_previews", [previews.append])
        )
        self.enterContext(mock.patch.object(narrative_hooks, "_stories", []))
        with narrative_hooks.story_group():
            out = chat_ai_panel.DrawOutput()
            out.show("<bold>   </bold>")
            self.assertFalse(out.finish("\n(流式生成中断)"))
            self.assertFalse(out.finish())
            self.assertFalse(out.streamed)
        self.assertEqual(previews, [])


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
        """验证空流与纯空白流经 DrawOutput 处理时不发射任何预览且返回空字符串以便回退原文。"""
        previews: list[StoryPayload] = []
        for chunks in ([], [None, ""], ["   ", "\n"]):
            with self.subTest(chunks=chunks):
                previews.clear()
                with (
                    mock.patch.object(
                        narrative_hooks, "_previews", [previews.append]
                    ),
                    mock.patch.object(narrative_hooks, "_stories", []),
                    narrative_hooks.story_group(),
                ):
                    out = chat_ai_panel.DrawOutput()
                    result = handle_chat_ai.process_stream_response(
                        chunks, False, lambda c: c, out
                    )
                self.assertEqual(result, "")
                self.assertEqual(previews, [])
                self.assertFalse(out.streamed)

    def test_exception_before_visible_token_returns_empty(self) -> None:
        """验证未输出可见片段前发生异常时不输出中断提示或间隔，返回空字符串以回退原文。"""

        def broken() -> Iterator[str]:
            yield "   "
            raise RuntimeError("boom")

        previews: list[StoryPayload] = []
        with (
            mock.patch.object(narrative_hooks, "_previews", [previews.append]),
            mock.patch.object(narrative_hooks, "_stories", []),
            narrative_hooks.story_group(),
        ):
            out = chat_ai_panel.DrawOutput()
            result = handle_chat_ai.process_stream_response(
                broken(), False, lambda c: c, out
            )
        self.assertEqual(result, "")
        self.assertEqual(previews, [])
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
