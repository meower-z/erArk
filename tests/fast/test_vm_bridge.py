"""
PyO3 零拷贝 World VM 桥接与不变量 I7/I12 快速层单元测试
======================================================
验证 VmProgram 二进制编解码、VmEngine 零拷贝读取真实 World 列、
不变量 I7（CALLPY 释放 PyBuffer 与非法扩容抛 BufferError）、不变量 I12
（CALLPY 写 World 抛 ReadOnlyViolationError 并恢复 _read_only_depth）、
与 NativeMt19937Random 共享 MT19937 状态流及 4 类记忆化失效。
"""

from __future__ import annotations

import os
import random
import struct
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Kernel import _native, schema
from Script.Kernel import rng as krng
from Script.Kernel.world import ReadOnlyViolationError, World
from tests.fast.base import FastTestCase

_LDI, _LDF64, _IADD, _I2F, _RET = 0x01, 0x04, 0x10, 0x42, 0x4D
_LD_C, _LD_G, _ROW_OF, _CID_OF, _CLK = 0x58, 0x59, 0x5A, 0x5B, 0x5C
_ST_C, _ST_G, _RNG_F, _RNG_B, _RNG_I = 0x68, 0x69, 0x78, 0x79, 0x7A
_CALLPY, _EMIT, _NO_FN = 0x80, 0x81, 0xFFFFFFFF

type _Mask = tuple[int, int, int, int]
type _FnBody = tuple[str, int, int, int, Sequence[int]]
_Z: _Mask = (0, 0, 0, 0)
_MK = ("g_all", "c_min", "c_hr", "c_day", "r_dep")


def _ins(op: int, d: int = 0, a: int = 0, b: int = 0, imm: int = 0) -> int:
    lo = (op & 255) | ((d & 255) << 8) | ((a & 255) << 16) | ((b & 255) << 24)
    return lo | ((imm & 0xFFFFFFFF) << 32)


