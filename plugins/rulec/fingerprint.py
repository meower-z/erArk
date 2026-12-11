"""确定性函数字节码与闭包单元 SHA-256 指纹及运行时热替换守卫。"""

from collections.abc import Callable, Mapping, Sequence
import hashlib
import os
import struct
import sys
from types import CellType, CodeType

from plugins.rulec.ir import FuncFingerprint, YieldReason


def _feed_bytes(h: "hashlib._Hash", tag: bytes, data: bytes) -> None:
    """按带标签与长度前缀的格式向哈希器写入字节串。"""
    h.update(tag)
    h.update(struct.pack("<I", len(data)))
    h.update(data)


def _feed_str(h: "hashlib._Hash", text: str) -> None:
    """以 UTF-8 编码向哈希器写入字符串。"""
    _feed_bytes(h, b"s", text.encode("utf-8"))


def _feed_const(
    h: "hashlib._Hash", value: object, seen: set[int] | None = None
) -> None:
    """以跨进程确定性编码向哈希器写入常量或闭包捕获值。"""
    visited = set() if seen is None else seen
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
        _feed_seq(h, b"T", value, visited)
    elif type(value) is list:
        _feed_seq(h, b"L", value, visited)
    elif isinstance(value, (frozenset, set)):
        tag = b"S" if isinstance(value, frozenset) else b"U"
        _feed_unordered(h, tag, value, visited)
    elif isinstance(value, Mapping):
        _feed_mapping(h, value, visited)
    elif isinstance(value, CodeType):
        h.update(b"C")
        _feed_code(h, value, visited)
    else:
        fn_code = getattr(value, "__code__", None)
        if isinstance(fn_code, CodeType):
            oid = id(value)
            if oid in visited:
                h.update(b"CYC")
                return
            visited.add(oid)
            h.update(b"FN")
            _feed_code(h, fn_code, visited)
            fn_clos = getattr(value, "__closure__", None)
            _feed_closure(
                h, fn_clos if isinstance(fn_clos, tuple) else None, visited
            )
            visited.discard(oid)
        else:
            _feed_str(h, f"{type(value).__qualname__}:{value!r}")


def _feed_seq(
    h: "hashlib._Hash", tag: bytes, items: Sequence[object], seen: set[int]
) -> None:
    """向哈希器写入有序序列，带循环引用保护。"""
    oid = id(items)
    if oid in seen:
        h.update(b"CYC")
        return
    seen.add(oid)
    h.update(tag)
    h.update(struct.pack("<I", len(items)))
    for item in items:
        _feed_const(h, item, seen)
    seen.discard(oid)


def _feed_unordered(
    h: "hashlib._Hash",
    tag: bytes,
    items: set[object] | frozenset[object],
    seen: set[int],
) -> None:
    """按元素独立摘要排序后写入无序集合，消除哈希种子影响。"""
    oid = id(items)
    if oid in seen:
        h.update(b"CYC")
        return
    seen.add(oid)
    h.update(tag)
    encoded: list[bytes] = []
    for item in items:
        sub = hashlib.sha256()
        _feed_const(sub, item, seen)
        encoded.append(sub.digest())
    encoded.sort()
    h.update(struct.pack("<I", len(encoded)))
    for digest in encoded:
        h.update(digest)
    seen.discard(oid)


def _feed_mapping(
    h: "hashlib._Hash", mapping: Mapping[object, object], seen: set[int]
) -> None:
    """按键值摘要排序后写入映射，确保与插入顺序无关。"""
    oid = id(mapping)
    if oid in seen:
        h.update(b"CYC")
        return
    seen.add(oid)
    h.update(b"M")
    pairs: list[tuple[bytes, bytes]] = []
    for k, v in mapping.items():
        hk = hashlib.sha256()
        _feed_const(hk, k, seen)
        hv = hashlib.sha256()
        _feed_const(hv, v, seen)
        pairs.append((hk.digest(), hv.digest()))
    pairs.sort()
    h.update(struct.pack("<I", len(pairs)))
    for kd, vd in pairs:
        h.update(kd)
        h.update(vd)
    seen.discard(oid)


def _feed_closure(
    h: "hashlib._Hash",
    closure: tuple[CellType, ...] | None,
    seen: set[int],
) -> None:
    """将函数闭包单元内容按顺序写入哈希器。"""
    if closure is None:
        h.update(b"CL0")
        return
    h.update(b"CL1")
    h.update(struct.pack("<I", len(closure)))
    for cell in closure:
        try:
            val = cell.cell_contents
        except ValueError:
            h.update(b"E")
        else:
            h.update(b"V")
            _feed_const(h, val, seen)


def _feed_code(
    h: "hashlib._Hash", code: CodeType, seen: set[int] | None = None
) -> None:
    """将 Python CodeType 的字节码、参数签名、名称表与常量表写入哈希器。"""
    visited = set() if seen is None else seen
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
        _feed_const(h, const, visited)


def code_sha256(
    code: CodeType,
    *,
    layout_hash: int = 0,
    config_hash: int = 0,
    closure: tuple[CellType, ...] | None = None,
) -> bytes:
    """计算代码对象与可选闭包单元的规范 32 字节 SHA-256 摘要。"""
    h = hashlib.sha256()
    mask = 0xFFFFFFFFFFFFFFFF
    h.update(struct.pack("<QQ", layout_hash & mask, config_hash & mask))
    visited: set[int] = set()
    _feed_code(h, code, visited)
    _feed_closure(h, closure, visited)
    return h.digest()


def fingerprint_function(
    func: Callable[..., object],
    *,
    fn_id: int = 0,
    layout_hash: int = 0,
    config_hash: int = 0,
    registry_key: str = "",
) -> FuncFingerprint:
    """为 Python 函数构造包含代码与闭包捕获内容的确定性指纹。"""
    code = getattr(func, "__code__", None)
    if not isinstance(code, CodeType):
        raise TypeError(f"expected Python function with __code__, got {func!r}")
    closure = getattr(func, "__closure__", None)
    digest = code_sha256(
        code,
        layout_hash=layout_hash,
        config_hash=config_hash,
        closure=closure if isinstance(closure, tuple) else None,
    )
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
    """判断环境变量 ERARK_KEYED_RANDOM 是否严格等于 '1'。"""
    env = os.environ if environ is None else environ
    return env.get("ERARK_KEYED_RANDOM") == "1"


def _resolve_live_callable(fp: FuncFingerprint) -> object:
    """按模块名与属性名解析当前运行时的活跃函数对象。"""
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
    """若运行时函数代码或闭包内容与编译指纹不一致则返回 MOD_PATCHED。"""
    target: object = (
        live_fn if live_fn is not None else _resolve_live_callable(fp)
    )
    code = getattr(target, "__code__", None)
    if not isinstance(code, CodeType):
        return YieldReason.MOD_PATCHED
    closure = getattr(target, "__closure__", None)
    live_digest = code_sha256(
        code,
        layout_hash=layout_hash,
        config_hash=config_hash,
        closure=closure if isinstance(closure, tuple) else None,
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
    """检查函数热替换位掩码与键控随机环境开关，返回退化原因列表。"""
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
