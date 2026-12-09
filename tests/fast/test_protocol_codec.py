"""
协议纯数据 JSON 线缆编解码器与长度前缀二进制分帧的快速单元测试。
覆盖全部 33 种载荷与 5 种会话信封的完整往返、Schema 完整性守卫、
紧凑 UTF-8 格式、严格边界拒绝以及流式部分读写与分帧错误路径。
"""

import dataclasses
import io
import json
import struct
import sys
from typing import Any

from Script import Protocol as P
from tests.fast.base import FastTestCase


class _ChunkedSocket:
    """按固定块上限模拟套接字 sendall 与 recv 分片行为的测试替身。"""

    def __init__(self, step: int) -> None:
        self._buf, self._pos, self._step, self.recv_calls = (
            bytearray(),
            0,
            step,
            0,
        )

    def sendall(self, data: bytes) -> None:
        self._buf.extend(data)

    def recv(self, size: int) -> bytes:
        self.recv_calls += 1
        end = min(self._pos + min(size, self._step), len(self._buf))
        out, self._pos = bytes(self._buf[self._pos : end]), end
        return out


class _PartialStream:
    """按固定上限模拟部分写入、刷新计数与按块读取的字节流测试替身。"""

    def __init__(self, step: int, zero_write: bool = False) -> None:
        self._buf, self._pos, self._step = bytearray(), 0, step
        self._zero_write, self.flushed, self.write_calls = zero_write, 0, 0

    def write(self, data: bytes | memoryview) -> int:
        self.write_calls += 1
        if self._zero_write:
            return 0
        take = min(len(data), self._step)
        self._buf.extend(data[:take])
        return take

    def flush(self) -> None:
        self.flushed += 1

    def read(self, size: int) -> bytes:
        end = min(self._pos + min(size, self._step), len(self._buf))
        out, self._pos = bytes(self._buf[self._pos : end]), end
        return out


class _SpyReader:
    """仅提供帧头并记录读取字节数的监视器，用于验证超限帧不读取帧体。"""

    def __init__(self, header: bytes) -> None:
        self._data, self._pos, self.bytes_read = header, 0, 0

    def read(self, size: int) -> bytes:
        if self._pos >= len(self._data):
            raise AssertionError("body must not be read for oversized frame")
        end = min(self._pos + size, len(self._data))
        chunk, self._pos = self._data[self._pos : end], end
        self.bytes_read += len(chunk)
        return chunk


def _as_dict(sample: P.WirePayload) -> dict[str, Any]:
    return json.loads(P.encode_payload(sample).decode("utf-8"))


def _mut(sample: P.WirePayload, **edits: Any) -> str:
    obj = _as_dict(sample)
    obj.update(edits)
    return json.dumps(obj)


def _mut_env(sample: P.WireEnvelope, **edits: Any) -> str:
    obj = json.loads(P.encode_envelope(sample).decode("utf-8"))
    obj.update(edits)
    return json.dumps(obj)


