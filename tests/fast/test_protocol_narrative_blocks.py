"""
通信协议叙事语义块输出的单元测试。
验证 emit_block 的整块发布、刷出顺序、种类与指令校验，以及监听直出与重连快照对语义种类的保持。
"""

from typing import Any, get_args

from Script.Protocol import (
    ButtonOp,
    NarrativeChunk,
    NarrativeKind,
    PanelChunk,
    ScriptedUiPort,
    TextOp,
    ThreadedUiPort,
    default_first_option,
)
from Script.Protocol._core import MAX_CHUNK_BYTES, MAX_CHUNK_OPS
from tests.fast.base import FastTestCase
from tests.fast.test_protocol_output_channels import TOKEN, _ports


class NarrativeBlockTest(FastTestCase):
    """验证 UiPort.emit_block 在两类端口上发布带语义种类叙事块的契约。"""

    def test_kind_vocabulary_is_closed(self) -> None:
        """验证 NarrativeKind 恰好为五种语义块，未分块叙事批次的 kind 默认为 None。"""
        self.assertEqual(
            set(get_args(NarrativeKind.__value__)),
            {"beat", "cue", "milestone", "summary", "receipt"},
        )
        self.assertIsNone(NarrativeChunk("s", 1, ()).kind)

    def test_block_flushes_the_buffer_then_publishes_one_typed_chunk(
        self,
    ) -> None:
        """验证 emit_block 先按原类型刷出缓冲，再把整块发布为一条带种类的 NarrativeChunk。"""
        for name, port, read in _ports():
            with self.subTest(port=name):
                port.emit_narrative(TextOp("stream"))
                port.emit_block("beat", (TextOp("a\n"), TextOp("b\n")))
                port.emit_panel(ButtonOp("go", "go"))
                port.emit_block("milestone", (TextOp("medal\n"),))
                port.flush()
                self.assertEqual(
                    read(),
                    [
                        NarrativeChunk("s", 1, (TextOp("stream"),)),
                        NarrativeChunk(
                            "s", 2, (TextOp("a\n"), TextOp("b\n")), "beat"
                        ),
                        PanelChunk("s", 3, (ButtonOp("go", "go"),)),
                        NarrativeChunk(
                            "s", 4, (TextOp("medal\n"),), "milestone"
                        ),
                    ],
                )

    def test_a_block_is_never_split(self) -> None:
        """验证超过分块条数与字节上限的语义块仍作为一条叙事批次整体发布。"""
        many = tuple(TextOp(f"{n}\n") for n in range(MAX_CHUNK_OPS + 10))
        heavy = (TextOp("x" * (MAX_CHUNK_BYTES + 1)),)
        for name, port, read in _ports():
            with self.subTest(port=name):
                port.emit_block("summary", many)
                port.emit_block("beat", heavy)
                self.assertEqual(
                    read(),
                    [
                        NarrativeChunk("s", 1, many, "summary"),
                        NarrativeChunk("s", 2, heavy, "beat"),
                    ],
                )

    def test_empty_block_only_flushes(self) -> None:
        """验证空语义块只刷出已有缓冲而不发布叙事批次。"""
        for name, port, read in _ports():
            with self.subTest(port=name):
                port.emit_narrative(TextOp("kept"))
                port.emit_block("receipt", ())
                self.assertEqual(
                    read(), [NarrativeChunk("s", 1, (TextOp("kept"),))]
                )

    def test_bad_kind_or_op_is_refused_before_flushing(self) -> None:
        """验证未知种类抛出 ValueError、按钮类指令抛出 TypeError，且两者都不刷出已有缓冲。"""
        for name, port, read in _ports():
            with self.subTest(port=name):
                port.emit_narrative(TextOp("kept"))
                loose: Any = port
                with self.assertRaises(ValueError):
                    loose.emit_block("dialogue", (TextOp("x"),))
                with self.assertRaises(TypeError):
                    loose.emit_block(
                        "beat", (TextOp("x"), ButtonOp("go", "go"))
                    )
                self.assertEqual(read(), [])
                port.flush()
                self.assertEqual(
                    read(), [NarrativeChunk("s", 1, (TextOp("kept"),))]
                )

    def test_listener_and_reattach_keep_the_kind(self) -> None:
        """验证监听模式立即收到带种类的叙事块，重连快照投影也保留语义种类。"""
        heard: list[object] = []
        scripted = ScriptedUiPort(
            default_first_option(), session_id="s", listener=heard.append
        )
        scripted.emit_block("cue", (TextOp("hint\n"),))
        self.assertEqual(
            heard, [NarrativeChunk("s", 1, (TextOp("hint\n"),), "cue")]
        )
        port = ThreadedUiPort(TOKEN, session_id="s")
        port.emit_block("milestone", (TextOp("medal\n"),))
        projection = port.attach(TOKEN).projection
        self.assertEqual(
            projection,
            (NarrativeChunk("s", 1, (TextOp("medal\n"),), "milestone"),),
        )