def _seq(*ops: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(_ins(*x) for x in ops)


def _mask(*bits: int) -> _Mask:
    w = [0, 0, 0, 0]
    for bit in bits:
        w[bit >> 6] |= 1 << (bit & 63)
    return (w[0], w[1], w[2], w[3])


def _vec(out: bytearray, fmt: str, vals: Sequence[Any]) -> None:
    out.extend(struct.pack(f"<I{len(vals)}{fmt}", len(vals), *vals))


def _mvec(out: bytearray, items: Sequence[_Mask]) -> None:
    out.extend(struct.pack("<I", len(items)))
    out.extend(b"".join(struct.pack("<4Q", *m) for m in items))


def _ret1(name: str, argc: int, dep: int, op: int, imm: int = 0) -> _FnBody:
    return (name, argc, 2, dep, _seq((op, 1, 0, 0, imm), (_RET, 0, 1)))


def _pcol(name: str, op: int, dep: int, slot: int) -> _FnBody:
    ins = _seq((op, 1, 0, 0, slot), (_I2F, 2, 1), (_RET, 0, 2))
    return (name, 1, 3, dep, ins)


def _col(w: World, key: str) -> int:
    return w.layout.character.column_index[(key, None)]


def _build_prog(
    w: World | None = None,
    *,
    lh: int = 0,
    cd: Sequence[int] | None = None,
    gd: Sequence[int] | None = None,
    f64s: Sequence[float] = (),
    fn_bodies: Sequence[_FnBody] = (),
    prems: Sequence[tuple[int, int, int, int]] = (),
    targets: Sequence[tuple[int, int, int, _Mask, Sequence[int]]] = (),
    tiers: Sequence[tuple[int, Sequence[int], float]] = (),
    memo: dict[str, Any] | None = None,
) -> bytes:
    if w is not None:
        lh = w._layout_hash
        cd = (0,) * len(w.layout.character.columns) if cd is None else cd
        gd = (0,) * len(w.layout.global_.columns) if gd is None else gd
    code, fns = [], []
    for fid, (name, argc, regc, dep, body) in enumerate(fn_bodies):
        fns.append((fid, name.encode(), argc, regc, dep, len(code), len(body)))
        code.extend(body)
    out = bytearray(b"ERAR" + struct.pack("<IIQ4q", 1, 1, lh, 60, 24, 7, 0))
    for v in (cd or (), gd or (), ()):
        _vec(out, "q", v)
    _vec(out, "d", f64s)
    out.extend(struct.pack("<II", 0, 0))
    _vec(out, "Q", code)
    out.extend(struct.pack("<I", len(fns)))
    for fid, raw, argc, regc, dep, off, clen in fns:
        out.extend(struct.pack("<II", fid, len(raw)) + raw)
        out.extend(struct.pack("<BBBBIII", argc, regc, dep, 0, off, clen, 0))
    out.extend(struct.pack("<I", len(prems)))
    out.extend(b"".join(struct.pack("<IIIB", *p) for p in prems))
    out.extend(struct.pack("<I", len(targets)))
    for tid, oid, rank, rmask, pids in targets:
        out.extend(struct.pack("<IqI4Q", tid, oid, rank, *rmask))
        _vec(out, "I", pids)
        out.extend(struct.pack("<dd", 1.0, 0.0))
    out.extend(struct.pack("<I", len(tiers)))
    for tr_id, tidxs, thr in tiers:
        out.extend(struct.pack("<I", tr_id))
        _vec(out, "I", tidxs)
        out.extend(struct.pack("<d", thr))
    m = memo or {}
    out.extend(struct.pack("<I", m.get("n", 0)))
    for k in ("c_self", "c_pl", "c_ref"):
        _mvec(out, m.get(k, ()))
    out.extend(struct.pack("<4Q", *m.get("all_ref", _Z)))
    _mvec(out, m.get("g_col", ()))
    out.extend(b"".join(struct.pack("<4Q", *m.get(k, _Z)) for k in _MK))
    _vec(out, "I", m.get("r_watch", ()))
    ts, rs, pk = m.get("t_slot"), m.get("r_slot"), m.get("p_key")
    t1 = (*m.get("act", _Z), int(ts is not None), ts or 0, 0)
    t2 = (int(rs is not None), rs or 0, int(pk is not None), pk or 0)
    out.extend(struct.pack("<4QBIBBIBqqq", *t1, *t2, 60, 1440))
    return bytes(out)


def _vm_schema() -> schema.Schema:
    reg, ch = schema.Schema(), "character"
    for k, d in (("c.int", 7), ("c.target", -1), ("c.room", 0), ("c.rflag", 0)):
        reg.declare_scalar(k, ch, schema.Int(d))
    reg.declare_scalar("c.num", ch, schema.Num(10))
    reg.declare_scalar("c.bool", ch, schema.Bool(False))
    en = schema.Enum("idle", table=("idle", "busy"))
    vc = schema.Vec(schema.ColumnKind.INT, 4, (1, 2))
    reg.declare_scalar("c.enum", ch, en)
    reg.declare_scalar("c.vec", ch, vc)
    reg.declare_struct("c.st", ch, {"x": schema.Int(0)}, sparse=True)
    reg.declare_scalar("g.flag", "global", schema.Int(3))
    reg.declare_struct("g.st", "global", {"y": schema.Int(0)}, sparse=True)
    return reg


class VmBridgeTest(FastTestCase):
    """验证 PyO3 零拷贝 World VM 桥接、不变量 I7/I12、共享 RNG 与 4 类记忆化失效"""

    def _native_mod(self) -> ModuleType:
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_program_roundtrip_and_disabled_exports(self) -> None:
        """校验 VmProgram 二进制往返、非法字节拦截及禁用原生时导出 None"""
        with mock.patch.dict(
            os.environ,
            {_native.DISABLE_RUST_ENV: "1", _native.REQUIRE_RUST_ENV: "0"},
        ):
            self.assertIsNone(_native.VmProgram)
            self.assertIsNone(_native.VmEngine)
        mod = self._native_mod()
        raw = _build_prog(
            lh=0x1122334455667788, fn_bodies=(_ret1("c42", 0, 1, _LDI, 42),)
        )
        p = mod.VmProgram.from_bytes(raw)
        hdr = (p.layout_hash, p.format_version, p.abi_version)
        cnt = (p.num_functions, p.num_premises, p.num_targets, p.num_tiers)
        self.assertEqual((hdr, cnt), ((0x1122334455667788, 1, 1), (1, 0, 0, 0)))
        self.assertEqual((p.to_bytes(), "VmProgram(" in repr(p)), (raw, True))
        for bad in (b"NOPE", raw[:-4]):
            with self.assertRaises(ValueError):
                mod.VmProgram.from_bytes(bad)

    def test_zero_copy_world_reads_spills_and_writable_rollback(self) -> None:
        """校验真实 World 零拷贝读取、缺省回退、溢出让出与可写执行事务回滚"""
        mod = self._native_mod()
        w = World(_vm_schema(), clock=135)
        r0, r1 = w.add_character("10"), w.add_character("20")
        si, sn, sb = _col(w, "c.int"), _col(w, "c.num"), _col(w, "c.bool")
        se, sv = _col(w, "c.enum"), _col(w, "c.vec")
        gf = w.layout.global_.column_index[("g.flag", None)]
        for r, s, v in ((r0, si, 42), (r0, sn, 25000), (r0, sb, True)):
            w.set_col(r, s, v)
        w.set_col(r0, se, "busy")
        w.set_col(r1, sv, (9, 8))
        w.set_global_col(gf, 99)
        cd = [0] * len(w.layout.character.columns)
        cd[si] = 7
        gd = [3 if i == gf else 0 for i in range(len(w.layout.global_.columns))]
        rg0 = _seq((_LD_G, 1, 0, 0, gf), (_CLK, 2), (_IADD, 3, 1, 2))
        rg = (*rg0, _ins(_RET, 0, 3))
        wb0 = _seq((_ST_C, 0, 0, 1, si), (_ST_G, 0, 1, 0, gf))
        wb = (*wb0, _ins(_EMIT, 0, 0, 2, 7), _ins(_RET, 0, 1))
        fns = (
            _ret1("ri", 1, 1, _LD_C, si),
            _ret1("rn", 1, 1, _LD_C, sn),
            _ret1("rb", 1, 1, _LD_C, sb),
            _ret1("re", 1, 1, _LD_C, se),
            ("rg", 0, 4, 0, rg),
            _ret1("rv", 1, 1, _LD_C, sv),
            ("wb", 2, 2, 4, wb),
        )
        raw = _build_prog(w, cd=cd, gd=gd, fn_bodies=fns)
        eng, eq = mod.VmEngine(mod.VmProgram.from_bytes(raw)), self.assertEqual
        c_busy = w._interner.code_of("busy")
        for fid, args, exp in (
            (0, [r0], 42),
            (0, [r1], 7),
            (1, [r0], 25000),
            (2, [r0], 1),
            (3, [r0], c_busy),
            (4, [], 234),
        ):
            eq(eng.exec_func(w, fid, args)[:2], ("Completed", exp))
        eq(eng.exec_func(w, 5, [r1])[:2], ("DeoptSpill", 0))
        eq(eng.exec_func(w, 6, [r0, 555])[:2], ("DeoptTrap", 0))
        eq(eng.stats()["yield_counts"]["DeoptSpill"], 1)
        with w.speculate():
            res = eng.exec_func(w, 6, [r0, 555], writable=True)
            vals = (res[:2], w.get_col(r0, si), w.get_global_col(gf))
            eq(vals, (("Completed", 555), 555, 555))
            eq(eng.drain_outbox(), [(7, [r0, 555])])
        eq((w.get_col(r0, si), w.get_global_col(gf)), (42, 99))
        snap0, ep0 = w.incremental_snapshot(None, 0), w.bump_epoch()
        from Script.Kernel._world_boundary import Boundary

        w.journal.retain_undo = True
        before = Boundary(w)
        got_w = eng.exec_func(w, 6, [r0, 888], writable=True)[:2]
        eq(got_w, ("Completed", 888))
        snap1 = w.incremental_snapshot(snap0, ep0)
        got_s = (snap1.characters["10"].data["c.int"], snap1.data["g.flag"])
        eq(got_s, (888, 888))
        previous = before.freeze()
        eq(previous.characters["10"].data["c.int"], 42)
        eq(previous.data["g.flag"], 99)

    def test_invariant_i7_and_i12_callpy_buffers_and_readonly(self) -> None:
        """不变量 I7/I12：借用扩容抛 BufferError；CALLPY 释放缓冲、强制只读并恢复深度"""
        mod, w, eq = self._native_mod(), World(_vm_schema()), self.assertEqual
        r0, si = w.add_character("1"), _col(w, "c.int")
        w.set_col(r0, si, 17)
        with w.vm_buffer_export():
            with self.assertRaises(BufferError):
                w._char_store.cells.append(0)
            with self.assertRaises(ReadOnlyViolationError):
                w.set_col(r0, si, 99)
            with self.assertRaises(ReadOnlyViolationError), w.transaction():
                pass
        eq((w.get_col(r0, si), w.read_only_depth), (17, 0))
        b0 = _seq((_CALLPY, 1, 0, 1, 0), (_LD_C, 2, 0, 0, si))
        b1 = _seq((_IADD, 3, 1, 2), (_RET, 0, 3))
        raw = _build_prog(
            w,
            fn_bodies=(("cp", 1, 4, 4, (*b0, *b1)),),
            prems=((0, _NO_FN, 0, 4),),
            targets=((0, 101, 0, _Z, (0,)),),
            tiers=((0, (0,), 0.0),),
        )
        eng, seen = mod.VmEngine(mod.VmProgram.from_bytes(raw)), []

        def safe_cb(row: int) -> int:
            raw_v = w.get_col(row, si)
            assert isinstance(raw_v, int)
            seen.append((row, raw_v))
            return raw_v * 2

        ok = eng.exec_func(w, 0, [r0], host_callbacks={0: safe_cb})
        eq((ok[:2], seen), (("Completed", 51), [(r0, 17)]))
        w2, resized = World(_vm_schema()), []
        r_tmp = w2.add_character("1")

        def resize_cb(_row: int) -> int:
            w2._char_store.cells.append(0)
            resized.append(True)
            return 1

        res = eng.exec_func(w2, 0, [r_tmp], host_callbacks={0: resize_cb})
        got_r = (resized, res[:2], w2.read_only_depth)
        eq(got_r, ([True], ("DeoptTrap", 0), 0))
        cbs = {0: lambda row: (w.set_col(row, si, 999), 1.0)[1]}
        for fn in (
            lambda: eng.eval_premise(w, 0, r0, host_callbacks=cbs),
            lambda: eng.eval_scan_tier(w, 0, r0, host_callbacks=cbs),
        ):
            with self.assertRaises(ReadOnlyViolationError):
                fn()
            eq((w.read_only_depth, w.get_col(r0, si)), (0, 17))
        with w.read_only_guard():
            with self.assertRaises(ReadOnlyViolationError):
                eng.exec_func(w, 0, [r0], host_callbacks=cbs)
            eq(w.read_only_depth, 1)
        w.set_col(r0, si, 30)
        eq((w.read_only_depth, w.get_col(r0, si)), (0, 30))

        def _proxy(**ov: Any) -> Any:
            def _exp(*, writable: bool = False) -> Any:
                e = w.vm_buffer_export(writable=writable)
                vals = {k: getattr(e, k) for k in e.__dataclass_fields__} | ov
                vals["release"] = e.release
                return type("E", (), vals)()

            return type("P", (), {"vm_buffer_export": staticmethod(_exp)})()

        eq(eng.exec_func(_proxy(num_scale=1), 0, [r0])[:2], ("DeoptTrap", 0))
        bad_mv = memoryview(bytearray(17))[1:].cast("q")
        try:
            with self.assertRaises(BufferError):
                eng.exec_func(_proxy(char_cells=bad_mv), 0, [r0])
        finally:
            bad_mv.release()

    def test_shared_mt19937_state_between_vm_and_python_random(self) -> None:
        """校验 VmEngine RNG_* 与 NativeMt19937Random / random.* 共享同一 MT19937 状态"""
        mod = self._native_mod()
        w = World(_vm_schema())
        r0 = w.add_character("1")
        rb = _seq((_LDI, 1, 0, 0, 100), (_RNG_B, 2, 1), (_RET, 0, 2))
        ri0 = _seq((_LDI, 1, 0, 0, 10), (_LDI, 2, 0, 0, 20))
        ri = (*ri0, *_seq((_RNG_I, 3, 1, 2), (_RET, 0, 3)))
        mx0 = _seq((_RNG_F, 1), (_CALLPY, 2, 0, 1, 0))
        mx = (*mx0, *_seq((_RNG_F, 3), (_RET, 0, 3)))
        raw = _build_prog(
            w,
            f64s=(1.0, 3.0),
            fn_bodies=(
                _ret1("rf", 0, 4, _RNG_F),
                ("rb", 0, 3, 4, rb),
                ("ri", 0, 4, 4, ri),
                _ret1("w1", 1, 1, _LDF64, 0),
                _ret1("w3", 1, 1, _LDF64, 1),
                ("mix", 1, 4, 4, mx),
            ),
            prems=((0, 3, 0, 1), (1, 4, 0, 1), (2, _NO_FN, 0, 4)),
            targets=(
                (0, 10, 0, _mask(0), (0,)),
                (1, 20, 1, _mask(1), (1,)),
                (2, 30, 0, _Z, (2,)),
            ),
            tiers=((0, (0, 1), 0.0), (1, (2, 1), 0.0)),
        )
        nat, ref = krng.NativeMt19937Random(12345), random.Random(12345)
        eng = mod.VmEngine(mod.VmProgram.from_bytes(raw), rng=nat.native)
        with krng.native_rng_scope(nat, copy_state=False):
            for _ in range(30):
                bits = eng.exec_func(w, 0)[1]
                vm_f = struct.unpack("<d", struct.pack("<q", bits))[0]
                got_a = (vm_f, random.random(), eng.exec_func(w, 1)[1])
                exp_a = (ref.random(), ref.random(), ref.randrange(100))
                self.assertEqual(got_a, exp_a)
                got_b = (random.randint(1, 99), eng.exec_func(w, 2)[1])
                exp_b = (ref.randint(1, 99), ref.randint(10, 20))
                self.assertEqual(got_b, exp_b)
                _, picked = eng.eval_scan_tier(w, 0, r0)
                b_idx = ref.choices([0, 1], weights=[1.0, 3.0], k=1)[0]
                ref.randrange(1)
                self.assertEqual(picked, 10 if b_idx == 0 else 20)
            seen_cb: list[float] = []

            def cb_draw(_row: int) -> int:
                seen_cb.append(random.random())
                random.seed(999)
                return 1

            _, bits, _ = eng.exec_func(w, 5, [r0], {0: cb_draw})
            got_post = struct.unpack("<d", struct.pack("<q", bits))[0]
            ref.random()
            exp_cb = ref.random()
            ref.seed(999)
            got_m = (seen_cb, got_post, random.random())
            self.assertEqual(got_m, ([exp_cb], ref.random(), ref.random()))
            cbs = {0: lambda _r: 1.0 + 0.0 * random.random()}
            _, picked2 = eng.eval_scan_tier(w, 1, r0, cbs)
            ref.random()
            b2 = ref.choices([0, 1], weights=[1.0, 3.0], k=1)[0]
            ref.randrange(1)
            exp_p = (30 if b2 == 0 else 20, ref.random())
            self.assertEqual((picked2, random.random()), exp_p)

    def test_four_class_memo_invalidation_and_audit_mode(self) -> None:
        """校验真实 World.journal 驱动的 SELF/GLOBAL/PAIR/ROOM 记忆化失效与审计模式"""
        mod = self._native_mod()
        w = World(_vm_schema())
        r0, r1, r2 = (w.add_character(str(k)) for k in (1, 2, 3))
        si, stgt = _col(w, "c.int"), _col(w, "c.target")
        srm, srf = _col(w, "c.room"), _col(w, "c.rflag")
        gf = w.layout.global_.column_index[("g.flag", None)]
        for r, s, v in ((r0, si, 1), (r1, si, 2), (r0, stgt, 2), (r1, srf, 1)):
            w.set_col(r, s, v)
        for r, rm in ((r0, 100), (r1, 100), (r2, 200)):
            w.set_col(r, srm, rm)
        w.set_global_col(gf, 1)
        st, gs = len(w.layout.character.columns), len(w.layout.global_.columns)
        c_self, c_ref, g_m = [_Z] * st, [_Z] * st, [_Z] * gs
        c_self[si], c_ref[si], g_m[gf] = _mask(0), _mask(2), _mask(1)
        pp_head = _seq((_LD_C, 1, 0, 0, stgt), (_ROW_OF, 2, 1))
        pp_tail = _seq((_LD_C, 3, 2, 0, si), (_I2F, 4, 3), (_RET, 0, 4))
        m_cfg = {
            "n": 4,
            "c_self": c_self,
            "c_ref": c_ref,
            "all_ref": _mask(2),
            "g_col": g_m,
            "g_all": _mask(1),
            "r_dep": _mask(3),
            "r_watch": (srf,),
            "t_slot": stgt,
            "r_slot": srm,
        }
        fns = (
            _pcol("ps", _LD_C, 1, si),
            _pcol("pg", _LD_G, 0, gf),
            ("pp", 1, 5, 2, (*pp_head, *pp_tail)),
            _pcol("pr", _LD_C, 3, srf),
            _ret1("cid", 1, 1, _CID_OF),
        )
        ps = ((0, 0, 0, 1), (1, 1, 0, 0), (2, 2, 0, 2), (3, 3, 0, 3))
        tgts, trs = ((0, 77, 0, _mask(0), (0,)),), ((0, (0,), 0.0),)
        raw = _build_prog(
            w, fn_bodies=fns, prems=ps, targets=tgts, tiers=trs, memo=m_cfg
        )
        with mock.patch.dict(os.environ, {"ERARK_VM_AUDIT_MEMO": "1"}):
            eng = mod.VmEngine(mod.VmProgram.from_bytes(raw))
        self.assertTrue(eng.audit_memo)
        eq = self.assertEqual

        def chk(pid: int, row: int, exp: float, key: str) -> None:
            before = eng.stats()[key]
            eq(eng.eval_premise(w, pid, row), ("Completed", exp))
            eq(eng.stats()[key], before + 1)

        warm = ((0, r0, 1.0), (0, r1, 2.0), (1, r0, 1.0), (2, r0, 2.0))
        for pid, row, exp in (*warm, (3, r0, 0.0), (3, r2, 0.0)):
            chk(pid, row, exp, "memo_misses")
        steps = (
            (lambda: None, 0, r0, 1.0, "memo_hits"),
            (lambda: w.set_col(r0, si, 0), 0, r0, 0.0, "memo_misses"),
            (lambda: None, 0, r1, 2.0, "memo_hits"),
            (lambda: w.set_global_col(gf, 5), 1, r0, 5.0, "memo_misses"),
            (lambda: w.set_col(r1, si, 8), 2, r0, 8.0, "memo_misses"),
            (lambda: w.set_col(r1, srf, 9), 3, r0, 0.0, "memo_misses"),
            (lambda: None, 3, r2, 0.0, "memo_hits"),
        )
        for act, pid, row, exp, key in steps:
            act()
            chk(pid, row, exp, key)
        eq(eng.eval_scan_tier(w, 0, r0), ("Completed", -1))
        eng.invalidate_memo()
        chk(3, r2, 0.0, "memo_misses")
        eq(eng.exec_func(w, 4, [r0])[:2], ("Completed", 1))
        self.assertGreater(eng.stats()["known_false_skips"], 0)

    def test_world_identity_memo_isolation_and_non_rollback_flush(self) -> None:
        """校验跨 World 记忆化隔离、非回滚让出刷回与结构体写/raw 溢出处理"""
        mod, s = self._native_mod(), _vm_schema()
        w1, w2 = World(s), World(s)
        r1, r2 = w1.add_character("10"), w2.add_character("20")
        ci = w1.layout.character.column_index
        gi = w1.layout.global_.column_index
        si, sx, sy = ci[("c.int", None)], ci[("c.st", "x")], gi[("g.st", "y")]
        for ww, rr, vv in ((w1, r1, 11), (w2, r2, 99)):
            ww.set_col(rr, si, vv)
            ww.journal.clear()
        c_self = [_mask(0) if i == si else _Z for i in range(len(ci))]
        wc0 = _seq((_ST_C, 0, 0, 1, si), (_CALLPY, 2, 0, 1, 9))
        wb_st = _seq((_ST_C, 0, 0, 1, sx), (_ST_G, 0, 1, 0, sy), (_RET, 0, 1))
        fns = (
            _pcol("ps", _LD_C, 1, si),
            _ret1("rcid", 1, 1, _ROW_OF),
            ("wb_cold", 2, 3, 4, (*wc0, _ins(_RET, 0, 2))),
            ("wb_st", 2, 2, 4, wb_st),
        )
        m_cfg = {"n": 1, "c_self": c_self}
        raw = _build_prog(w1, fn_bodies=fns, prems=((0, 0, 0, 1),), memo=m_cfg)
        eng, eq = mod.VmEngine(mod.VmProgram.from_bytes(raw)), self.assertEqual

        def run_w(fid: int, val: int, cbs: Any = None) -> tuple[str, int]:
            return eng.exec_func(w1, fid, [r1, val], cbs, None, True)[:2]

        got_w1 = (eng.eval_premise(w1, 0, r1), eng.exec_func(w1, 1, [10])[:2])
        eq(got_w1, (("Completed", 11.0), ("Completed", r1)))
        got_w2 = (
            eng.eval_premise(w2, 0, r2),
            eng.exec_func(w2, 1, [10])[:2],
            eng.exec_func(w2, 1, [20])[:2],
        )
        eq(got_w2, (("Completed", 99.0), ("Completed", -1), ("Completed", r2)))
        with w1.speculate():
            got_c = (run_w(2, 777, {}), w1.get_col(r1, si))
            eq(got_c, (("ColdCallPy", 0), 777))
        eq(w1.get_col(r1, si), 11)
        with w1.speculate():
            eq(run_w(3, 55), ("Completed", 55))
            c_st, g_st = w1.get_table("10", "c.st"), w1.get_table(None, "g.st")
            assert isinstance(c_st, Mapping) and isinstance(g_st, Mapping)
            eq((c_st["x"], g_st["y"]), (55, 55))
        has_st = (w1.has_table("10", "c.st"), w1.has_table(None, "g.st"))
        eq(has_st, (False, False))
        w1.set_table("10", "c.st", "raw_tag")
        got_raw = (run_w(3, 66), w1.get_table("10", "c.st"))
        eq(got_raw, (("DeoptSpill", 0), "raw_tag"))