def _build_samples() -> (
    tuple[dict[type, P.WirePayload], dict[type, P.WireEnvelope]]
):
    t = P.TextOp("罗德岛 · 阿米娅 ▼继续", ("standard", "bold"), "提示")
    btn = P.ButtonOp("出发", "100", ("standard",), ("onbutton",), "行动")
    img = P.ImageOp("char_002_amiya", "阿米娅")
    batch = P.ImageBatchOp(("bg_01", "fg_02"))
    ibtn = P.ImageButtonOp("icon_go", "200", "图标按钮")
    bar = P.BarOp("hp_fill", "hp_track", 20, 75, 100)
    sty = P.StyleDefOp("w", "#f00", "#000", "Sarasa", 16, True, False, True)
    bg = P.BgColorOp("#101010")
    cbtn = P.ClearButtonsOp(("100", "200"))
    sn = P.StorySegment("notice", (t, bar))
    ss = P.StorySegment("story", (P.TextOp("剧情正文"), img, batch, sty, bg))
    spkt = P.StoryPacket("s", 4, segments=(sn, ss), previewed=True)
    sump = P.SummaryPacket("s", 5, (t, bar))
    prev = P.StoryPreview("s", 6, (sn, ss))
    rchk = P.RenderChunk("s", 1, (t, btn, ibtn, cbtn))
    nchk = P.NarrativeChunk("s", 2, (t, img, batch, bar, sty, bg))
    pchk = P.PanelChunk("s", 3, (t, btn, cbtn), replace=True)
    clr = P.Clear("s", 7, "buttons")
    sync = P.SyncPanel("s", 8, 42, "pick")
    pause = P.Pause("s", 9, 2, 11, skippable=False, line_mode=True)
    choose = P.Choose("s", 10, 2, 12, ("100", "200"), echo=True)
    inp = P.InputText("s", 11, 2, 13, sys.maxsize, allow_empty=True)
    skip = P.SkipPauses("s", 12, True)
    ex = P.Exit("s", 13, "normal", save_slot="slot_1")
    diag = P.DiagnosticNotice("s", 14, "warning", "摘要", "详情", "core", 3)
    cont = P.Continue(2, 11, skip_pauses=True)
    subc = P.SubmitChoice(2, 12, "100", origin="button")
    subt = P.SubmitText(2, 13, "博士你好")
    canc = P.Cancel(2, "user_close")
    proj = (rchk, nchk, pchk, spkt, sump, prev, clr, sync)
    snap = P.AttachmentSnapshot("s", 2, 14, proj, choose, True)
    attn = P.AttentionProjection(5, "awaiting_backend", "choose", 9, ("100",))
    cfg = P.FrontendInitConfig(1280, 720, 90, 18, "#000", frozenset({"z", "a"}))
    box = P.InputBoxStyle("#eee", "#111", "#333", "Sarasa Mono SC", 15)
    boot = P.FrontendBootstrap(box, "↓最新", "▼继续", ("甲乙", "丙丁"))
    payloads: dict[type, P.WirePayload] = {
        type(v): v for v in locals().values() if type(v) in P.PAYLOAD_TYPES
    }
    envelopes: dict[type, P.WireEnvelope] = {
        P.HelloEnvelope: P.HelloEnvelope("tok", cfg, P.WIRE_PROTOCOL_VERSION),
        P.BootstrapEnvelope: P.BootstrapEnvelope(boot, snap),
        P.EventEnvelope: P.EventEnvelope(spkt),
        P.DiagnosticEnvelope: P.DiagnosticEnvelope(diag),
        P.ResponseEnvelope: P.ResponseEnvelope(subc),
    }
    return payloads, envelopes


