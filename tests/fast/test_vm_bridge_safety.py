"""
PyO3 World VM 桥接安全性与原子回滚回归测试
==========================================
覆盖 #1638（共享 NativeMt19937Random.gauss_next 在 VM 回滚下同步恢复）、
#1640（可写 PyBuffer 成对内存区间重叠拒绝）与 #1642（flush_journal_logs 遇
BufferError 时原子回滚写入并保持增量快照一致）。
"""

from __future__ import annotations

import random
import struct
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import Any

from Script.Kernel import _native, schema
from Script.Kernel import rng as krng
from Script.Kernel.world import World
from tests.fast.base import FastTestCase

_LDI, _RET = 0x01, 0x4D
_ST_C, _ST_G, _RNG_F = 0x68, 0x69, 0x78
_CALLPY, _EMIT = 0x80, 0x81

type _FnBody = tuple[str, int, int, int, Sequence[int]]
_Z = (0, 0, 0, 0)


def _ins(op: int, d: int = 0, a: int = 0, b: int = 0, imm: int = 0) -> int:
    lo = (op & 255) | ((d & 255) << 8) | ((a & 255) << 16) | ((b & 255) << 24)
    return lo | ((imm & 0xFFFFFFFF) << 32)


def _seq(*ops: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(_ins(*x) for x in ops)


def _vec(out: bytearray, fmt: str, vals: Sequence[Any]) -> None:
    out.extend(struct.pack(f"<I{len(vals)}{fmt}", len(vals), *vals))


def _build_prog(w: World, fn_bodies: Sequence[_FnBody]) -> bytes:
    cd = (0,) * len(w.layout.character.columns)
    gd = (0,) * len(w.layout.global_.columns)
    code: list[int] = []
    fns: list[tuple[int, bytes, int, int, int, int, int]] = []
    for fid, (name, argc, regc, dep, body) in enumerate(fn_bodies):
        fns.append((fid, name.encode(), argc, regc, dep, len(code), len(body)))
        code.extend(body)
    out = bytearray(
        b"ERAR" + struct.pack("<IIQ4q", 1, 1, w._layout_hash, 60, 24, 7, 0)
    )
    for vals in (cd, gd, ()):
        _vec(out, "q", vals)
    _vec(out, "d", ())
    out.extend(struct.pack("<II", 0, 0))
    _vec(out, "Q", code)
    out.extend(struct.pack("<I", len(fns)))
    for fid, raw, argc, regc, dep, off, clen in fns:
        out.extend(struct.pack("<II", fid, len(raw)) + raw)
        out.extend(struct.pack("<BBBBIII", argc, regc, dep, 0, off, clen, 0))
    out.extend(struct.pack("<IIII", 0, 0, 0, 0))
    out.extend(struct.pack("<III4QI", 0, 0, 0, *_Z, 0))
    out.extend(b"".join(struct.pack("<4Q", *_Z) for _ in range(5)))
    out.extend(
        struct.pack("<I4QBIBBIBqqq", 0, *_Z, 0, 0, 0, 0, 0, 0, 0, 60, 1440)
    )
    return bytes(out)


def _safety_schema(*, with_structs: bool = True) -> schema.Schema:
    reg = schema.Schema()
    reg.declare_scalar("c.int", "character", schema.Int(7))
    reg.declare_scalar("g.flag", "global", schema.Int(3))
    if with_structs:
        reg.declare_struct(
            "c.st", "character", {"x": schema.Int(0)}, sparse=True
        )
        reg.declare_struct("g.st", "global", {"y": schema.Int(0)}, sparse=True)
    return reg


def _proxy_world(w: World, **overrides: Any) -> Any:
    def _exp(*, writable: bool = False) -> Any:
        e = w.vm_buffer_export(writable=writable)
        vals = {k: getattr(e, k) for k in e.__dataclass_fields__} | overrides
        vals["release"] = e.release
        return type("E", (), vals)()

    return type(
        "P",
        (),
        {
            "vm_buffer_export": staticmethod(_exp),
            "_char_store": w._char_store,
            "_global_store": w._global_store,
        },
    )()


class VmBridgeSafetyTest(FastTestCase):
    """回归验证 #1638、#1640、#1642 的 VM 桥接安全性与原子回滚契约"""

    def _native_mod(self) -> ModuleType:
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_shared_rng_gauss_next_restored_on_vm_rollback(self) -> None:
        """回归 #1638：CALLPY 写入或清空 gauss_next 后触发 VM 回滚，原生与 Python 同步复原"""
        mod = self._native_mod()
        w = World(_safety_schema())
        r0 = w.add_character("1")
        body = _seq((_CALLPY, 1, 0, 1, 0), (_RET, 0, 1))
        prog = mod.VmProgram.from_bytes(
            _build_prog(w, (("callpy", 1, 2, 4, body),))
        )

        nat = krng.NativeMt19937Random(42)
        ref = random.Random(42)
        eng = mod.VmEngine(prog, rng=nat.native)

        def cb_gauss_then_fail(_row: int) -> int:
            nat.gauss(0.0, 1.0)
            self.assertIsNotNone(nat.gauss_next)
            self.assertEqual(nat.gauss_next, nat.native.gauss_next)
            raise RuntimeError("abort_after_gauss")

        with self.assertRaisesRegex(RuntimeError, "abort_after_gauss"):
            eng.exec_func(w, 0, [r0], host_callbacks={0: cb_gauss_then_fail})
        self.assertIsNone(nat.gauss_next)
        self.assertIsNone(nat.native.gauss_next)
        self.assertEqual(nat.getstate(), ref.getstate())
        self.assertEqual(nat.gauss(0.0, 1.0), ref.gauss(0.0, 1.0))

        cached = ref.getstate()[2]
        self.assertIsNotNone(cached)
        self.assertEqual(nat.gauss_next, cached)

        def cb_seed_then_fail(_row: int) -> int:
            nat.seed(999)
            self.assertIsNone(nat.gauss_next)
            raise RuntimeError("abort_after_seed")

        with self.assertRaisesRegex(RuntimeError, "abort_after_seed"):
            eng.exec_func(w, 0, [r0], host_callbacks={0: cb_seed_then_fail})
        self.assertEqual(nat.gauss_next, cached)
        self.assertEqual(nat.native.gauss_next, cached)
        self.assertEqual(nat.getstate(), ref.getstate())

        def cb_consume_gauss_then_fail(_row: int) -> int:
            nat.gauss(0.0, 1.0)
            self.assertIsNone(nat.gauss_next)
            raise RuntimeError("abort_after_consume")

        with self.assertRaisesRegex(RuntimeError, "abort_after_consume"):
            eng.exec_func(
                w, 0, [r0], host_callbacks={0: cb_consume_gauss_then_fail}
            )
        self.assertEqual(nat.gauss_next, cached)
        self.assertEqual(nat.gauss(0.0, 1.0), ref.gauss(0.0, 1.0))

    def test_writable_overlapping_buffers_rejected_with_buffer_error(
        self,
    ) -> None:
        """回归 #1640：可写借用拒绝相同或部分重叠的 PyBuffer，零长缓冲与只读模式正常放行"""
        mod = self._native_mod()
        w = World(_safety_schema(with_structs=True))
        r0 = w.add_character("1")
        si = w.layout.character.column_index[("c.int", None)]
        fn_ro = ("noop", 1, 2, 0, _seq((_LDI, 1, 0, 0, 1), (_RET, 0, 1)))
        fn_wr = (
            "wr",
            2,
            2,
            4,
            _seq((_ST_C, 0, 0, 1, si), (_RET, 0, 1)),
        )
        eng = mod.VmEngine(
            mod.VmProgram.from_bytes(_build_prog(w, (fn_ro, fn_wr)))
        )

        cell_slots = max(
            w.capacity * w._char_store.stride, w._global_store.stride
        )
        same_i64 = memoryview(bytearray(cell_slots * 8)).cast("q")
        shared_u8 = memoryview(bytearray(16))
        slice_a = shared_u8[0:10]
        slice_b = shared_u8[4:12]
        cross_base = memoryview(bytearray(64))
        cross_i64 = cross_base.cast("q")
        cross_u8 = cross_base[8:16]
        ro_alias = same_i64.toreadonly()
        ro_global = ro_alias[: w._global_store.stride]
        try:
            cases: tuple[dict[str, Any], ...] = (
                {"char_cells": same_i64, "global_cells": same_i64},
                {"char_col_present": slice_a, "char_struct_present": slice_b},
                {"char_cells": cross_i64, "char_col_present": cross_u8},
                {"char_cells": same_i64, "rank": ro_alias},
            )
            for ov in cases:
                with w.lock_buffers():
                    with self.assertRaisesRegex(BufferError, "overlaps"):
                        eng.exec_func(
                            _proxy_world(w, **ov), 1, [r0, 5], writable=True
                        )
                self.assertEqual(w.read_only_depth, 0)
                self.assertEqual(w._buffer_lock_depth, 0)

            res = eng.exec_func(
                _proxy_world(w, char_cells=ro_alias, global_cells=ro_global),
                0,
                [r0],
                writable=False,
            )
            self.assertEqual(res[:2], ("Completed", 1))
        finally:
            for mv in (
                ro_global,
                ro_alias,
                cross_u8,
                cross_i64,
                cross_base,
                slice_b,
                slice_a,
                shared_u8,
                same_i64,
            ):
                mv.release()

        w_empty_st = World(_safety_schema(with_structs=False))
        r_e = w_empty_st.add_character("1")
        si_e = w_empty_st.layout.character.column_index[("c.int", None)]
        eng_e = mod.VmEngine(
            mod.VmProgram.from_bytes(
                _build_prog(
                    w_empty_st,
                    (
                        (
                            "wr",
                            2,
                            2,
                            4,
                            _seq((_ST_C, 0, 0, 1, si_e), (_RET, 0, 1)),
                        ),
                    ),
                )
            )
        )
        self.assertEqual(
            eng_e.exec_func(w_empty_st, 0, [r_e, 88], writable=True)[:2],
            ("Completed", 88),
        )
        self.assertEqual(w_empty_st.get_col(r_e, si_e), 88)

    def test_flush_journal_buffer_error_rolls_back_and_keeps_snapshot_exact(
        self,
    ) -> None:
        """回归 #1642：flush_journal_logs 遇 BufferError 时原子回滚全部写入且增量快照不丢脏行"""
        mod = self._native_mod()
        w = World(_safety_schema(with_structs=True))
        r0 = w.add_character("10")
        ci = w.layout.character.column_index
        gi = w.layout.global_.column_index
        si, sx = ci[("c.int", None)], ci[("c.st", "x")]
        gf = gi[("g.flag", None)]
        w.set_col(r0, si, 42)
        w.set_global_col(gf, 99)
        w.journal.clear()

        wb = _seq(
            (_ST_C, 0, 0, 1, si),
            (_ST_G, 0, 1, 0, gf),
            (_ST_C, 0, 0, 1, sx),
            (_RNG_F, 2),
            (_EMIT, 0, 0, 2, 7),
            (_RET, 0, 1),
        )
        wb_cp = _seq(
            (_ST_C, 0, 0, 1, si),
            (_CALLPY, 2, 0, 1, 0),
            (_RET, 0, 1),
        )
        nat = krng.NativeMt19937Random(321)
        eng = mod.VmEngine(
            mod.VmProgram.from_bytes(
                _build_prog(w, (("wb", 2, 3, 4, wb), ("wb_cp", 2, 3, 4, wb_cp)))
            ),
            rng=nat.native,
        )

        snap0 = w.incremental_snapshot(None, 0)
        ep0 = w.bump_epoch()
        rng_before = nat.getstate()

        mv_feed = w.journal.raw_feed
        try:
            with self.assertRaises(BufferError):
                eng.exec_func(w, 0, [r0, 555], writable=True)
            self.assertEqual(w.get_col(r0, si), 42)
            self.assertEqual(w.get_global_col(gf), 99)
            self.assertFalse(w.has_table("10", "c.st"))
            self.assertEqual(eng.drain_outbox(), [])
            self.assertEqual(nat.getstate(), rng_before)
            self.assertEqual(w.journal.pending_feed_count, 0)
            self.assertEqual(w.incremental_snapshot(snap0, ep0), snap0)
            self.assertEqual(w.snapshot(), snap0)
        finally:
            mv_feed.release()

        with w.speculate():
            mv_scalar = memoryview(w.journal._scalar)
            try:
                with self.assertRaises(BufferError):
                    eng.exec_func(w, 0, [r0, 666], writable=True)
                self.assertEqual(w.get_col(r0, si), 42)
                self.assertEqual(w.get_global_col(gf), 99)
                self.assertFalse(w.has_table("10", "c.st"))
                self.assertEqual(w.journal.pending_feed_count, 0)
                self.assertEqual(w.journal.scalar_record_count, 0)
            finally:
                mv_scalar.release()

        stashed: list[memoryview] = []

        def grab_feed(_row: int) -> int:
            stashed.append(w.journal.raw_feed)
            return 0

        try:
            with self.assertRaises(BufferError):
                eng.exec_func(
                    w,
                    1,
                    [r0, 888],
                    host_callbacks={0: grab_feed},
                    writable=True,
                )
            self.assertEqual(w.get_col(r0, si), 42)
            self.assertEqual(w.incremental_snapshot(snap0, ep0), snap0)
        finally:
            for mv in stashed:
                mv.release()

        rev_before = w.table_revisions(("c.int", "c.st", "g.flag"))
        self.assertEqual(
            eng.exec_func(w, 0, [r0, 777], writable=True)[:2],
            ("Completed", 777),
        )
        rev_after = w.table_revisions(("c.int", "c.st", "g.flag"))
        self.assertGreater(rev_after[0], rev_before[0])
        self.assertGreater(rev_after[1], rev_before[1])
        self.assertGreater(rev_after[2], rev_before[2])
        snap1 = w.incremental_snapshot(snap0, ep0)
        c_st = snap1.characters["10"].data["c.st"]
        assert isinstance(c_st, Mapping)
        self.assertEqual(snap1.characters["10"].data["c.int"], 777)
        self.assertEqual(snap1.data["g.flag"], 777)
        self.assertEqual(c_st["x"], 777)
        self.assertEqual(snap1, w.snapshot())
