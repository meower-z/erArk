"""
叙事分组、里程碑延后与即时输出衔接测试
======================================
- NarrativeGroupingTest：验证 story_group 顺序保持、空分组无操作、嵌套、flush_open_group、
  flush_before_prompt、emit_summary 刷出、defer_milestones 内外嵌套、SessionCancelled 丢弃与普通异常刷出。
- LiveAiGroupFlowTest：验证 callbacks.use_text_ai 在打开的分组中流式输出时预览前序分组内容并闭合为单个完整剧情包，
  在未即时输出时保留原子 StoryPacket。
"""

from unittest import mock

from Script.Config import normal_config
from Script.Core import io_init
from Script.Design import handle_chat_ai, talk
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import (
    modal_hooks,
    narrative_hooks,
    ui_hooks,
)
from plugins import working_buffer as working
from Script.Modules.tk_ui import callbacks, narrative_callbacks
from Script.Protocol import (
    BackendEvent,
    NarrativeOp,
    ScriptedUiPort,
    StoryPacket,
    StoryPreview,
    TextOp,
    default_first_option,
)
from Script.Protocol.messages import SessionCancelled
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt
from Script.Protocol.modal_prompts import ChoiceResult
from Script.Protocol.narrative_payloads import (
    Divider,
    Piece,
    Segment,
    StoryPayload,
)
from Script.Protocol.narrative_payloads import SummaryPayload, Text
from tests.fast.base import FastTestCase

PROMPT = ChoicePrompt("probe_modal", (ChoiceOption("ok", "确定"),), "确认操作")
""" 测试模态提问刷出行为使用的单选项 ChoicePrompt。 """


def ops_text(ops: tuple[NarrativeOp, ...]) -> str:
    """按顺序拼接叙事指令序列中全部 TextOp 的文本。"""
    return "".join(op.text for op in ops if isinstance(op, TextOp))