class ProtocolCodecTest(FastTestCase):
    """验证协议 JSON 线缆编解码器与二进制长度前缀分帧的全部契约。"""

    def test_schema_completeness_and_every_type_roundtrip(self) -> None:
        """守卫 Script.Protocol 全部公开数据类均被编解码表覆盖、字段集合一致且全部可无损往返。"""
        exported = {
            obj
            for name in P.__all__
            if dataclasses.is_dataclass(obj := getattr(P, name))
            and isinstance(obj, type)
        }
        self.assertEqual(len(P.PAYLOAD_TYPES), 33)
        self.assertEqual(len(P.ENVELOPE_TYPES), 5)
        self.assertEqual(
            P.ENVELOPE_TAGS,
            {"hello", "bootstrap", "event", "diagnostic", "response"},
        )
        self.assertEqual(exported, P.PAYLOAD_TYPES | P.ENVELOPE_TYPES)

        payloads, envelopes = _build_samples()
        self.assertEqual(set(payloads), P.PAYLOAD_TYPES)
        for cls, sample in payloads.items():
            with self.subTest(payload=cls.__name__):
                raw = P.encode_payload(sample)
                parsed = json.loads(raw.decode("utf-8"))
                self.assertEqual(parsed["type"], cls.__name__)
                fields = {f.name for f in dataclasses.fields(cls)}
                self.assertEqual(set(parsed) - {"type"}, fields)
                decoded = P.decode_payload(raw)
                self.assertIs(type(decoded), cls)
                self.assertEqual(decoded, sample)

        self.assertEqual(set(envelopes), P.ENVELOPE_TYPES)
        for cls, sample in envelopes.items():
            with self.subTest(envelope=cls.__name__):
                raw = P.encode_envelope(sample)
                parsed = json.loads(raw.decode("utf-8"))
                self.assertIn(parsed["envelope"], P.ENVELOPE_TAGS)
                fields = {f.name for f in dataclasses.fields(cls)}
                self.assertEqual(set(parsed) - {"envelope"}, fields)
                decoded = P.decode_envelope(raw)
                self.assertIs(type(decoded), cls)
                self.assertEqual(decoded, sample)

    def test_roundtrip_fidelity_edge_cases_and_compact_utf8(self) -> None:
        """验证 None/空元组/空串区分、大整数、集合排序确定性、子类保真与紧凑 UTF-8 编码格式。"""
        self.assertEqual(
            P.decode_payload(P.encode_payload(P.ClearButtonsOp(None))),
            P.ClearButtonsOp(None),
        )
        empty_clear = P.decode_payload(P.encode_payload(P.ClearButtonsOp(())))
        self.assertEqual(empty_clear, P.ClearButtonsOp(()))
        assert isinstance(empty_clear, P.ClearButtonsOp)
        self.assertIs(type(empty_clear.command_ids), tuple)

        for item in (
            P.InputBoxStyle(font="", font_size=None),
            P.Exit("s", 1, "cancelled", save_slot=None),
            P.AttachmentSnapshot("s", 1, 0, (), None, False),
            P.AttentionProjection(1, "hold_page", None, 2, ("continue",)),
            P.InputText("s", 3, 1, 7, sys.maxsize, allow_empty=False),
            P.NarrativeChunk("s", 4, (P.TextOp("罗德岛 · 阿米娅 ▼继续"),)),
            P.PanelChunk("s", 5, (P.TextOp("面板"),), replace=True),
            P.RenderChunk("s", 6, (P.TextOp("普通"),)),
        ):
            decoded = P.decode_payload(P.encode_payload(item))
            self.assertIs(type(decoded), type(item))
            self.assertEqual(decoded, item)

        boot_none = P.BootstrapEnvelope(P.FrontendBootstrap(), snapshot=None)
        raw_boot = P.encode_envelope(boot_none)
        for view in (
            raw_boot,
            bytearray(raw_boot),
            memoryview(raw_boot),
            raw_boot.decode("utf-8"),
        ):
            self.assertEqual(P.decode_envelope(view), boot_none)

        c1 = P.FrontendInitConfig(
            800, 600, 80, 14, "#000", frozenset({"b", "a"})
        )
        c2 = P.FrontendInitConfig(
            800, 600, 80, 14, "#000", frozenset({"a", "b"})
        )
        raw_cfg = P.encode_payload(c1)
        self.assertEqual(raw_cfg, P.encode_payload(c2))
        self.assertEqual(json.loads(raw_cfg)["capabilities"], ["a", "b"])
        dec_cfg = P.decode_payload(raw_cfg)
        assert isinstance(dec_cfg, P.FrontendInitConfig)
        self.assertIs(type(dec_cfg.capabilities), frozenset)

        raw_cjk = P.encode_payload(P.TextOp("罗德岛·阿米娅▼继续", ("s1",), ""))
        self.assertIn("罗德岛·阿米娅▼继续".encode("utf-8"), raw_cjk)
        self.assertNotIn(b"\\u", raw_cjk)
        self.assertNotIn(b": ", raw_cjk)
        self.assertNotIn(b", ", raw_cjk)

    def test_decode_rejects_malformed_json_and_key_errors(self) -> None:
        """验证非法 UTF-8、坏 JSON、NaN/Infinity、非对象根节点、未知标签及缺键多键均抛 WireCodecError。"""
        bad_raw: list[Any] = [
            b"\xff\xfe",
            b"{not json",
            b'{"type":"BgColorOp","color":NaN}',
            b'{"type":"BgColorOp","color":Infinity}',
            b'{"type":"BgColorOp","color":-Infinity}',
            b"[]",
            b'"hello"',
            b"123",
            b"null",
            b"true",
            12345,
            b'{"type":"NoSuchOp"}',
            b'{"type":1}',
            b'{"type":"BgColorOp"}',
            b'{"type":"BgColorOp","color":"#000","extra":1}',
            b"[" * 2000 + b"]" * 2000,
        ]
        for bad in bad_raw:
            with self.assertRaises(P.WireCodecError):
                P.decode_payload(bad)

        ex_w = _as_dict(P.Exit("s", 1, "normal"))
        for bad_env in (
            b"\xff",
            b'{"envelope":"unknown"}',
            b'{"envelope":1}',
            b'{"envelope":"event"}',
            json.dumps({"envelope": "event", "payload": ex_w, "extra": 1}),
            b"[" * 2000 + b"]" * 2000,
        ):
            with self.assertRaises(P.WireCodecError):
                P.decode_envelope(bad_env)

    def test_decode_rejects_wrong_types_literals_unions_and_invariants(
        self,
    ) -> None:
        """验证错误原语类型、非法枚举值、受限联合越界与领域不变量违规全部被严格拒绝。"""
        btn_w = _as_dict(P.ButtonOp("b", "1"))
        ex_w = _as_dict(P.Exit("s", 1, "normal"))
        seg = P.StorySegment("story", (P.TextOp("a"),))
        diag = P.DiagnosticNotice("s", 1, "info", "ok")
        snap = P.AttachmentSnapshot("s", 1, 1, (), None, False)
        attn = P.AttentionProjection(1, "awaiting_backend", "wait", 1, ())
        cfg = P.FrontendInitConfig(1, 1, 1, 1, "#0")

        for bad in (
            _mut(P.TextOp("a"), text=123),
            _mut(P.TextOp("a"), style="s"),
            _mut(P.TextOp("a"), style=[1]),
            _mut(P.Clear("s", 1, "screen"), seq=True),
            _mut(P.Clear("s", 1, "screen"), seq=1.5),
            _mut(P.SkipPauses("s", 1, True), enabled=1),
            _mut(P.InputBoxStyle(), font_size=True),
            _mut(cfg, capabilities=[1]),
            _mut(P.Clear("s", 1, "screen"), target="bad"),
            _mut(P.SyncPanel("s", 1, 1, "pick"), mode="bad"),
            _mut(P.Exit("s", 1, "normal"), reason="bad"),
            _mut(P.SubmitChoice(1, 1, "1"), origin="mouse"),
            _mut(seg, kind="bad"),
            _mut(diag, level="fatal"),
            _mut(attn, attention="bad"),
            _mut(attn, request_kind="bad"),
            _mut(P.NarrativeChunk("s", 1, ()), ops=[btn_w]),
            _mut(P.SummaryPacket("s", 1, ()), ops=[btn_w]),
            _mut(seg, ops=[btn_w]),
            _mut(seg, ops=[]),
            _mut(P.StoryPacket("s", 1, segments=(seg,)), segments=[]),
            _mut(P.StoryPreview("s", 1, (seg,)), segments=[]),
            _mut(diag, summary="   "),
            _mut(diag, count=-1),
            _mut(snap, projection=[ex_w]),
            _mut(snap, pending_request=ex_w),
        ):
            with self.assertRaises(P.WireCodecError):
                P.decode_payload(bad)

        hello = P.HelloEnvelope("t", cfg)
        ev = P.EventEnvelope(P.Exit("s", 1, "normal"))
        for bad_env in (
            _mut_env(hello, protocol_version=0),
            _mut_env(hello, protocol_version=-1),
            _mut_env(hello, protocol_version=True),
            _mut_env(ev, payload=_as_dict(P.Continue(1, 1))),
            _mut_env(ev, payload=_as_dict(diag)),
            _mut_env(P.DiagnosticEnvelope(diag), payload=ex_w),
            _mut_env(
                P.ResponseEnvelope(P.Continue(1, 1)),
                payload=_as_dict(P.Pause("s", 1, 1, 1)),
            ),
        ):
            with self.assertRaises(P.WireCodecError):
                P.decode_envelope(bad_env)

    def test_encode_rejects_unsupported_and_invalid_values(self) -> None:
        """验证编码侧同样拒绝未注册对象、子类伪造、错误载荷类型、非法诊断与非法版本号。"""

        class _SubTextOp(P.TextOp):
            """用于验证编码侧按精确类型分发而非 isinstance 的子类替身。"""

        bad_ops: Any = (P.ButtonOp("b", "1"),)
        bad_p: list[Any] = [
            object(),
            {"type": "BgColorOp", "color": "#000"},
            _SubTextOp("x"),
            P.EventEnvelope(P.Exit("s", 1, "normal")),
            P.DiagnosticNotice("s", 1, "info", "   "),
            P.DiagnosticNotice("s", 1, "info", "ok", count=-1),
            P.NarrativeChunk("s", 1, bad_ops),
        ]
        for bad in bad_p:
            with self.assertRaises(P.WireCodecError):
                P.encode_payload(bad)

        cfg = P.FrontendInitConfig(1, 1, 1, 1, "#0")
        bad_evt: Any = P.Continue(1, 1)
        bad_diag: Any = P.Exit("s", 1, "normal")
        bad_rsp: Any = P.Pause("s", 1, 1, 1)
        bad_e: list[Any] = [
            object(),
            P.BgColorOp("#000"),
            P.HelloEnvelope("t", cfg, protocol_version=0),
            P.HelloEnvelope("t", cfg, protocol_version=-2),
            P.EventEnvelope(bad_evt),
            P.DiagnosticEnvelope(bad_diag),
            P.ResponseEnvelope(bad_rsp),
        ]
        for bad_env in bad_e:
            with self.assertRaises(P.WireCodecError):
                P.encode_envelope(bad_env)

    def test_framing_binary_header_streams_chunking_and_errors(self) -> None:
        """验证大端 uint32 帧头、BytesIO 与套接字多帧往返、1 字节分片、EOF 与全部错误路径。"""
        self.assertEqual(P.HEADER_SIZE, 4)
        self.assertEqual(P.DEFAULT_MAX_FRAME_BYTES, 16 * 1024 * 1024)

        body = "罗德岛".encode("utf-8")
        framed = P.encode_frame(body)
        self.assertEqual(framed, struct.pack(">I", len(body)) + body)
        self.assertEqual(P.encode_frame(bytearray(body)), framed)
        self.assertEqual(P.encode_frame(memoryview(body)), framed)

        bio = io.BytesIO()
        P.write_frame(bio, b"one")
        P.write_frame(bio, b"two-bytes")
        bio.seek(0)
        self.assertEqual(P.read_frame(bio), b"one")
        self.assertEqual(P.read_frame(bio), b"two-bytes")
        self.assertIsNone(P.read_frame(bio))
        self.assertIsNone(P.read_frame(io.BytesIO()))

        for step in (1, 3):
            sock = _ChunkedSocket(step)
            P.write_frame(sock, b"alpha")
            P.write_frame(sock, b"beta-gamma")
            self.assertEqual(P.read_frame(sock), b"alpha")
            self.assertEqual(P.read_frame(sock), b"beta-gamma")
            self.assertIsNone(P.read_frame(sock))
            self.assertGreater(sock.recv_calls, 4)

        stream = _PartialStream(2)
        P.write_frame(stream, b"hello-world")
        self.assertGreater(stream.write_calls, 1)
        self.assertEqual(stream.flushed, 1)
        self.assertEqual(P.read_frame(stream), b"hello-world")
        self.assertIsNone(P.read_frame(stream))

        class _NoneReader:
            """返回 None 模拟非阻塞原始流的测试替身。"""

            def read(self, size: int) -> None:
                return None

        for fn in (
            lambda: P.write_frame(_PartialStream(2, zero_write=True), b"x"),
            lambda: P.write_frame(object(), b"x"),
            lambda: P.read_frame(object()),
            lambda: P.read_frame(_NoneReader()),
            lambda: P.read_frame(io.StringIO("abcd")),
            lambda: P.encode_frame(b""),
            lambda: P.read_frame(io.BytesIO(b"\x00\x00\x00\x00")),
        ):
            with self.assertRaises(P.FrameError):
                fn()
        with self.assertRaises(P.FrameTooLargeError):
            P.encode_frame(b"12345", max_frame_bytes=4)

        spy = _SpyReader(struct.pack(">I", 1024))
        with self.assertRaises(P.FrameTooLargeError):
            P.read_frame(spy, max_frame_bytes=16)
        self.assertEqual(spy.bytes_read, P.HEADER_SIZE)

        for tr in (
            b"\x00",
            b"\x00\x00",
            b"\x00\x00\x00",
            b"\x00\x00\x00\x05abc",
        ):
            with self.assertRaises(P.TruncatedFrameError):
                P.read_frame(io.BytesIO(tr))

        for bad_limit in (0, -1, True, 0x1_0000_0000):
            for fn in (
                lambda lim=bad_limit: P.encode_frame(b"x", max_frame_bytes=lim),
                lambda lim=bad_limit: P.read_frame(
                    io.BytesIO(), max_frame_bytes=lim
                ),
                lambda lim=bad_limit: P.write_frame(
                    io.BytesIO(), b"x", max_frame_bytes=lim
                ),
            ):
                with self.assertRaises(P.FrameError):
                    fn()

    def test_end_to_end_framed_envelope_stream_roundtrip(self) -> None:
        """验证五种会话信封经编码、分帧、分片流传输与解码后的端到端无损往返。"""
        envelopes = list(_build_samples()[1].values())
        big_panel = P.EventEnvelope(
            P.PanelChunk(
                "s",
                99,
                tuple(
                    (
                        P.ButtonOp(f"选项{i}", str(i), tooltip="提示")
                        if i % 2
                        else P.TextOp(f"行{i}：罗德岛")
                    )
                    for i in range(400)
                ),
                replace=True,
            )
        )
        envelopes.append(big_panel)
        stream = _PartialStream(7)
        for env in envelopes:
            P.write_frame(stream, P.encode_envelope(env))
        received: list[P.WireEnvelope] = []
        while (frame := P.read_frame(stream)) is not None:
            received.append(P.decode_envelope(frame))
        self.assertEqual(received, envelopes)
