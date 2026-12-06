"""
实时剧情预览钩子与 Tk 桥接测试
==============================
- LiveStoryHooksTest：验证 stream_story、on_story_preview 在首段合入缓冲头、后续即时预览、
  外层退出闭合、flush_open_group / emit_summary / flush_before_prompt 闭合后重开、
  里程碑延后、SessionCancelled 丢弃、普通异常刷出、分组外报错与嵌套分组中的行为。
- LiveStoryBridgeTest：验证 io_init.preview_story 计数与通道隔离，以及 narrative_callbacks
  发布 StoryPreview 后在闭合时产生与合并预览一致的 previewed StoryPacket。
"""

from unittest import mock

from Script.Core import io_init, perf_hook
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    BackendEvent,
    PanelChunk,
    ScriptedUiPort,
    SessionCancelled,
    StoryPacket,
    StoryPreview,
    StorySegment,
    TextOp,
    default_first_option,
)
from Script.Protocol.narrative_payloads import (
    Segment,
    StoryPayload,
    SummaryPayload,
    Text,
)
from tests.fast.base import FastTestCase


class LiveStoryHooksTest(FastTestCase):
    """narrative_hooks.stream_story 与 on_story_preview 契约测试。"""

    def setUp(self) -> None:
        """接管剧情、预览与摘要回调，按到达顺序记录全部事件。"""
        super().setUp()
        self.events: list[tuple[str, object]] = []
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_stories",
                [lambda payload: self.events.append(("story", payload))],
            )
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_previews",
                [lambda payload: self.events.append(("preview", payload))],
            )
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_summaries",
                [lambda payload: self.events.append(("summary", payload))],
            )
        )

    def test_stream_story_requires_open_group_and_registers_preview(
        self,
    ) -> None:
        """验证分组外调用 stream_story 抛出 RuntimeError，on_story_preview 原样返回回调并按序调用。"""
        with self.assertRaises(RuntimeError):
            narrative_hooks.stream_story(StoryPayload(story=(Text("外"),)))

        seen: list[str] = []
        with mock.patch.object(narrative_hooks, "_previews", []):

            def first(payload: StoryPayload) -> None:
                seen.append(f"1:{payload.pieces[0]}")

            def second(payload: StoryPayload) -> None:
                seen.append(f"2:{payload.pieces[0]}")

            self.assertIs(narrative_hooks.on_story_preview(first), first)
            self.assertIs(narrative_hooks.on_story_preview(second), second)
            with narrative_hooks.story_group():
                narrative_hooks.stream_story(StoryPayload(story=(Text("甲"),)))
        self.assertEqual(seen, [f"1:{Text('甲')}", f"2:{Text('甲')}"])

    def test_first_stream_previews_buffered_head_and_exit_emits_once(
        self,
    ) -> None:
        """验证首次 stream_story 合并预览前序缓冲与当前段，后续 emit/stream 即时预览，外层退出只发一次完整包。"""
        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(notice=(Text("前提示"),)))
            self.assertEqual(self.events, [])
            narrative_hooks.stream_story(StoryPayload(story=(Text("第一句"),)))
            narrative_hooks.stream_story(StoryPayload(story=(Text("第二句"),)))
            narrative_hooks.emit_story(StoryPayload(notice=(Text("后提示"),)))
            self.assertEqual(
                [kind for kind, _ in self.events],
                ["preview", "preview", "preview"],
            )
        complete = StoryPayload(
            segments=(
                Segment("notice", (Text("前提示"),)),
                Segment("story", (Text("第一句"), Text("第二句"))),
                Segment("notice", (Text("后提示"),)),
            )
        )
        self.assertEqual(
            self.events,
            [
                (
                    "preview",
                    StoryPayload(
                        notice=(Text("前提示"),), story=(Text("第一句"),)
                    ),
                ),
                ("preview", StoryPayload(story=(Text("第二句"),))),
                ("preview", StoryPayload(notice=(Text("后提示"),))),
                ("story", complete),
            ],
        )

    def test_flushes_close_live_story_and_allow_reopening(self) -> None:
        """验证 flush_open_group、emit_summary 与 flush_before_prompt 闭合实时故事后，后续 stream_story 开启新故事。"""
        milestone = StoryPayload(notice=(Text("章"),))
        with narrative_hooks.story_group():
            narrative_hooks.stream_story(StoryPayload(story=(Text("一"),)))
            narrative_hooks.flush_open_group()
            narrative_hooks.emit_story(StoryPayload(notice=(Text("二头"),)))
            narrative_hooks.stream_story(StoryPayload(story=(Text("二身"),)))
            narrative_hooks.emit_summary(SummaryPayload((Text("摘要"),)))
            narrative_hooks.stream_story(StoryPayload(story=(Text("三"),)))
            narrative_hooks.emit_milestone(milestone)
            narrative_hooks.flush_before_prompt()
            narrative_hooks.stream_story(StoryPayload(story=(Text("四"),)))
        self.assertEqual(
            self.events,
            [
                ("preview", StoryPayload(story=(Text("一"),))),
                ("story", StoryPayload(story=(Text("一"),))),
                (
                    "preview",
                    StoryPayload(notice=(Text("二头"),), story=(Text("二身"),)),
                ),
                (
                    "story",
                    StoryPayload(notice=(Text("二头"),), story=(Text("二身"),)),
                ),
                ("summary", SummaryPayload((Text("摘要"),))),
                ("preview", StoryPayload(story=(Text("三"),))),
                ("story", StoryPayload(story=(Text("三"),))),
                ("story", milestone),
                ("preview", StoryPayload(story=(Text("四"),))),
                ("story", StoryPayload(story=(Text("四"),))),
            ],
        )

    def test_nested_group_milestone_cancel_and_exception_semantics(
        self,
    ) -> None:
        """验证嵌套分组只预览一次、里程碑晚于闭合包、SessionCancelled 丢弃并复位、普通异常先闭合。"""
        milestone = StoryPayload(notice=(Text("章"),))
        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(notice=(Text("外"),)))
            with narrative_hooks.story_group():
                narrative_hooks.stream_story(StoryPayload(story=(Text("内"),)))
                narrative_hooks.emit_milestone(milestone)
            self.assertEqual(
                self.events,
                [
                    (
                        "preview",
                        StoryPayload(notice=(Text("外"),), story=(Text("内"),)),
                    )
                ],
            )
        self.assertEqual(
            self.events,
            [
                (
                    "preview",
                    StoryPayload(notice=(Text("外"),), story=(Text("内"),)),
                ),
                (
                    "story",
                    StoryPayload(notice=(Text("外"),), story=(Text("内"),)),
                ),
                ("story", milestone),
            ],
        )
        self.events.clear()

        with self.assertRaises(SessionCancelled):
            with narrative_hooks.story_group():
                narrative_hooks.stream_story(
                    StoryPayload(story=(Text("取消"),))
                )
                narrative_hooks.emit_milestone(milestone)
                raise SessionCancelled("cancel")
        self.assertEqual(
            self.events, [("preview", StoryPayload(story=(Text("取消"),)))]
        )
        self.events.clear()

        with self.assertRaises(RuntimeError):
            with narrative_hooks.story_group():
                narrative_hooks.stream_story(
                    StoryPayload(story=(Text("异常"),))
                )
                raise RuntimeError("boom")
        self.assertEqual(
            self.events,
            [
                ("preview", StoryPayload(story=(Text("异常"),))),
                ("story", StoryPayload(story=(Text("异常"),))),
            ],
        )

    def test_drain_group_on_live_group_closes_preview_without_duplication(
        self,
    ) -> None:
        """验证实时分组中调用 drain_group 先闭合当前预览并返回空元组，后续继续输出不冲突。"""
        with narrative_hooks.story_group():
            narrative_hooks.stream_story(StoryPayload(story=(Text("已预览"),)))
            drained = narrative_hooks.drain_group()
            self.assertEqual(drained, ())
            narrative_hooks.emit_story(StoryPayload(notice=(Text("后续"),)))
        self.assertEqual(
            self.events,
            [
                ("preview", StoryPayload(story=(Text("已预览"),))),
                ("story", StoryPayload(story=(Text("已预览"),))),
                ("story", StoryPayload(notice=(Text("后续"),))),
            ],
        )

    def test_many_small_same_kind_fragments_append_linearly(self) -> None:
        """验证大量同类小片段追加到分组时不重复重建 Segment，并在退出时合并为单分段。"""
        with mock.patch(
            "Script.Modules.gameplay_resolution.narrative_hooks.Segment",
            wraps=Segment,
        ) as wrapped:
            with narrative_hooks.story_group():
                for i in range(50):
                    narrative_hooks.emit_story(
                        StoryPayload(story=(Text(f"t{i}"),))
                    )
        self.assertEqual(wrapped.call_count, 1)
        self.assertEqual(
            self.events,
            [
                (
                    "story",
                    StoryPayload(story=tuple(Text(f"t{i}") for i in range(50))),
                )
            ],
        )


