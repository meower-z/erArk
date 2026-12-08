"""
口上文本AI即时输出全链路测试
============================
覆盖 talk.handle_talk_draw -> ui_hooks.apply_text_ai -> callbacks.use_text_ai
-> handle_chat_ai.judge_use_text_ai -> chat_ai_panel.DrawOutput -> ScriptedUiPort -> Pager：
- 非流式关闭/开启调用提示的原子包与顺序输出。
- 思考标签清理为空结果时的容错与纯提示退化。
- 流式输出的前置提示、图片、角色基础样式与保留原文本。
- 流式首个可见片段前失败回退与中途断线中断提示。
"""

from collections.abc import Iterator
from types import SimpleNamespace
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, io_init
from Script.Design import handle_chat_ai, talk
from Script.Kernel import core
from Script.Modules.domains import activity, identity
from Script.Modules.gameplay_resolution import narrative_hooks, ui_hooks
from plugins import working_buffer as working
from Script.Modules.tk_ui import callbacks, narrative_callbacks
from Script.Protocol import (
    BackendEvent,
    ImageOp,
    NarrativeOp,
    Pause,
    ScriptedUiPort,
    StoryPacket,
    StoryPreview,
    StorySegment,
    TextOp,
    default_first_option,
)
from Script.Protocol.narrative_payloads import StoryPayload
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import EPOCH, Rig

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


