"""Deterministic __code__ SHA-256 fingerprinting and runtime patch guards."""

from collections.abc import Callable, Mapping, Sequence
import hashlib
import os
import struct
import sys
from types import CodeType

from plugins.rulec.ir import FuncFingerprint, YieldReason

_TRUTHY_ENV: frozenset[str] = frozenset(("1", "true", "yes", "on"))


def _feed_bytes(h: "hashlib._Hash", tag: bytes, data: bytes) -> None:
    h.update(tag)
    h.update(struct.pack("<I", len(data)))
    h.update(data)


def _feed_str(h: "hashlib._Hash", text: str) -> None:
    _feed_bytes(h, b"s", text.encode("utf-8"))


def _feed_const(h: "hashlib._Hash", value: object) -> None:
    if value is None:
        h.update(b"N")
    elif type(value) is bool:
        h.update(b"B1" if value else b"B0")
    elif type(value) is int:
        _feed_bytes(h, b"I", str(value).encode("ascii"))
    elif type(value) is float:
        h.update(b"F")
        h.update(struct.pack("<d", value))
    elif type(value) is str:
        _feed_str(h, value)
    elif type(value) is bytes:
        _feed_bytes(h, b"Y", value)
    elif type(value) is tuple:
        h.update(b"T")
        h.update(struct.pack("<I", len(value)))
        for item in value:
            _feed_const(h, item)
    elif type(value) is frozenset:
        h.update(b"S")
        encoded: list[bytes] = []
        for item in value:
            sub = hashlib.sha256()
            _feed_const(sub, item)
            encoded.append(sub.digest())
        encoded.sort()
        h.update(struct.pack("<I", len(encoded)))
        for digest in encoded:
            h.update(digest)
    elif isinstance(value, CodeType):
        h.update(b"C")
        _feed_code(h, value)
    else:
        _feed_str(h, f"{type(value).__qualname__}:{value!r}")


def _feed_code(h: "hashlib._Hash", code: CodeType) -> None:
    _feed_bytes(h, b"code", code.co_code)
    h.update(
        struct.pack(
            "<III",
            code.co_argcount,
            code.co_posonlyargcount,
            code.co_kwonlyargcount,
        )
    )
    for label, names in (
        (b"nm", code.co_names),
        (b"vn", code.co_varnames),
        (b"fv", code.co_freevars),
        (b"cv", code.co_cellvars),
    ):
        h.update(label)
        h.update(struct.pack("<I", len(names)))
        for name in names:
            _feed_str(h, name)
    h.update(b"co")
    h.update(struct.pack("<I", len(code.co_consts)))
    for const in code.co_consts:
        _feed_const(h, const)


def code_sha256(
    code: CodeType,
    *,
    layout_hash: int = 0,
    config_hash: int = 0,
) -> bytes:
    """Compute canonical 32-byte SHA-256 digest of a Python CodeType."""
    h = hashlib.sha256()
    mask = 0xFFFFFFFFFFFFFFFF
    h.update(struct.pack("<QQ", layout_hash & mask, config_hash & mask))
    _feed_code(h, code)
    return h.digest()


def fingerprint_function(
    func: Callable[..., object],
    *,
    fn_id: int = 0,
    layout_hash: int = 0,
    config_hash: int = 0,
    registry_key: str = "",
) -> FuncFingerprint:
    """Build a deterministic FuncFingerprint from a Python function."""
    code = getattr(func, "__code__", None)
    if not isinstance(code, CodeType):
        raise TypeError(f"expected Python function with __code__, got {func!r}")
    digest = code_sha256(code, layout_hash=layout_hash, config_hash=config_hash)
    return FuncFingerprint(
        fn_id=fn_id,
        module_name=str(getattr(func, "__module__", "")),
        attr_name=str(getattr(func, "__name__", "")),
        registry_key=registry_key,
        code_sha256=digest,
    )


def is_keyed_random_active(
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True when ERARK_KEYED_RANDOM is enabled in the environment."""
    env = os.environ if environ is None else environ
    raw = env.get("ERARK_KEYED_RANDOM", "")
    return raw.strip().lower() in _TRUTHY_ENV


def _resolve_live_callable(fp: FuncFingerprint) -> object:
    mod = sys.modules.get(fp.module_name)
    if mod is None or not fp.attr_name:
        return None
    return getattr(mod, fp.attr_name, None)


def check_function_live(
    fp: FuncFingerprint,
    live_fn: Callable[..., object] | None = None,
    *,
    layout_hash: int = 0,
    config_hash: int = 0,
) -> YieldReason | None:
    """Return MOD_PATCHED if live callable differs from compiled fingerprint."""
    target: object = (
        live_fn if live_fn is not None else _resolve_live_callable(fp)
    )
    code = getattr(target, "__code__", None)
    if not isinstance(code, CodeType):
        return YieldReason.MOD_PATCHED
    live_digest = code_sha256(
        code, layout_hash=layout_hash, config_hash=config_hash
    )
    if live_digest != fp.code_sha256:
        return YieldReason.MOD_PATCHED
    return None


def check_program_guards(
    fingerprints: Sequence[FuncFingerprint],
    *,
    live_callables: Mapping[int, Callable[..., object]] | None = None,
    environ: Mapping[str, str] | None = None,
    layout_hash: int = 0,
    config_hash: int = 0,
) -> tuple[int, tuple[YieldReason, ...]]:
    """Evaluate monkeypatch overrides and ERARK_KEYED_RANDOM guard flags."""
    override_mask = 0
    reasons: list[YieldReason] = []
    live_map = live_callables or {}
    patched = False
    for fp in fingerprints:
        live_fn = live_map.get(fp.fn_id)
        reason = check_function_live(
            fp, live_fn, layout_hash=layout_hash, config_hash=config_hash
        )
        if reason is YieldReason.MOD_PATCHED:
            override_mask |= 1 << fp.fn_id
            patched = True
    if patched:
        reasons.append(YieldReason.MOD_PATCHED)
    if is_keyed_random_active(environ):
        reasons.append(YieldReason.KEYED_RANDOM_ACTIVE)
    return override_mask, tuple(reasons)