class NarrativeGroupingTest(FastTestCase):
    """narrative_hooks 叙事分组与里程碑延后原语测试。"""

    def setUp(self) -> None:
        """接管故事与摘要回调并记录全部派发事件。"""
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
                "_summaries",
                [lambda payload: self.events.append(("summary", payload))],
            )
        )

    def test_story_group_preserves_emission_order_and_skips_empty(self) -> None:
        """验证空分组无操作，纯提示合并在 notice，交错发出时按到达顺序保留各分段种类并仅合并相邻同种类。"""
        with narrative_hooks.story_group():
            pass
        self.assertEqual(self.events, [])

        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(notice=(Text("甲"),)))
            narrative_hooks.emit_story(StoryPayload(notice=(Text("乙"),)))
        self.assertEqual(
            self.events,
            [("story", StoryPayload(notice=(Text("甲"), Text("乙"))))],
        )
        self.events.clear()

        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(notice=(Text("前提示"),)))
            narrative_hooks.emit_story(
                StoryPayload(notice=(Text("头提示"),), story=(Text("正文"),))
            )
            narrative_hooks.emit_story(StoryPayload(notice=(Text("后提示"),)))
            narrative_hooks.emit_story(StoryPayload(story=(Text("尾文"),)))
        self.assertEqual(
            self.events,
            [
                (
                    "story",
                    StoryPayload(
                        segments=(
                            Segment("notice", (Text("前提示"), Text("头提示"))),
                            Segment("story", (Text("正文"),)),
                            Segment("notice", (Text("后提示"),)),
                            Segment("story", (Text("尾文"),)),
                        )
                    ),
                )
            ],
        )

    def test_nested_story_group_emits_once_on_outermost_exit(self) -> None:
        """验证嵌套 story_group 仅在最外层退出时合并派发一次。"""
        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(story=(Text("外前"),)))
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(StoryPayload(story=(Text("内文"),)))
            self.assertEqual(self.events, [])
            narrative_hooks.emit_story(StoryPayload(story=(Text("外后"),)))
        self.assertEqual(
            self.events,
            [
                (
                    "story",
                    StoryPayload(
                        story=(Text("外前"), Text("内文"), Text("外后"))
                    ),
                )
            ],
        )

    def test_flush_open_group_is_noop_when_empty_or_repeated(self) -> None:
        """验证 flush_open_group 在分组外、空缓冲与重复调用时无操作，且保持分组继续打开。"""
        narrative_hooks.flush_open_group()
        self.assertEqual(self.events, [])

        with narrative_hooks.story_group():
            narrative_hooks.flush_open_group()
            self.assertEqual(self.events, [])
            narrative_hooks.emit_story(StoryPayload(notice=(Text("一段"),)))
            narrative_hooks.flush_open_group()
            narrative_hooks.flush_open_group()
            self.assertEqual(
                self.events,
                [("story", StoryPayload(notice=(Text("一段"),)))],
            )
            narrative_hooks.emit_story(StoryPayload(notice=(Text("二段"),)))
            narrative_hooks.emit_summary(SummaryPayload((Text("摘要"),)))
            narrative_hooks.emit_summary(SummaryPayload((Text("摘要二"),)))
        self.assertEqual(
            self.events,
            [
                ("story", StoryPayload(notice=(Text("一段"),))),
                ("story", StoryPayload(notice=(Text("二段"),))),
                ("summary", SummaryPayload((Text("摘要"),))),
                ("summary", SummaryPayload((Text("摘要二"),))),
            ],
        )

    def test_flush_before_prompt_and_modal_hooks_ask(self) -> None:
        """验证 modal_hooks.ask 在发起选择前自动刷出当前分组与暂存里程碑，重复刷出无多余事件。"""
        milestone = StoryPayload(notice=(Text("蚀刻章", style="gold_enrod"),))

        def answer(prompt: ChoicePrompt) -> ChoiceResult:
            self.events.append(("ask", prompt.prompt_id))
            return ChoiceResult(prompt.prompt_id, "ok")

        self.enterContext(mock.patch.object(modal_hooks, "_ask", answer))
        with narrative_hooks.defer_milestones():
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(StoryPayload(story=(Text("前情"),)))
                narrative_hooks.emit_milestone(milestone)
                modal_hooks.ask(PROMPT)
                narrative_hooks.emit_summary(SummaryPayload((Text("汇总"),)))
                narrative_hooks.emit_story(StoryPayload(notice=(Text("后续"),)))
        self.assertEqual(
            self.events,
            [
                ("story", StoryPayload(story=(Text("前情"),))),
                ("story", milestone),
                ("ask", PROMPT.prompt_id),
                ("summary", SummaryPayload((Text("汇总"),))),
                ("story", StoryPayload(notice=(Text("后续"),))),
            ],
        )

    def test_defer_milestones_inside_outside_and_nested(self) -> None:
        """验证 defer_milestones 嵌套、位于 story_group 内部或外部时的里程碑回放时机。"""
        m1 = StoryPayload(notice=(Text("章一"),))
        m2 = StoryPayload(notice=(Text("章二"),))
        narrative_hooks.emit_milestone(m1)
        self.assertEqual(self.events, [("story", m1)])
        self.events.clear()

        with narrative_hooks.defer_milestones():
            with narrative_hooks.defer_milestones():
                narrative_hooks.emit_milestone(m1)
            self.assertEqual(self.events, [])
            narrative_hooks.emit_summary(SummaryPayload((Text("日报"),)))
            narrative_hooks.emit_milestone(m2)
        self.assertEqual(
            self.events,
            [
                ("summary", SummaryPayload((Text("日报"),))),
                ("story", m1),
                ("story", m2),
            ],
        )
        self.events.clear()

        with narrative_hooks.story_group():
            narrative_hooks.emit_story(StoryPayload(story=(Text("剧情"),)))
            with narrative_hooks.defer_milestones():
                narrative_hooks.emit_milestone(m1)
            self.assertEqual(self.events, [])
            narrative_hooks.emit_story(StoryPayload(notice=(Text("尾注"),)))
        self.assertEqual(
            self.events,
            [
                (
                    "story",
                    StoryPayload(
                        segments=(
                            Segment("story", (Text("剧情"),)),
                            Segment("notice", (Text("尾注"),)),
                        )
                    ),
                ),
                ("story", m1),
            ],
        )
        self.events.clear()

        with narrative_hooks.defer_milestones():
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(StoryPayload(story=(Text("剧情"),)))
                narrative_hooks.emit_milestone(m1)
            self.assertEqual(
                self.events, [("story", StoryPayload(story=(Text("剧情"),)))]
            )
            narrative_hooks.emit_summary(SummaryPayload((Text("后记"),)))
        self.assertEqual(
            self.events,
            [
                ("story", StoryPayload(story=(Text("剧情"),))),
                ("summary", SummaryPayload((Text("后记"),))),
                ("story", m1),
            ],
        )

    def test_session_cancelled_discards_while_normal_exception_flushes(
        self,
    ) -> None:
        """验证 SessionCancelled 丢弃缓冲并还原状态，普通异常先刷出分组与里程碑再传播。"""
        milestone = StoryPayload(notice=(Text("章"),))
        with self.assertRaises(SessionCancelled):
            with narrative_hooks.defer_milestones():
                with narrative_hooks.story_group():
                    narrative_hooks.emit_story(
                        StoryPayload(notice=(Text("丢弃"),))
                    )
                    narrative_hooks.emit_milestone(milestone)
                    raise SessionCancelled("cancel")
        self.assertEqual(self.events, [])

        with self.assertRaises(RuntimeError):
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(StoryPayload(notice=(Text("保留"),)))
                narrative_hooks.emit_milestone(milestone)
                raise RuntimeError("boom")
        self.assertEqual(
            self.events,
            [
                ("story", StoryPayload(notice=(Text("保留"),))),
                ("story", milestone),
            ],
        )
        self.events.clear()

        with self.assertRaises(RuntimeError):
            with narrative_hooks.defer_milestones():
                narrative_hooks.emit_milestone(milestone)
                raise RuntimeError("boom2")
        self.assertEqual(self.events, [("story", milestone)])

        narrative_hooks.emit_story(StoryPayload(notice=(Text("正常"),)))
        self.assertEqual(
            self.events[-1], ("story", StoryPayload(notice=(Text("正常"),)))
        )