class TalkTextAiLiveOutputTest(FastTestCase):
    """口上经文本AI与 Tk 桥接输出顺序、样式、保留原文及失败回退集成测试。"""

    def setUp(self) -> None:
        """配置玩家、干员、端口、真实桥接与文本AI默认设置。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(TARGET, "阿米娅", adv=1)
        self.enterContext(working.based_on(core.state()))
        identity.update(TARGET, text_color="#66ccff")
        activity.set_target(0, TARGET)
        activity.set_target(TARGET, 0)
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
            mock.patch.object(
                narrative_hooks,
                "_summaries",
                [narrative_callbacks.publish_summary],
            )
        )
        self.enterContext(
            mock.patch.object(ui_hooks, "_text_ais", [callbacks.use_text_ai])
        )
        ai = normal_config.ai_setting
        cfg = {1: 1, 2: 1, 3: 1, 4: 1, 5: "demo-gpt", 7: 0, 8: 0, 13: 1, 14: 0}
        self.enterContext(mock.patch.dict(ai.ai_chat_setting, cfg, clear=False))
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

    def _draw_orgasm(
        self, text: str = "原始地文", key: str = "", *, second: bool = True
    ) -> None:
        """触发一次绝顶口上绘制以复用公共参数。"""
        talk.handle_talk_draw(
            TARGET,
            text,
            key,
            second_behavior_id="c_orgasm_normal" if second else "",
            common_behavior_id=None if key else "c_orgasm_normal",
        )

    def events(self) -> list[BackendEvent]:
        """刷出协议端口缓冲并返回事件列表。"""
        self.port.flush()
        return list(self.port.events)

    def test_non_streaming_hint_off_emits_single_story_packet(self) -> None:
        """验证非流式且关闭调用提示时仅发出一个原子 StoryPacket，包含提示、图片与AI正文。"""
        normal_config.ai_setting.ai_chat_setting[8] = 1
        with mock.patch.object(
            handle_chat_ai, "text_ai", return_value="AI生成正文"
        ):
            self._draw_orgasm("{img:logo.png}原始地文")
        evs = self.events()
        self.assertEqual([type(ev) for ev in evs], [StoryPacket])
        pkt = evs[0]
        assert isinstance(pkt, StoryPacket)
        self.assertIn("阴蒂绝顶", ops_text(pkt.notice))
        self.assertEqual(pkt.story[0], ImageOp("logo.png"))
        self.assertIn("AI生成正文", ops_text(pkt.story))

    def test_non_streaming_hint_on_previews_head_hint_and_body(self) -> None:
        """验证非流式且开启调用提示时实时预览提示、图片、调用提示段与正文，并以 previewed 包闭合。"""
        normal_config.ai_setting.ai_chat_setting[8] = 0
        with mock.patch.object(
            handle_chat_ai, "text_ai", return_value="AI生成正文"
        ):
            self._draw_orgasm("{img:logo.png}原始地文")
        evs = self.events()
        previews = [ev for ev in evs if isinstance(ev, StoryPreview)]
        pkts = [ev for ev in evs if isinstance(ev, StoryPacket)]
        self.assertGreaterEqual(len(previews), 1)
        self.assertEqual(len(pkts), 1)
        pkt = pkts[0]
        self.assertTrue(pkt.previewed)
        self.assertEqual(
            [seg.kind for seg in pkt.segments],
            ["notice", "story", "notice", "story"],
        )
        self.assertIn("阴蒂绝顶", ops_text(pkt.segments[0].ops))
        self.assertEqual(pkt.segments[1].ops, (ImageOp("logo.png"),))
        self.assertIn("正在调用demo-gpt", ops_text(pkt.segments[2].ops))
        self.assertIn("AI生成正文", ops_text(pkt.segments[3].ops))
        self.assertEqual(len(self.recorded_stories), 1)
        rig = Rig(h=1000)
        rig.send(*evs, Pause("s", 1, EPOCH, 1))
        self.assertEqual(rig.queued(), 0)
        rendered = "".join(row.label for row in rig.surface.rows)
        self.assertEqual(rendered.count("AI生成正文"), 1)
        self.assertLess(
            rendered.index("正在调用demo-gpt"), rendered.index("AI生成正文")
        )

    def test_empty_thought_only_cleanup_result_with_hint_on_and_off(
        self,
    ) -> None:
        """验证清理思考标签后为空结果时：提示开启闭合纯提示预览包，提示关闭仅保留纯提示或静默。"""
        normal_config.ai_setting.ai_chat_setting[8] = 0
        with mock.patch.object(handle_chat_ai, "text_ai", return_value=""):
            self._draw_orgasm()
        evs_on = self.events()
        pkts_on = [ev for ev in evs_on if isinstance(ev, StoryPacket)]
        self.assertEqual(len(pkts_on), 1)
        self.assertTrue(pkts_on[0].previewed)
        self.assertEqual(pkts_on[0].story, ())
        text_on = ops_text(pkts_on[0].notice)
        self.assertIn("阴蒂绝顶", text_on)
        self.assertIn("正在调用demo-gpt", text_on)

        self.port.events.clear()
        normal_config.ai_setting.ai_chat_setting[8] = 1
        with mock.patch.object(handle_chat_ai, "text_ai", return_value=""):
            self._draw_orgasm()
            talk.handle_talk_draw(
                TARGET, "原始地文", "", common_behavior_id=BLANK
            )
        evs_off = self.events()
        self.assertEqual([type(ev) for ev in evs_off], [StoryPacket])
        pkt = evs_off[0]
        assert isinstance(pkt, StoryPacket)
        self.assertFalse(pkt.previewed)
        self.assertIn("阴蒂绝顶", ops_text(pkt.notice))
        self.assertEqual(pkt.story, ())

    def test_streaming_preserves_order_image_style_and_keep_original(
        self,
    ) -> None:
        """验证流式输出实时预览前置提示、图片、角色基础样式与原文本，并闭合为单个 previewed StoryPacket。"""
        adv_cfg = SimpleNamespace(behavior_id=BLANK, adv_id=TARGET, context="")
        self.enterContext(
            mock.patch.dict(game_config.config_talk, {"adv_stream": adv_cfg})
        )
        normal_config.config_normal.language = "en_US"
        normal_config.ai_setting.ai_chat_translator_setting = 2
        normal_config.ai_setting.ai_chat_setting[4] = 0
        normal_config.ai_setting.ai_chat_setting[8] = 1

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
                ["第一句。", "第二句。"], direct_mode, lambda c: c, output
            )

        with mock.patch.object(
            handle_chat_ai, "text_ai", side_effect=fake_stream
        ):
            talk.handle_talk_draw(
                TARGET,
                "{img:logo.png}原始角色台词",
                "adv_stream",
                second_behavior_id="c_orgasm_normal",
            )
        evs = self.events()
        previews = [ev for ev in evs if isinstance(ev, StoryPreview)]
        pkts = [ev for ev in evs if isinstance(ev, StoryPacket)]
        self.assertGreaterEqual(len(previews), 2)
        self.assertEqual(len(pkts), 1)
        pkt = pkts[0]
        self.assertTrue(pkt.previewed)
        self.assertEqual(len(self.recorded_stories), 1)
        self.assertEqual(
            [seg.kind for seg in pkt.segments], ["notice", "story"]
        )
        self.assertIn("阴蒂绝顶", ops_text(pkt.notice))
        self.assertEqual(
            pkt.story,
            (
                ImageOp("logo.png"),
                TextOp("\n"),
                TextOp("第一句。", ("阿米娅",)),
                TextOp("第二句。", ("阿米娅",)),
                TextOp(" \n"),
                TextOp("\n(原文本)"),
                TextOp("原始角色台词", ("阿米娅",)),
                TextOp("\n", ("阿米娅",)),
                TextOp("\n"),
            ),
        )
        rig = Rig(h=1000)
        rig.send(*evs, Pause("s", 1, EPOCH, 1))
        rendered = "".join(row.label for row in rig.surface.rows)
        self.assertEqual(rendered.count("第一句。"), 1)
        self.assertLess(rendered.index("阴蒂绝顶"), rendered.index("第一句。"))
        self.assertLess(
            rendered.index("第二句。"), rendered.index("(原文本)原始角色台词")
        )

    def test_streaming_failure_before_token_falls_back_cleanly(self) -> None:
        """验证流式输出在首个可见片段前失败时，提示关闭发原子回退包、提示开启预览后闭合。"""

        def fail_before_token(
            cid: int,
            bid: str,
            orig: str,
            output: handle_chat_ai.ChatAiOutput,
            *,
            translator: bool = False,
            direct_mode: bool = False,
        ) -> str:
            def broken() -> Iterator[str]:
                yield "   "
                raise RuntimeError("network")

            got = handle_chat_ai.process_stream_response(
                broken(), direct_mode, lambda c: c, output
            )
            return "(生成失败，使用原文本)" + orig if not got else got

        normal_config.ai_setting.ai_chat_setting[8] = 1
        with mock.patch.object(
            handle_chat_ai, "text_ai", side_effect=fail_before_token
        ):
            self._draw_orgasm()
        evs_off = self.events()
        self.assertEqual([type(ev) for ev in evs_off], [StoryPacket])
        pkt = evs_off[0]
        assert isinstance(pkt, StoryPacket)
        self.assertFalse(pkt.previewed)
        self.assertIn("阴蒂绝顶", ops_text(pkt.notice))
        self.assertIn("(生成失败，使用原文本)原始地文", ops_text(pkt.story))

        self.port.events.clear()
        normal_config.ai_setting.ai_chat_setting[8] = 0
        with mock.patch.object(
            handle_chat_ai, "text_ai", side_effect=fail_before_token
        ):
            self._draw_orgasm()
        evs_on = self.events()
        pkts_on = [ev for ev in evs_on if isinstance(ev, StoryPacket)]
        self.assertEqual(len(pkts_on), 1)
        self.assertTrue(pkts_on[0].previewed)
        text_on = ops_text(pkts_on[0].ops)
        self.assertLess(
            text_on.index("正在调用demo-gpt"),
            text_on.index("(生成失败，使用原文本)原始地文"),
        )

    def test_streaming_mid_stream_disconnect_emits_interrupt_notice(
        self,
    ) -> None:
        """验证流式输出中途断线时中断提示归入 notice 分段，并以单个 previewed StoryPacket 闭合。"""
        normal_config.ai_setting.ai_chat_setting[8] = 1
        normal_config.ai_setting.ai_chat_setting[4] = 0

        def fail_mid_stream(
            cid: int,
            bid: str,
            orig: str,
            output: handle_chat_ai.ChatAiOutput,
            *,
            translator: bool = False,
            direct_mode: bool = False,
        ) -> str:
            def broken() -> Iterator[str]:
                yield "局部流式"
                raise RuntimeError("reset")

            return handle_chat_ai.process_stream_response(
                broken(), direct_mode, lambda c: c, output
            )

        with mock.patch.object(
            handle_chat_ai, "text_ai", side_effect=fail_mid_stream
        ):
            self._draw_orgasm()
        evs = self.events()
        pkts = [ev for ev in evs if isinstance(ev, StoryPacket)]
        self.assertEqual(len(pkts), 1)
        pkt = pkts[0]
        self.assertTrue(pkt.previewed)
        self.assertEqual(
            [seg.kind for seg in pkt.segments],
            ["notice", "story", "notice", "story"],
        )
        self.assertIn("阴蒂绝顶", ops_text(pkt.segments[0].ops))
        self.assertIn("局部流式", ops_text(pkt.segments[1].ops))
        self.assertEqual(
            pkt.segments[2],
            StorySegment("notice", (TextOp("\n(流式生成中断)"),)),
        )
        self.assertIn("(原文本)原始地文", ops_text(pkt.segments[3].ops))

    def _run_fake_openai(
        self, create: object, *, stream: int, hint: int = 0
    ) -> str:
        """以假 openai 客户端驱动一次带二段提示的口上绘制并返回闭合剧情包的全部文本。"""
        ai = normal_config.ai_setting
        fake = SimpleNamespace(
            OpenAI=lambda **_kw: SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=create))
            )
        )
        with (
            mock.patch.dict("sys.modules", {"openai": fake}),
            mock.patch.dict(
                ai.ai_chat_setting,
                {6: 0, 8: hint, 9: 0, 10: 0, 11: 0, 12: 0, 13: 1, 14: stream},
            ),
            mock.patch.object(
                handle_chat_ai, "get_key_type", return_value="OPENAI_API_KEY"
            ),
            mock.patch.dict(ai.ai_chat_api_key, {"OPENAI_API_KEY": "k"}),
            mock.patch.object(
                handle_chat_ai, "build_user_prompt", return_value="prompt"
            ),
        ):
            self._draw_orgasm()
        return "".join(
            ops_text(ev.ops)
            for ev in self.events()
            if isinstance(ev, StoryPacket)
        )

    def test_openai_stream_empty_choices_and_nonstream_blank_fallback(
        self,
    ) -> None:
        """验证尾部空 choices 块不触发中断提示，且非流式纯空白与仅思考回复回退到原文本。"""
        delta = SimpleNamespace(
            choices=[
                SimpleNamespace(delta=SimpleNamespace(content="完整正文。"))
            ]
        )
        stream_text = self._run_fake_openai(
            lambda **_kw: iter([delta, SimpleNamespace(choices=[])]),
            stream=1,
            hint=1,
        )
        self.assertIn("完整正文。", stream_text)
        self.assertNotIn("流式生成中断", stream_text)
        for raw_reply in ("  \t\n ", "<think>仅思考</think>"):
            with self.subTest(raw_reply=raw_reply):
                self.port.events.clear()
                resp = SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content=raw_reply)
                        )
                    ]
                )
                text = self._run_fake_openai(
                    lambda *_a, _r=resp, **_kw: _r, stream=0, hint=0
                )
                self.assertIn("(生成失败，使用原文本)原始地文", text)

    def test_empty_expanded_talk_skips_text_ai(self) -> None:
        """验证展开为空字符串的口上不触发文本AI，纯提示保持 story=()，无提示不发包。"""
        called: list[str] = []
        with (
            mock.patch.object(talk, "code_text_to_draw_text", return_value=""),
            mock.patch.object(
                handle_chat_ai,
                "judge_use_text_ai",
                side_effect=lambda *a, **k: called.append("hit") or "bad",
            ),
        ):
            self._draw_orgasm("{c_orgasm_normal}")
            self._draw_orgasm("{c_orgasm_normal}", second=False)
        self.assertEqual(called, [])
        pkts = [ev for ev in self.events() if isinstance(ev, StoryPacket)]
        self.assertEqual((len(pkts), pkts[0].story), (1, ()))
