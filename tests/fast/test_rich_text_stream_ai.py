"""
流式文本AI分帧、直接对话与口上全链路富文本回归测试
==================================================
覆盖 Issue #1076 的流式集成契约：
- process_stream_response：跨块转义换行不破坏后续字符、直接对话跨块与重复 text: 抑制、结算前 finish。
- talk + callbacks 全链路：流式富文本实时渲染、纯标签流回退、中断刷出与非流式角色样式保持。
"""

from collections.abc import Callable, Iterable, Iterator
from types import SimpleNamespace
from typing import NoReturn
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
    ScriptedUiPort,
    StoryPacket,
    StoryPreview,
    TextOp,
    default_first_option,
)
from Script.UI.Panel import chat_ai_panel
from tests.fast.base import FastTestCase

TARGET = 1
""" 测试目标角色编号。 """


def _text_ops(port: ScriptedUiPort) -> list[TextOp]:
    """
    刷出协议端口缓冲并收集全部闭合 StoryPacket 中的 TextOp。
    Keyword arguments:
    port -- ScriptedUiPort，测试用协议端口
    Return arguments:
    list[TextOp] -- 按发出顺序排列的 TextOp 列表
    """
    port.flush()
    return [
        op
        for ev in port.events
        if isinstance(ev, StoryPacket)
        for op in ev.ops
        if isinstance(op, TextOp)
    ]


