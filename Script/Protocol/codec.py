"""
通信协议纯数据 JSON 线缆编解码器与会话信封模块，仅依赖 Python 标准库与 Script.Protocol。
通过声明式字段表严格校验并编解码全部协议载荷与五种会话信封，确保类型与键集合精确匹配。
"""

import json
import types
from dataclasses import dataclass
from typing import (
    Any,
    NoReturn,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from Script.Protocol import bootstrap as _b
from Script.Protocol import diagnostic_events as _d
from Script.Protocol import messages as _m
from Script.Protocol import narrative_events as _n

WIRE_PROTOCOL_VERSION: int = 1


class WireCodecError(ValueError):
    """协议 JSON 线缆编解码或边界字段校验失败时抛出的统一异常。"""


@dataclass(frozen=True, slots=True)
class HelloEnvelope:
    """前端连接后端时发送的握手信封，携带鉴权令牌、初始配置与协议版本。"""

    token: str
    config: _m.FrontendInitConfig
    protocol_version: int = WIRE_PROTOCOL_VERSION


@dataclass(frozen=True, slots=True)
class BootstrapEnvelope:
    """后端在握手通过后返回的引导信封，携带启动引导载荷与可选接入快照。"""

    bootstrap: _b.FrontendBootstrap
    snapshot: _m.AttachmentSnapshot | None = None


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """承载常规后端事件的会话信封。"""

    payload: _m.BackendEvent


@dataclass(frozen=True, slots=True)
class DiagnosticEnvelope:
    """承载带外诊断通知的会话信封。"""

    payload: _d.DiagnosticNotice


@dataclass(frozen=True, slots=True)
class ResponseEnvelope:
    """承载前端交互应答或取消请求的会话信封。"""

    payload: _m.UiResponse


type WireEnvelope = (
    HelloEnvelope
    | BootstrapEnvelope
    | EventEnvelope
    | DiagnosticEnvelope
    | ResponseEnvelope
)

type WirePayload = (
    _m.RenderOp
    | _m.BackendEvent
    | _m.StorySegment
    | _d.DiagnosticNotice
    | _m.UiResponse
    | _m.AttachmentSnapshot
    | _m.AttentionProjection
    | _m.FrontendInitConfig
    | _b.InputBoxStyle
    | _b.FrontendBootstrap
)

type _Fields = tuple[tuple[str, str, str], ...]


def _lit(alias: Any) -> frozenset[str]:
    tp = alias.__value__ if isinstance(alias, TypeAliasType) else alias
    return frozenset(get_args(tp))


def _flatten(tp: Any, valid: frozenset[type[Any]]) -> frozenset[type[Any]]:
    if isinstance(tp, TypeAliasType):
        tp = tp.__value__
    if get_origin(tp) in (types.UnionType, Union):
        out: set[type[Any]] = set()
        for arg in get_args(tp):
            out.update(_flatten(arg, valid))
        return frozenset(out)
    if isinstance(tp, type):
        return frozenset(c for c in valid if issubclass(c, tp))
    return frozenset()


_LITS: dict[str, frozenset[str]] = {
    "clear": _lit(_m.ClearTarget),
    "mode": _lit(_m.PanelMode),
    "exit": _lit(_m.ExitReason),
    "origin": _lit(get_type_hints(_m.SubmitChoice)["origin"]),
    "seg": _lit(_n.SegmentKind),
    "diag": _lit(_d.DiagnosticLevel),
    "attn": _lit(_m.Attention),
    "rk": _lit(_m.RequestKind),
}
_SCALARS: dict[str, type[Any]] = {"str": str, "int": int, "bool": bool}


def _parse(spec: str) -> _Fields:
    return tuple(
        (p[0], p[1], p[2] if len(p) == 3 else "")
        for p in (tok.split(":") for tok in spec.split())
    )


_E = "session_id:str seq:int "
_Q = _E + "controller_epoch:int request_id:int "
_R = "controller_epoch:int request_id:int "

_PAYLOAD_SPECS: dict[type[Any], _Fields] = {
    c: _parse(s)
    for c, s in {
        _m.TextOp: "text:str style:strs tooltip:str",
        _m.ButtonOp: "label:str command_id:str normal_style:strs hover_style:strs tooltip:str",
        _m.ImageOp: "asset_id:str tooltip:str",
        _m.ImageBatchOp: "asset_ids:strs",
        _m.ImageButtonOp: "asset_id:str command_id:str tooltip:str",
        _m.BarOp: "fill_asset:str track_asset:str width:int value:int max_value:int",
        _m.StyleDefOp: "name:str fg:str bg:str font:str size:int bold:bool underline:bool italic:bool",
        _m.BgColorOp: "color:str",
        _m.ClearButtonsOp: "command_ids:?strs",
        _m.RenderChunk: _E + "ops:seq:op",
        _m.NarrativeChunk: _E + "ops:seq:narr",
        _m.PanelChunk: _E + "ops:seq:op replace:bool",
        _m.StorySegment: "kind:lit:seg ops:seq:narr",
        _m.StoryPacket: _E + "segments:seq:StorySegment previewed:bool",
        _m.SummaryPacket: _E + "ops:seq:narr",
        _m.StoryPreview: _E + "segments:seq:StorySegment",
        _m.Clear: _E + "target:lit:clear",
        _m.SyncPanel: _E + "panel_id:int mode:lit:mode",
        _m.Pause: _Q + "skippable:bool line_mode:bool",
        _m.Choose: _Q + "valid_ids:strs echo:bool",
        _m.InputText: _Q + "max_len:int allow_empty:bool",
        _m.SkipPauses: _E + "enabled:bool",
        _m.Exit: _E + "reason:lit:exit save_slot:?str",
        _d.DiagnosticNotice: _E
        + "level:lit:diag summary:str detail:str source:str count:int",
        _m.Continue: _R + "skip_pauses:bool",
        _m.SubmitChoice: _R + "raw_value:str origin:lit:origin",
        _m.SubmitText: _R + "text:str",
        _m.Cancel: "controller_epoch:int reason:str",
        _m.AttachmentSnapshot: "session_id:str controller_epoch:int watermark_seq:int projection:seq:proj pending_request:?obj:req skip_pauses:bool",
        _m.AttentionProjection: "version:int attention:lit:attn request_kind:?lit:rk seq:int actions:strs",
        _m.FrontendInitConfig: "window_width:int window_height:int text_width:int font_size:int background:str capabilities:set",
        _b.InputBoxStyle: "foreground:str background:str selectbackground:str font:str font_size:?int",
        _b.FrontendBootstrap: "input_style:obj:InputBoxStyle scroll_bottom_label:str continue_label:str warmup_lines:strs",
    }.items()
}

_ENVELOPE_SPECS: tuple[tuple[str, type[Any], _Fields], ...] = tuple(
    (t, c, _parse(s))
    for t, c, s in (
        (
            "hello",
            HelloEnvelope,
            "protocol_version:pos_int token:str config:obj:FrontendInitConfig",
        ),
        (
            "bootstrap",
            BootstrapEnvelope,
            "bootstrap:obj:FrontendBootstrap snapshot:?obj:AttachmentSnapshot",
        ),
        ("event", EventEnvelope, "payload:obj:evt"),
        ("diagnostic", DiagnosticEnvelope, "payload:obj:DiagnosticNotice"),
        ("response", ResponseEnvelope, "payload:obj:rsp"),
    )
)

PAYLOAD_TYPES: frozenset[type] = frozenset(_PAYLOAD_SPECS)
ENVELOPE_TYPES: frozenset[type] = frozenset(c for _, c, _ in _ENVELOPE_SPECS)
ENVELOPE_TAGS: frozenset[str] = frozenset(t for t, _, _ in _ENVELOPE_SPECS)

_PAYLOAD_BY_TYPE: dict[type[Any], tuple[str, _Fields]] = {
    c: (c.__name__, f) for c, f in _PAYLOAD_SPECS.items()
}
_PAYLOAD_BY_TAG: dict[str, tuple[type[Any], _Fields, frozenset[str]]] = {
    c.__name__: (c, f, frozenset({"type", *(n for n, _, _ in f)}))
    for c, f in _PAYLOAD_SPECS.items()
}
_ENVELOPE_BY_TYPE: dict[type[Any], tuple[str, _Fields]] = {
    c: (t, f) for t, c, f in _ENVELOPE_SPECS
}
_ENVELOPE_BY_TAG: dict[str, tuple[type[Any], _Fields, frozenset[str]]] = {
    t: (c, f, frozenset({"envelope", *(n for n, _, _ in f)}))
    for t, c, f in _ENVELOPE_SPECS
}
_PAYLOAD_SET: frozenset[type[Any]] = frozenset(_PAYLOAD_SPECS)
_PROJ_TYPE: Any = get_args(get_type_hints(_m.AttachmentSnapshot)["projection"])[
    0
]
_GROUPS: dict[str, frozenset[type[Any]]] = {
    "narr": _flatten(_m.NarrativeOp, _PAYLOAD_SET),
    "op": _flatten(_m.RenderOp, _PAYLOAD_SET),
    "req": _flatten(_m.UiRequest, _PAYLOAD_SET),
    "proj": _flatten(_PROJ_TYPE, _PAYLOAD_SET),
    "evt": _flatten(_m.BackendEvent, _PAYLOAD_SET),
    "rsp": _flatten(_m.UiResponse, _PAYLOAD_SET),
}
_ALLOWED: dict[str, frozenset[type[Any]]] = {
    **_GROUPS,
    **{c.__name__: frozenset({c}) for c in _PAYLOAD_SPECS},
}


def _reject_constant(token: str) -> NoReturn:
    raise WireCodecError(f"unsupported JSON constant: {token}")


def _load(raw: bytes | bytearray | memoryview | str) -> dict[str, Any]:
    if isinstance(raw, (bytes, bytearray, memoryview)):
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WireCodecError("invalid UTF-8 wire bytes") from exc
    elif type(raw) is str:
        text = raw
    else:
        raise WireCodecError("wire input must be bytes-like or str")
    try:
        parsed = json.loads(text, parse_constant=_reject_constant)
    except WireCodecError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise WireCodecError(f"malformed JSON: {exc}") from exc
    if type(parsed) is not dict:
        raise WireCodecError("wire JSON root must be an object")
    return parsed


def _dump(data: dict[str, Any]) -> bytes:
    try:
        return json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WireCodecError(f"failed to serialize JSON: {exc}") from exc


def _validate(cls: type[Any], obj: Any) -> Any:
    if cls is _d.DiagnosticNotice:
        try:
            _d.validate_diagnostic(obj.level, obj.summary, obj.count)
        except ValueError as exc:
            raise WireCodecError(str(exc)) from exc
    return obj


def _conv_obj(val: Any, allowed: frozenset[type[Any]], enc: bool) -> Any:
    if enc:
        return _enc_rec(val, "type", _PAYLOAD_BY_TYPE, allowed)
    return _dec_rec(val, "type", _PAYLOAD_BY_TAG, allowed)


def _conv(val: Any, kind: str, arg: str, field: str, enc: bool) -> Any:
    if kind.startswith("?"):
        if val is None:
            return None
        kind = kind[1:]
    if kind in _SCALARS:
        if type(val) is not _SCALARS[kind]:
            raise WireCodecError(f"{field}: expected {kind}")
        return val
    if kind == "pos_int":
        if type(val) is not int or val < 1:
            raise WireCodecError(f"{field}: expected positive int")
        return val
    if kind == "lit":
        if type(val) is not str or val not in _LITS[arg]:
            raise WireCodecError(f"{field}: invalid literal {val!r}")
        return val
    if kind in ("strs", "set"):
        in_t = (tuple if kind == "strs" else frozenset) if enc else list
        if type(val) is not in_t or any(type(x) is not str for x in val):
            raise WireCodecError(f"{field}: expected {kind}")
        if enc:
            return list(val) if kind == "strs" else sorted(val)
        return tuple(val) if kind == "strs" else frozenset(val)
    allowed = _ALLOWED[arg]
    if kind == "obj":
        return _conv_obj(val, allowed, enc)
    if kind == "seq":
        if type(val) is not (tuple if enc else list):
            raise WireCodecError(f"{field}: expected seq")
        items = [_conv_obj(x, allowed, enc) for x in val]
        return items if enc else tuple(items)
    raise WireCodecError(f"unknown spec {kind!r}")


def _enc_rec(
    value: Any,
    tag_key: str,
    by_type: dict[type[Any], tuple[str, _Fields]],
    allowed: frozenset[type[Any]] | None = None,
) -> dict[str, Any]:
    cls = type(value)
    entry = by_type.get(cls)
    if entry is None or (allowed is not None and cls not in allowed):
        raise WireCodecError(f"unsupported {tag_key}: {cls.__name__}")
    _validate(cls, value)
    tag, fields = entry
    return {
        tag_key: tag,
        **{n: _conv(getattr(value, n), k, a, n, True) for n, k, a in fields},
    }


def _dec_rec(
    data: Any,
    tag_key: str,
    by_tag: dict[str, tuple[type[Any], _Fields, frozenset[str]]],
    allowed: frozenset[type[Any]] | None = None,
) -> Any:
    if type(data) is not dict:
        raise WireCodecError("expected JSON object")
    tag = data.get(tag_key)
    if type(tag) is not str or tag not in by_tag:
        raise WireCodecError(f"unknown {tag_key}: {tag!r}")
    cls, fields, expected_keys = by_tag[tag]
    if allowed is not None and cls not in allowed:
        raise WireCodecError(f"disallowed {tag_key}: {tag!r}")
    if data.keys() != expected_keys:
        raise WireCodecError(f"{tag}: exact field set mismatch")
    kwargs = {n: _conv(data[n], k, a, n, False) for n, k, a in fields}
    try:
        return _validate(cls, cls(**kwargs))
    except (TypeError, ValueError) as exc:
        raise WireCodecError(str(exc)) from exc


def encode_payload(value: WirePayload) -> bytes:
    """将受支持的协议载荷编码为紧凑 UTF-8 JSON 字节串。"""
    return _dump(_enc_rec(value, "type", _PAYLOAD_BY_TYPE))


def decode_payload(raw: bytes | bytearray | memoryview | str) -> WirePayload:
    """将紧凑 UTF-8 JSON 载荷解码并严格校验为对应的不可变协议数据类实例。"""
    return _dec_rec(_load(raw), "type", _PAYLOAD_BY_TAG)


def encode_envelope(envelope: WireEnvelope) -> bytes:
    """将五种会话信封之一编码为紧凑 UTF-8 JSON 字节串。"""
    return _dump(_enc_rec(envelope, "envelope", _ENVELOPE_BY_TYPE))


def decode_envelope(raw: bytes | bytearray | memoryview | str) -> WireEnvelope:
    """将紧凑 UTF-8 JSON 会话信封解码并严格校验为对应的不可变信封实例。"""
    return _dec_rec(_load(raw), "envelope", _ENVELOPE_BY_TAG)