class LiveStoryBridgeTest(FastTestCase):
    """io_init.preview_story 与 narrative_callbacks.publish_preview 端到端测试。"""

    def setUp(self) -> None:
        """接管端口与桥接回调以验证实时预览事件与闭合故事包。"""
        super().setUp()
        self.port = ScriptedUiPort(default_first_option(), session_id="s")
        io_init.configure(self.port)
        self.assertIn(
            narrative_callbacks.publish_preview, narrative_hooks._previews
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_stories",
                [narrative_callbacks.publish_story],
            )
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_previews",
                [narrative_callbacks.publish_preview],
            )
        )

    def events(self) -> list[BackendEvent]:
        """刷出缓冲并返回端口收到的全部事件。"""
        self.port.flush()
        return list(self.port.events)

    def test_bridge_previews_match_closing_packet_and_keep_tuple_style(
        self,
    ) -> None:
        """验证经桥接流式预览与后续提示后，闭合 StoryPacket 带 previewed=True 且与合并预览完全一致。"""
        with narrative_hooks.story_group():
            narrative_hooks.emit_story(
                StoryPayload(notice=(Text("绝顶\n", style="warning"),))
            )
            narrative_hooks.stream_story(
                StoryPayload(story=(Text("第一句", ("pink", "bold")),))
            )
            narrative_hooks.stream_story(
                StoryPayload(story=(Text("第二句\n", "pink"),))
            )
            narrative_hooks.emit_story(StoryPayload(notice=(Text("尾注\n"),)))
        events = self.events()
        expected_merged = (
            StorySegment("notice", (TextOp("绝顶\n", ("warning",)),)),
            StorySegment(
                "story",
                (
                    TextOp("第一句", ("pink", "bold")),
                    TextOp("第二句\n", ("pink",)),
                ),
            ),
            StorySegment("notice", (TextOp("尾注\n"),)),
        )
        self.assertEqual(
            events,
            [
                StoryPreview(
                    "s",
                    1,
                    (
                        StorySegment(
                            "notice", (TextOp("绝顶\n", ("warning",)),)
                        ),
                        StorySegment(
                            "story", (TextOp("第一句", ("pink", "bold")),)
                        ),
                    ),
                ),
                StoryPreview(
                    "s",
                    2,
                    (StorySegment("story", (TextOp("第二句\n", ("pink",)),)),),
                ),
                StoryPreview(
                    "s", 3, (StorySegment("notice", (TextOp("尾注\n"),)),)
                ),
                StoryPacket("s", 4, segments=expected_merged, previewed=True),
            ],
        )

    def test_io_preview_ignores_panel_channel_and_counts_perf(self) -> None:
        """验证 io_init.preview_story 不受面板通道影响，开启埋点时计 flow.msg_preview 且空预览拒发不计数。"""
        self.enterContext(mock.patch.object(perf_hook, "enabled", True))
        self.enterContext(
            mock.patch.object(perf_hook, "get_mark", return_value=1)
        )
        count = self.enterContext(mock.patch.object(perf_hook, "hook_count"))
        seg = (StorySegment("story", (TextOp("流\n"),)),)
        with self.assertRaises(ValueError):
            io_init.preview_story(())
        with io_init.channel("panel"):
            io_init.era_print("菜单\n")
            io_init.preview_story(seg)
            io_init.emit_story(seg)
        self.assertEqual(
            [type(ev) for ev in self.events()],
            [PanelChunk, StoryPreview, StoryPacket],
        )
        self.assertEqual(
            count.call_args_list,
            [
                mock.call("flow.msg_total"),
                mock.call("flow.msg_text"),
                mock.call("flow.msg_total"),
                mock.call("flow.msg_preview"),
                mock.call("flow.msg_total"),
                mock.call("flow.msg_story"),
            ],
        )