class LiveAiGroupFlowTest(FastTestCase):
    """开放分组中文本AI流式预览与原子闭合测试。"""

    def setUp(self) -> None:
        """配置玩家、干员、端口、桥接回调与文本AI默认开关。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅", adv=1)
        self.enterContext(working.based_on(core.state()))
        activity.set_target(0, 1)
        activity.set_target(1, 0)
        self.port = ScriptedUiPort(default_first_option(), session_id="s")
        self.recorded_stories: list[StoryPayload] = []
        self.enterContext(mock.patch.object(io_init, "_port", self.port))
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_stories",
                [
                    narrative_callbacks.publish_story,
                    self.recorded_stories.append,
                ],
            )
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_previews",
                [narrative_callbacks.publish_preview],
            )
        )
        self.enterContext(
            mock.patch.object(ui_hooks, "_text_ais", [callbacks.use_text_ai])
        )
        ai = normal_config.ai_setting
        self.enterContext(
            mock.patch.dict(
                ai.ai_chat_setting,
                {
                    1: 1,
                    2: 1,
                    3: 1,
                    4: 1,
                    5: "demo-gpt",
                    7: 0,
                    8: 1,
                    13: 1,
                    14: 0,
                },
                clear=False,
            )
        )
        self.enterContext(
            mock.patch.dict(
                ai.ai_chat_api_key, {"OPENAI_API_KEY": "test-key"}, clear=False
            )
        )
        self.enterContext(
            mock.patch.object(ai, "ai_chat_translator_setting", 0)
        )
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "language", "zh_CN")
        )
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting, {2: 1}, clear=False
            )
        )

    def events(self) -> list[BackendEvent]:
        """刷出协议端口并返回收到的全部事件。"""
        self.port.flush()
        return list(self.port.events)

    def test_streaming_ai_inside_open_group_previews_and_closes_once(
        self,
    ) -> None:
        """验证流式文本AI在打开的分组中即时预览前序分组内容与正文，并闭合为单个完整剧情包。"""

        def fake_stream(
            cid: int,
            bid: str,
            orig: str,
            output: handle_chat_ai.ChatAiOutput,
            *,
            translator: bool = False,
            direct_mode: bool = False,
        ) -> str:
            return handle_chat_ai.process_stream_response(
                ["流式正文。"], direct_mode, lambda chunk: chunk, output
            )

        lead: tuple[Piece, ...] = (Text("在阿米娅体内射精\n"), Divider())
        with (
            mock.patch.object(
                handle_chat_ai, "text_ai", side_effect=fake_stream
            ),
            narrative_hooks.story_group(),
        ):
            narrative_hooks.emit_story(StoryPayload(notice=lead))
            talk.handle_talk_draw(
                0,
                "原始射精地文",
                "",
                second_behavior_id="p_orgasm_small",
                common_behavior_id="p_orgasm_small",
            )
        evs = self.events()
        previews = [ev for ev in evs if isinstance(ev, StoryPreview)]
        packets = [ev for ev in evs if isinstance(ev, StoryPacket)]
        self.assertGreaterEqual(len(previews), 1)
        self.assertEqual(len(packets), 1)
        self.assertTrue(packets[0].previewed)
        self.assertEqual(len(self.recorded_stories), 1)
        full = ops_text(packets[0].ops)
        self.assertEqual(full.count("在阿米娅体内射精"), 1)
        self.assertLess(full.index("在阿米娅体内射精"), full.index("博士射精"))
        self.assertLess(full.index("博士射精"), full.index("流式正文。"))

    def test_non_streaming_hint_off_keeps_group_atomic(self) -> None:
        """验证非流式且关闭调用提示时不排空分组，前序提示与AI正文合并为一个原子 StoryPacket。"""
        normal_config.ai_setting.ai_chat_setting[8] = 1
        with (
            mock.patch.object(
                handle_chat_ai, "text_ai", return_value="非流式AI正文"
            ),
            narrative_hooks.story_group(),
        ):
            narrative_hooks.emit_story(
                StoryPayload(notice=(Text("在阿米娅体内射精\n"), Divider()))
            )
            talk.handle_talk_draw(
                0,
                "原始射精地文",
                "",
                second_behavior_id="p_orgasm_small",
                common_behavior_id="p_orgasm_small",
            )
        evs = self.events()
        self.assertEqual([type(ev) for ev in evs], [StoryPacket])
        pkt = evs[0]
        assert isinstance(pkt, StoryPacket)
        notice_txt = ops_text(pkt.notice)
        self.assertLess(
            notice_txt.index("在阿米娅体内射精"), notice_txt.index("博士射精")
        )
        self.assertIn("非流式AI正文", ops_text(pkt.story))

    def test_reentrant_subscriber_during_flush_stays_before_prompt_and_summary(
        self,
    ) -> None:
        """验证剧情订阅回调在 flush_open_group 期间重入发包时仍排在弹窗与摘要之前。"""
        timeline: list[str] = []

        def on_story(payload: StoryPayload) -> None:
            text = "".join(
                p.text
                for p in (*payload.notice, *payload.story)
                if isinstance(p, Text)
            )
            timeline.append(text)
            if text == "original":
                narrative_hooks.emit_story(
                    StoryPayload(story=(Text("reentrant"),))
                )

        def on_summary(_payload: SummaryPayload) -> None:
            timeline.append("summary")

        def on_ask(prompt: ChoicePrompt) -> ChoiceResult:
            timeline.append("prompt")
            return ChoiceResult(prompt.prompt_id, prompt.options[0].option_id)

        with (
            mock.patch.object(narrative_hooks, "_stories", [on_story]),
            mock.patch.object(narrative_hooks, "_summaries", [on_summary]),
            mock.patch.object(modal_hooks, "_ask", on_ask),
        ):
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(
                    StoryPayload(story=(Text("original"),))
                )
                modal_hooks.ask(
                    ChoicePrompt(
                        "reentrant_prompt",
                        (ChoiceOption("ok", "确定"),),
                        "确认",
                    )
                )
            self.assertEqual(timeline, ["original", "reentrant", "prompt"])
            timeline.clear()
            with narrative_hooks.story_group():
                narrative_hooks.emit_story(
                    StoryPayload(story=(Text("original"),))
                )
                narrative_hooks.emit_summary(SummaryPayload((Text("sum"),)))
            self.assertEqual(timeline, ["original", "reentrant", "summary"])