class StreamFramingAndTalkFlowTest(FastTestCase):
    """流式分帧、直接对话与口上回调全链路回归测试。"""

    def setUp(self) -> None:
        """初始化测试世界、角色配色、协议端口与文本AI回调。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(TARGET, "阿米娅", adv=1)
        self.enterContext(working.based_on(core.state()))
        identity.update(TARGET, text_color="#66ccff")
        activity.set_target(0, TARGET)
        activity.set_target(TARGET, 0)
        self.port = ScriptedUiPort(default_first_option(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", self.port))
        self.enterContext(
            mock.patch.object(
                narrative_hooks, "_stories", [narrative_callbacks.publish_story]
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
        cfg = dict.fromkeys((1, 2, 3, 4, 8, 13, 14), 1) | {5: "demo-gpt", 7: 0}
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

    def _draw_orgasm_talk(self, text: str = "原始地文", key: str = "") -> None:
        """以固定二段绝顶行为触发一次口上绘制。"""
        talk.handle_talk_draw(
            TARGET,
            text,
            key,
            second_behavior_id="c_orgasm_normal",
            common_behavior_id="" if key else "c_orgasm_normal",
        )

    def test_split_escaped_newline_and_direct_chat_markers(self) -> None:
        """验证跨块 \\ + n<pink>x</pink> 不破坏 pink 标签，且直接对话跨块与重复 text: 正确处理。"""
        cases = (
            (False, ["你好\\", "n<pink>x</pink>"], "\n你好\nx \n"),
            (
                True,
                [
                    "time:5\nt",
                    "e",
                    "x",
                    "t",
                    ":你好\\",
                    "n<pink>x</pink>te",
                    "xt:尾text",
                ],
                "\n你好\nx尾text \n",
            ),
        )
        for direct_mode, chunks, expected in cases:
            with self.subTest(direct_mode=direct_mode):
                self.port.events.clear()
                with narrative_hooks.story_group():
                    out = chat_ai_panel.DrawOutput(base_style="standard")
                    raw = handle_chat_ai.process_stream_response(
                        chunks, direct_mode, lambda c: c, out
                    )
                ops = _text_ops(self.port)
                self.assertEqual(raw, "".join(chunks))
                self.assertIn(TextOp("x", ("pink",)), ops)
                joined = "".join(op.text for op in ops)
                self.assertNotIn("<pink>", joined)
                self.assertNotIn("text:", joined)
                self.assertEqual(joined, expected)

    def test_direct_chat_calls_finish_before_nonreturning_settle(self) -> None:
        """验证直接对话在 settle 抛出中止异常前已完成 finish 刷出残留字面文本。"""

        class Settled(Exception):
            """用于模拟不返回的直接对话结算回调。"""

        def fake_stream(
            cid: int,
            bid: str,
            orig: str,
            output: handle_chat_ai.ChatAiOutput,
            *,
            translator: bool = False,
            direct_mode: bool = False,
        ) -> handle_chat_ai.DirectModeResult:
            raw = handle_chat_ai.process_stream_response(
                ["time:6\nte", "xt:<red>热</red><bo"],
                direct_mode,
                lambda c: c,
                output,
            )
            return {
                "time": 6,
                "tired": 2,
                "relationship": 2,
                "character_state": -1,
                "experience": -1,
                "text": raw.split("text:", 1)[1],
            }

        def settle(result: handle_chat_ai.DirectModeResult) -> NoReturn:
            raise Settled(result["text"])

        out = chat_ai_panel.DrawOutput(base_style="standard")
        with (
            mock.patch.object(
                handle_chat_ai, "text_ai", side_effect=fake_stream
            ),
            self.assertRaises(Settled) as raised,
            narrative_hooks.story_group(),
        ):
            handle_chat_ai.judge_use_text_ai(
                0,
                constant.Behavior.AI_CHAT_INSTRUCT,
                "动作",
                out,
                settle=settle,
            )
        self.assertEqual(raised.exception.args[0], "<red>热</red><bo")
        self.assertTrue(
            any(isinstance(ev, StoryPreview) for ev in self.port.events)
        )
        self.assertEqual(
            _text_ops(self.port),
            [
                TextOp("\n", ("standard",)),
                TextOp("热", ("red",)),
                TextOp("<bo", ("standard",)),
                TextOp(" \n", ("standard",)),
            ],
        )

    def test_talk_streaming_rich_text_fallback_and_interruption(self) -> None:
        """验证口上流式富文本实时渲染、纯标签流回退（关/开提示）与中断先刷出残留前缀。"""

        def run_stream(
            chunks_factory: Iterable[str] | Callable[[], Iterable[str]],
            *,
            fallback: bool = False,
        ) -> Callable[..., str]:
            def _fake(
                cid: int,
                bid: str,
                orig: str,
                output: handle_chat_ai.ChatAiOutput,
                *,
                translator: bool = False,
                direct_mode: bool = False,
            ) -> str:
                stream = (
                    chunks_factory()
                    if callable(chunks_factory)
                    else chunks_factory
                )
                got = handle_chat_ai.process_stream_response(
                    stream, direct_mode, lambda c: c, output
                )
                if fallback and not got:
                    return "(生成失败，使用原文本)" + orig
                return got

            return _fake

        with mock.patch.object(
            handle_chat_ai,
            "text_ai",
            side_effect=run_stream(
                ["<bo", "ld>粗体</bo", "ld><re", "d>红字</red>普通"]
            ),
        ):
            self._draw_orgasm_talk()
        ops = _text_ops(self.port)
        rendered = "".join(op.text for op in ops)
        self.assertNotIn("<bold>", rendered)
        self.assertNotIn("<red>", rendered)
        self.assertIn(TextOp("粗体", ("standard_bold",)), ops)
        self.assertIn(TextOp("红字", ("red",)), ops)
        self.assertIn(TextOp("普通", ("standard",)), ops)

        self.port.events.clear()
        with mock.patch.object(
            handle_chat_ai,
            "text_ai",
            side_effect=run_stream(["<bold>", "   ", "</bold>"], fallback=True),
        ):
            self._draw_orgasm_talk()
        self.port.flush()
        self.assertEqual([type(ev) for ev in self.port.events], [StoryPacket])
        pkt = self.port.events[0]
        assert isinstance(pkt, StoryPacket)
        self.assertIn(
            "(生成失败，使用原文本)原始地文",
            "".join(op.text for op in pkt.story if isinstance(op, TextOp)),
        )

        self.port.events.clear()
        normal_config.ai_setting.ai_chat_setting[8] = 0
        with mock.patch.object(
            handle_chat_ai,
            "text_ai",
            side_effect=run_stream(["<bold>", "   ", "</bold>"], fallback=True),
        ):
            self._draw_orgasm_talk()
        full_hint = "".join(op.text for op in _text_ops(self.port))
        self.assertLess(
            full_hint.index("正在调用demo-gpt"),
            full_hint.index("(生成失败，使用原文本)原始地文"),
        )

        def broken() -> Iterator[str]:
            yield "<red>半句<bo"
            raise RuntimeError("drop")

        self.port.events.clear()
        normal_config.ai_setting.ai_chat_setting[8] = 1
        with mock.patch.object(
            handle_chat_ai, "text_ai", side_effect=run_stream(broken)
        ):
            self._draw_orgasm_talk()
        self.port.flush()
        pkts = [ev for ev in self.port.events if isinstance(ev, StoryPacket)]
        self.assertEqual(len(pkts), 1)
        self.assertTrue(pkts[0].previewed)
        broken_ops = [op for op in pkts[0].ops if isinstance(op, TextOp)]
        self.assertIn(TextOp("半句", ("red",)), broken_ops)
        self.assertIn(TextOp("<bo", ("red",)), broken_ops)
        broken_text = "".join(op.text for op in broken_ops)
        self.assertLess(
            broken_text.index("<bo"), broken_text.index("(流式生成中断)")
        )

    def test_non_streaming_preserves_character_base_style(self) -> None:
        """验证非流式路径仍保留角色基础样式并正确渲染富文本。"""
        adv_cfg = SimpleNamespace(
            behavior_id=constant.Behavior.SHARE_BLANKLY,
            adv_id=TARGET,
            context="",
        )
        self.enterContext(
            mock.patch.dict(
                callbacks.normal_config.ai_setting.ai_chat_setting,
                {8: 1, 14: 0},
                clear=False,
            )
        )
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "language", "en_US")
        )
        self.enterContext(
            mock.patch.object(
                normal_config.ai_setting, "ai_chat_translator_setting", 2
            )
        )
        self.enterContext(
            mock.patch.dict(game_config.config_talk, {"adv_nonstream": adv_cfg})
        )
        with mock.patch.object(
            handle_chat_ai, "text_ai", return_value="普通<red>重点</red>"
        ):
            self._draw_orgasm_talk("原始台词", "adv_nonstream")
        self.port.flush()
        self.assertEqual([type(ev) for ev in self.port.events], [StoryPacket])
        pkt = self.port.events[0]
        assert isinstance(pkt, StoryPacket)
        self.assertIn(TextOp("普通", ("阿米娅",)), pkt.story)
        self.assertIn(TextOp("重点", ("red",)), pkt.story)

    def test_direct_mode_repeated_marker_is_chunk_invariant(self) -> None:
        """验证直聊重复 text: 标记抑制不受分片边界影响，不会跨已剥离标记误合并。"""
        samples = (
            "time:5\ntext:prefix ttext:ext: suffix",
            "time:5\ntext:prefix ttext:text: suffix",
            "time:5\ntext:prefix ttext:ttext:ext: suffix",
        )
        for sample in samples:
            self.port.events.clear()
            with narrative_hooks.story_group():
                base_out = chat_ai_panel.DrawOutput(base_style="standard")
                handle_chat_ai.process_stream_response(
                    [sample], True, lambda c: c, base_out
                )
            expected = "".join(op.text for op in _text_ops(self.port))
            for cut in range(1, len(sample)):
                with self.subTest(sample=sample, cut=cut):
                    self.port.events.clear()
                    with narrative_hooks.story_group():
                        out = chat_ai_panel.DrawOutput(base_style="standard")
                        handle_chat_ai.process_stream_response(
                            [sample[:cut], sample[cut:]], True, lambda c: c, out
                        )
                    got = "".join(op.text for op in _text_ops(self.port))
                    self.assertEqual(got, expected)
            with self.subTest(sample=sample, cut="1char"):
                self.port.events.clear()
                with narrative_hooks.story_group():
                    out = chat_ai_panel.DrawOutput(base_style="standard")
                    handle_chat_ai.process_stream_response(
                        list(sample), True, lambda c: c, out
                    )
                got = "".join(op.text for op in _text_ops(self.port))
                self.assertEqual(got, expected)
