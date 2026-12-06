"""
增量富文本解析器与 DrawOutput 流式渲染回归测试
==============================================
覆盖 Issue #1076 的核心解析与绘制契约：
- IncrementalRichTextParser：任意分块切分不变性、非法尖括号与非注册标签零阻塞立即可见、重扫恢复与 finish 刷出。
- DrawOutput：流式富文本通过 narrative_hooks.stream_story 渲染、前导空白与纯标签回退、待定字面文本先于中断提示刷出。
"""

from collections.abc import Iterable
from unittest import mock

from Script.Core import rich_text
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.UI.Panel import chat_ai_panel
from tests.fast.base import FastTestCase


def _run_parser(
    chunks: Iterable[str], base_style: str = "standard"
) -> list[tuple[str, rich_text.RichStyle]]:
    """
    按分块序列驱动 IncrementalRichTextParser 并返回展开后的逐字符 (字符, 样式) 列表。
    Keyword arguments:
    chunks -- Iterable[str]，按顺序喂入解析器的文本分块序列
    base_style -- str，解析器基础样式名，默认为 "standard"
    Return arguments:
    list[tuple[str, rich_text.RichStyle]] -- 完整逐字符 (字符, 样式) 序列
    """
    parser = rich_text.IncrementalRichTextParser(base_style)
    runs: list[tuple[str, rich_text.RichStyle]] = []
    for chunk in chunks:
        runs.extend(parser.feed(chunk))
    runs.extend(parser.finish())
    return [(ch, style) for text, style in runs for ch in text]


class IncrementalRichTextParserTest(FastTestCase):
    """IncrementalRichTextParser 增量解析与分块边界不变性测试。"""

    def test_chunk_boundary_invariance_across_tricky_inputs(self) -> None:
        """验证多种标签、嵌套、重扫与未闭合输入在任意切分下产出的字符样式流完全一致。"""
        samples = (
            "<bold>hi</bold>",
            "<<bold>x</bold>",
            "<>",
            "<not_a_tag>",
            "< x",
            "<red>a",
            "<re",
            "<green><bold><italic>x</italic></bold></green>",
            "<red><bold>ab</bold>cd</red>",
            "<><bold>hi</bold>",
            "a < b > c",
            "<b<red>x</red>",
        )
        for base_style in ("standard", "unregistered"):
            for text in samples:
                with self.subTest(base_style=base_style, text=text):
                    baseline = _run_parser((text,), base_style)
                    for step in (1, 2, 3):
                        chunked = [
                            text[i : i + step]
                            for i in range(0, len(text), step)
                        ]
                        self.assertEqual(
                            _run_parser(chunked, base_style), baseline
                        )
                    for cut in range(1, len(text)):
                        self.assertEqual(
                            _run_parser((text[:cut], text[cut:]), base_style),
                            baseline,
                        )

    def test_immediate_emission_without_stalling_and_retry_scan(self) -> None:
        """验证非标签输入立即产出不滞留缓冲，<<bold> 退回单字符并激活粗体，finish 幂等。"""
        for literal in ("<>", "<not_a_tag>", "< ", "< x"):
            with self.subTest(literal=literal):
                parser = rich_text.IncrementalRichTextParser("standard")
                self.assertEqual(parser.feed(literal), [(literal, "standard")])
                self.assertEqual(parser.finish(), [])

        parser = rich_text.IncrementalRichTextParser("standard")
        self.assertEqual(
            parser.feed("<<bold>x</bold>"),
            [("<", "standard"), ("x", "standard_bold")],
        )
        self.assertEqual(parser.finish(), [])
        self.assertEqual(parser.finish(), [])

        unregistered = rich_text.IncrementalRichTextParser("unregistered")
        self.assertEqual(
            unregistered.feed("<bold>x</bold>"),
            [("x", ("unregistered", "bold"))],
        )

        partial = rich_text.IncrementalRichTextParser("standard")
        self.assertEqual(partial.feed("<red>a<bo"), [("a", "red")])
        self.assertEqual(partial.finish(), [("<bo", "red")])
        self.assertEqual(partial.finish(), [])


class DrawOutputStreamingRichTextTest(FastTestCase):
    """DrawOutput 实时富文本流式预览、前导空白缓冲与 finish 语义测试。"""

    def _capture_previews(self) -> list[StoryPayload]:
        """拦截 narrative_hooks 实时预览与闭合回调并返回记录预览载荷的列表。"""
        previews: list[StoryPayload] = []
        self.enterContext(
            mock.patch.object(narrative_hooks, "_previews", [previews.append])
        )
        self.enterContext(mock.patch.object(narrative_hooks, "_stories", []))
        return previews

    def test_leading_whitespace_buffer_and_styled_runs(self) -> None:
        """验证纯标签与前导空白不提前触发预览，首个可见片段补前导换行并附带暂存空白与带样式正文。"""
        previews = self._capture_previews()
        with narrative_hooks.story_group():
            out = chat_ai_panel.DrawOutput(base_style="standard")
            out.show("<bold>")
            out.show("  \n")
            self.assertEqual((out.streamed, previews), (False, []))

            out.show("正文</bold>")
            self.assertTrue(out.streamed)
            self.assertTrue(out.finish())
        self.assertEqual(
            previews,
            [
                StoryPayload(
                    story=(
                        Text("\n"),
                        Text("  \n", "standard_bold"),
                        Text("正文", "standard_bold"),
                    )
                ),
                StoryPayload(story=(Text(" \n"),)),
            ],
        )

    def test_finish_flushes_pending_literal_before_interruption(self) -> None:
        """验证 finish 先刷出待定标签前缀字面文本，再发出 notice 中断提示与间隔。"""
        previews = self._capture_previews()
        with narrative_hooks.story_group():
            out = chat_ai_panel.DrawOutput(base_style="standard")
            out.show("  ")
            out.show("<re")
            self.assertFalse(out.streamed)
            self.assertTrue(out.finish("\n(流式生成中断)"))
            self.assertTrue(out.streamed)
        self.assertEqual(
            previews,
            [
                StoryPayload(
                    story=(
                        Text("\n"),
                        Text("  ", "standard"),
                        Text("<re", "standard"),
                    )
                ),
                StoryPayload(
                    notice=(Text("\n(流式生成中断)"),),
                    story=(Text(" \n"),),
                ),
            ],
        )

    def test_tag_only_stream_returns_false_without_preview(self) -> None:
        """验证仅含已注册标签与空白的流式输出不产生预览且 finish 返回 False。"""
        previews = self._capture_previews()
        with narrative_hooks.story_group():
            out = chat_ai_panel.DrawOutput()
            out.show("<red>")
            out.show("   \n")
            out.show("</red>")
            self.assertFalse(out.finish())
            self.assertEqual((out.streamed, previews), (False, []))
