"""Versioned little-endian binary (rulebook.bin) codec with JSON re-exports."""

import hashlib
import struct

from plugins.rulec._codec_json import (
    decode_program_json,
    encode_program_json,
)
from plugins.rulec.ir import (
    ABI_VERSION,
    ConstPool,
    DepClass,
    FuncFingerprint,
    FuncIR,
    Instr,
    MAGIC,
    ProgramArtifact,
    PyEscapeSpec,
    ReadSet,
    SinkSpec,
    TargetSpec,
    TierSpec,
    ValType,
)

__all__ = [
    "CodecError",
    "decode_program",
    "decode_program_json",
    "encode_program",
    "encode_program_json",
]

_HDR = struct.Struct("<4sIIIQQ11I")
_U8 = struct.Struct("<B")
_U32 = struct.Struct("<I")
_I64 = struct.Struct("<q")
_U64 = struct.Struct("<Q")
_F64 = struct.Struct("<d")


class CodecError(ValueError):
    """Raised when binary or JSON program decoding encounters invalid data."""


class _Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def u8(self, v: int) -> None:
        self.buf.extend(_U8.pack(v))

    def u32(self, v: int) -> None:
        self.buf.extend(_U32.pack(v))

    def i64(self, v: int) -> None:
        self.buf.extend(_I64.pack(v))

    def u64(self, v: int) -> None:
        self.buf.extend(_U64.pack(v))

    def f64(self, v: float) -> None:
        self.buf.extend(_F64.pack(v))

    def text(self, s: str) -> None:
        raw = s.encode("utf-8")
        self.u32(len(raw))
        self.buf.extend(raw)

    def u32_seq(self, items: tuple[int, ...] | frozenset[int]) -> None:
        ordered = sorted(items) if isinstance(items, frozenset) else list(items)
        self.u32(len(ordered))
        for item in ordered:
            self.u32(item)

    def read_set(self, rs: ReadSet) -> None:
        flags = (
            (1 if rs.clock_min else 0)
            | (2 if rs.clock_hour else 0)
            | (4 if rs.clock_day else 0)
            | (8 if rs.reads_room else 0)
            | (16 if rs.uses_rng else 0)
            | (32 if rs.has_untracked_escape else 0)
            | (64 if rs.scans_roster else 0)
        )
        self.u8(flags)
        self.u32_seq(rs.self_cols)
        self.u32_seq(rs.global_cols)
        self.u32_seq(rs.player_cols)
        self.u32_seq(rs.ref_cols)
        self.u32_seq(rs.room_cols)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise CodecError("unexpected EOF while decoding rulebook")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return int(_U8.unpack(self.take(1))[0])

    def u32(self) -> int:
        return int(_U32.unpack(self.take(4))[0])

    def i64(self) -> int:
        return int(_I64.unpack(self.take(8))[0])

    def u64(self) -> int:
        return int(_U64.unpack(self.take(8))[0])

    def f64(self) -> float:
        return float(_F64.unpack(self.take(8))[0])

    def text(self) -> str:
        return self.take(self.u32()).decode("utf-8")

    def u32_tuple(self) -> tuple[int, ...]:
        return tuple(self.u32() for _ in range(self.u32()))

    def read_set(self) -> ReadSet:
        flags = self.u8()
        return ReadSet(
            self_cols=frozenset(self.u32_tuple()),
            global_cols=frozenset(self.u32_tuple()),
            player_cols=frozenset(self.u32_tuple()),
            ref_cols=frozenset(self.u32_tuple()),
            room_cols=frozenset(self.u32_tuple()),
            clock_min=bool(flags & 1),
            clock_hour=bool(flags & 2),
            clock_day=bool(flags & 4),
            reads_room=bool(flags & 8),
            uses_rng=bool(flags & 16),
            has_untracked_escape=bool(flags & 32),
            scans_roster=bool(flags & 64),
        )


def encode_program(program: ProgramArtifact) -> bytes:
    """Serialize a ProgramArtifact to versioned little-endian binary."""
    w = _Writer()
    cp = program.const_pool
    mask64 = 0xFFFFFFFFFFFFFFFF
    w.buf.extend(
        _HDR.pack(
            MAGIC,
            program.abi_version,
            program.num_scale,
            0,
            program.layout_hash & mask64,
            program.config_hash & mask64,
            len(cp.ints),
            len(cp.floats),
            len(cp.symbols),
            len(cp.int_sets),
            len(cp.const_tables),
            len(program.functions),
            len(program.tiers),
            len(program.py_escapes),
            len(program.sinks),
            len(program.fingerprints),
            len(program.premise_fn_ids),
        )
    )
    for iv in cp.ints:
        w.i64(iv)
    for fv in cp.floats:
        w.f64(fv)
    for sym in cp.symbols:
        w.text(sym)
    for seq in (*cp.int_sets, *cp.const_tables):
        w.u32(len(seq))
        for item in seq:
            w.i64(item)
    for fn in program.functions:
        w.u32(fn.fn_id)
        w.text(fn.name)
        w.u8(fn.arg_count)
        w.u8(fn.reg_count)
        w.u8(int(fn.return_type))
        w.u8(int(fn.dep_class))
        w.u8(1 if fn.is_cold else 0)
        w.text(fn.blocker)
        w.u32(fn.static_op_cost)
        w.read_set(fn.read_set)
        w.u32_seq(fn.callees)
        w.u32_seq(fn.py_escapes)
        w.u32(len(fn.instructions))
        for ins in fn.instructions:
            w.buf.extend(ins.to_bytes())
    for tier in program.tiers:
        w.u32(tier.tier_index)
        w.u8(1 if tier.first_only else 0)
        w.i64(tier.threshold)
        w.u32(len(tier.targets))
        for tgt in tier.targets:
            w.u32(tgt.target_id)
            w.u32(tgt.state_machine_id)
            for word in tgt.req_mask:
                w.u64(word)
            w.u32_seq(tgt.premise_ids)
    for esc in program.py_escapes:
        w.u32(esc.py_fn_id)
        w.text(esc.qualname)
        w.u8(1 if esc.read_only else 0)
        w.u8(0 if esc.read_set is None else 1)
        if esc.read_set is not None:
            w.read_set(esc.read_set)
    for sink in program.sinks:
        w.u32(sink.sink_id)
        w.text(sink.name)
        w.u8(sink.arg_count)
    for fp in program.fingerprints:
        if len(fp.code_sha256) != 32:
            raise CodecError("code_sha256 must be 32 bytes")
        w.u32(fp.fn_id)
        w.text(fp.module_name)
        w.text(fp.attr_name)
        w.text(fp.registry_key)
        w.buf.extend(fp.code_sha256)
    for pid in program.premise_fn_ids:
        w.u32(pid)
    w.buf.extend(hashlib.sha256(w.buf).digest())
    return bytes(w.buf)


def decode_program(data: bytes) -> ProgramArtifact:
    """Deserialize and verify a versioned binary rulebook artifact."""
    if len(data) < _HDR.size + 32:
        raise CodecError("rulebook binary too short")
    body = data[:-32]
    if hashlib.sha256(body).digest() != data[-32:]:
        raise CodecError("rulebook checksum mismatch")
    r = _Reader(body)
    hdr = _HDR.unpack(r.take(_HDR.size))
    magic, abi_ver, num_scale, _flags, layout_hash, config_hash = hdr[:6]
    if magic != MAGIC:
        raise CodecError(f"invalid magic {magic!r}")
    if abi_ver != ABI_VERSION:
        raise CodecError(f"unsupported abi_version {abi_ver}")
    (
        n_ints,
        n_floats,
        n_syms,
        n_sets,
        n_tbls,
        n_funcs,
        n_tiers,
        n_esc,
        n_sinks,
        n_fps,
        n_prems,
    ) = hdr[6:]
    cp = ConstPool(
        ints=tuple(r.i64() for _ in range(n_ints)),
        floats=tuple(r.f64() for _ in range(n_floats)),
        symbols=tuple(r.text() for _ in range(n_syms)),
        int_sets=tuple(
            tuple(r.i64() for _ in range(r.u32())) for _ in range(n_sets)
        ),
        const_tables=tuple(
            tuple(r.i64() for _ in range(r.u32())) for _ in range(n_tbls)
        ),
    )
    funcs = tuple(
        FuncIR(
            fn_id=r.u32(),
            name=r.text(),
            arg_count=r.u8(),
            reg_count=r.u8(),
            return_type=ValType(r.u8()),
            dep_class=DepClass(r.u8()),
            is_cold=bool(r.u8()),
            blocker=r.text(),
            static_op_cost=r.u32(),
            read_set=r.read_set(),
            callees=r.u32_tuple(),
            py_escapes=r.u32_tuple(),
            instructions=tuple(
                Instr.from_bytes(r.take(8)) for _ in range(r.u32())
            ),
        )
        for _ in range(n_funcs)
    )
    tiers = tuple(
        TierSpec(
            tier_index=r.u32(),
            first_only=bool(r.u8()),
            threshold=r.i64(),
            targets=tuple(
                TargetSpec(
                    target_id=r.u32(),
                    state_machine_id=r.u32(),
                    req_mask=(r.u64(), r.u64(), r.u64(), r.u64()),
                    premise_ids=r.u32_tuple(),
                )
                for _ in range(r.u32())
            ),
        )
        for _ in range(n_tiers)
    )
    py_escs = tuple(
        PyEscapeSpec(
            py_fn_id=r.u32(),
            qualname=r.text(),
            read_only=bool(r.u8()),
            read_set=r.read_set() if bool(r.u8()) else None,
        )
        for _ in range(n_esc)
    )
    sinks = tuple(SinkSpec(r.u32(), r.text(), r.u8()) for _ in range(n_sinks))
    fps = tuple(
        FuncFingerprint(r.u32(), r.text(), r.text(), r.text(), r.take(32))
        for _ in range(n_fps)
    )
    premise_fn_ids = tuple(r.u32() for _ in range(n_prems))
    if r.pos != len(body):
        raise CodecError("trailing bytes in rulebook binary")
    return ProgramArtifact(
        abi_version=abi_ver,
        layout_hash=layout_hash,
        config_hash=config_hash,
        num_scale=num_scale,
        const_pool=cp,
        functions=funcs,
        tiers=tiers,
        py_escapes=py_escs,
        sinks=sinks,
        fingerprints=fps,
        premise_fn_ids=premise_fn_ids,
    )
