"""Unit and reference-VM execution tests for plugins.rulec compiler."""

from collections.abc import Callable
import math
import operator as _op
import struct
from typing import Any, cast

from plugins.rulec import (
    AccessorKind,
    AccessorPattern,
    CmpOp,
    ColumnMeta,
    CompileBlockerError,
    CompileEnv,
    NUM_SCALE,
    Opcode,
    ProgramArtifact,
    SchemaSnapshot,
    compile_bundle,
)
from tests.fast.base import FastTestCase

metrics = tags = state = switches = clk = tbl = py = out = cast(Any, None)


def _f2i(v: float) -> int:
    return int(struct.unpack("<q", struct.pack("<d", v))[0])


def _i2f(b: int) -> float:
    return float(struct.unpack("<d", struct.pack("<q", b))[0])


def _cmp(op: CmpOp, a: int, b: int) -> int:
    return int((a == b, a != b, a < b, a <= b, a > b, a >= b)[int(op)])


_IBIN: dict[Opcode, Callable[[int, int], int]] = {
    Opcode.IADD: _op.add,
    Opcode.ISUB: _op.sub,
    Opcode.IMUL: _op.mul,
    Opcode.IFLOORDIV: _op.floordiv,
    Opcode.IMOD: _op.mod,
    Opcode.IEQ: lambda x, y: int(x == y),
    Opcode.ILT: lambda x, y: int(x < y),
    Opcode.ILE: lambda x, y: int(x <= y),
    Opcode.IGT: lambda x, y: int(x > y),
    Opcode.IGE: lambda x, y: int(x >= y),
    Opcode.FX_ADD: _op.add,
    Opcode.FX_DIV: lambda x, y: (x * NUM_SCALE) // y,
}
_IUN: dict[Opcode, Callable[[int], int]] = {
    Opcode.MOV: lambda x: x,
    Opcode.INEG: _op.neg,
    Opcode.INOT: lambda x: int(x == 0),
    Opcode.IBOOL: lambda x: int(x != 0),
    Opcode.FX_FROM_INT: lambda x: x * NUM_SCALE,
    Opcode.FX_FLOOR: lambda x: x // NUM_SCALE,
    Opcode.FX_TO_F64: lambda x: _f2i(x / NUM_SCALE),
    Opcode.I2F: lambda x: _f2i(float(x)),
    Opcode.F2I_TRUNC: lambda x: int(_i2f(x)),
    Opcode.LD_HOUR: lambda x: (x // 60) % 24,
}
_FBIN: dict[Opcode, Callable[[float, float], int]] = {
    Opcode.FADD: lambda x, y: _f2i(x + y),
    Opcode.FSUB: lambda x, y: _f2i(x - y),
    Opcode.FMUL: lambda x, y: _f2i(x * y),
    Opcode.FDIV: lambda x, y: _f2i(x / y),
    Opcode.FMAX: lambda x, y: _f2i(y if y > x else x),
    Opcode.FLT: lambda x, y: int(x < y),
    Opcode.FLE: lambda x, y: int(x <= y),
    Opcode.FGT: lambda x, y: int(x > y),
    Opcode.FGE: lambda x, y: int(x >= y),
    Opcode.FEQ: lambda x, y: int(x == y),
}


def _exec_vm(
    art: ProgramArtifact,
    fn_id: int,
    args: list[int],
    *,
    char_cells: dict[tuple[int, int], int] | None = None,
    global_cells: dict[int, int] | None = None,
    clock: int = 0,
    py_handlers: dict[int, Callable[..., int]] | None = None,
    outbox: list[tuple[int, tuple[int, ...]]] | None = None,
    row_to_cid: dict[int, int] | None = None,
    cid_to_row: dict[int, int] | None = None,
) -> int:
    """Reference interpreter verifying emitted register-VM bytecode semantics."""
    fn = art.functions[fn_id]
    regs = [0] * max(fn.reg_count, len(args), 1)
    regs[: len(args)] = args
    cc, gc, py_map = char_cells or {}, global_cells or {}, py_handlers or {}
    r2c, c2r = row_to_cid or {}, cid_to_row or {}
    box = outbox if outbox is not None else []
    cp, pc, code = art.const_pool, 0, fn.instructions
    while pc < len(code):
        ins = code[pc]
        op, d, a, b, imm = ins.op, ins.dst, ins.a, ins.b, ins.imm
        pc += 1
        if op in _IBIN:
            regs[d] = _IBIN[op](regs[a], regs[b])
        elif op in _IUN:
            regs[d] = _IUN[op](regs[a])
        elif op in _FBIN:
            regs[d] = _FBIN[op](_i2f(regs[a]), _i2f(regs[b]))
        elif op is Opcode.LDI:
            regs[d] = imm
        elif op is Opcode.LDC:
            regs[d] = cp.ints[imm]
        elif op is Opcode.LDF64:
            regs[d] = _f2i(cp.floats[imm])
        elif op is Opcode.FX_CMP_INT:
            regs[d] = _cmp(CmpOp(imm), regs[a], regs[b] * NUM_SCALE)
        elif op is Opcode.FX_CMP_FX:
            regs[d] = _cmp(CmpOp(imm), regs[a], regs[b])
        elif op is Opcode.JMP or (op is Opcode.JZ and regs[a] == 0):
            pc += imm
        elif op is Opcode.JNZ and regs[a] != 0:
            pc += imm
        elif op is Opcode.IN_CONST_SET:
            regs[d] = int(regs[a] in cp.int_sets[imm])
        elif op is Opcode.CALL_RULE:
            sub = [regs[a + i] for i in range(b)]
            regs[d] = _exec_vm(
                art,
                imm,
                sub,
                char_cells=cc,
                global_cells=gc,
                clock=clock,
                py_handlers=py_map,
                outbox=box,
                row_to_cid=r2c,
                cid_to_row=c2r,
            )
        elif op is Opcode.RET:
            return regs[a]
        elif op is Opcode.LD_CHAR:
            regs[d] = cc.get((regs[a], imm), 0)
        elif op is Opcode.LD_GLOBAL:
            regs[d] = gc.get(imm, 0)
        elif op is Opcode.LD_ROW_OF_CID:
            regs[d] = c2r.get(regs[a], regs[a])
        elif op is Opcode.LD_CID_OF_ROW:
            regs[d] = r2c.get(regs[a], regs[a])
        elif op is Opcode.LD_CLOCK:
            regs[d] = clock
        elif op is Opcode.LD_CONST_TBL:
            regs[d] = cp.const_tables[imm][regs[a]]
        elif op is Opcode.CALLPY:
            regs[d] = py_map[imm](*(regs[a + i] for i in range(b)))
        elif op is Opcode.EMIT:
            box.append((imm, tuple(regs[a + i] for i in range(b))))
    return 0


def _make_env() -> CompileEnv:
    cm = ColumnMeta
    snap = SchemaSnapshot.from_columns(
        char_cols=(
            cm(
                0,
                "character",
                "metrics",
                "hp",
                "num",
                100 * NUM_SCALE,
                NUM_SCALE,
            ),
            cm(
                1,
                "character",
                "metrics",
                "hp_max",
                "num",
                100 * NUM_SCALE,
                NUM_SCALE,
            ),
            cm(2, "character", "tags", "busy", "bool", False),
            cm(3, "character", "tags", "level", "int", 1),
            cm(4, "character", "state", "kind", "enum", "idle"),
        ),
        global_cols=(cm(0, "global", "switches", "paused", "bool", False),),
    )
    env = CompileEnv(schema=snap)
    ap, ak = AccessorPattern, AccessorKind
    for pat in (
        ap("metrics.of", ak.CHAR_STRUCT, table="metrics"),
        ap("tags.get", ak.CHAR_COL, table="tags", field_arg_index=1),
        ap("state.kind", ak.CHAR_COL, table="state", field="kind"),
        ap(
            "switches.paused",
            ak.GLOBAL_COL,
            table="switches",
            field="paused",
            row_arg_index=None,
        ),
        ap("clk.hour", ak.CLOCK, clock_op="hour"),
        ap("tbl.bonus", ak.CONST_TABLE, const_table_id=0),
    ):
        env.bind_accessor(pat)
    env.bind_const_table(0, (10, 20, 35, 50))
    return env


class RulecCompilerTest(FastTestCase):
    """Compiler lowering and execution tests for plugins.rulec."""

    def test_i64_floor_div_mod_loops_and_sets(self) -> None:
        """Verify Python floor-div/mod, range loop, and const set lowering."""
        env, allowed = _make_env(), frozenset((2, 4, 6))

        def calc(row: int, x: int) -> int:
            q = x // 3
            r = x % 3
            total = 0
            for i in range(1, 6):
                if i == 3:
                    continue
                if i == 5:
                    break
                total += i
            hit = 100 if (total in allowed and q in range(-5, 5)) else 0
            return q * 10 + r + total + hit

        prog = compile_bundle({"calc": calc}, env, strict=True)
        ops = {ins.op for ins in prog.function("calc").instructions}
        self.assertTrue(
            {Opcode.IFLOORDIV, Opcode.IMOD, Opcode.IN_CONST_SET}.issubset(ops)
        )
        for v in (-7, 7):
            got = _exec_vm(prog.artifact, 0, [0, v])
            self.assertEqual(got, (v // 3) * 10 + (v % 3) + 7)

    def test_fixed_point_num_mixed_with_int_and_float(self) -> None:
        """Verify pre-scaled NUM SCALE=10_000 int semantics mixed with float."""
        env = _make_env()

        def low_hp(row: int) -> int:
            cur = metrics.of(row)["hp"]
            cap = metrics.of(row)["hp_max"]
            boosted = cur + 5 * NUM_SCALE
            if boosted >= 50 * NUM_SCALE and (cur / cap) < 0.6:
                return (cur // NUM_SCALE) + math.floor(boosted // NUM_SCALE)
            return 0

        prog = compile_bundle({"low_hp": low_hp}, env, strict=True)
        ops = {ins.op for ins in prog.function("low_hp").instructions}
        need = {
            Opcode.LD_CHAR,
            Opcode.IADD,
            Opcode.IGE,
            Opcode.I2F,
            Opcode.FDIV,
            Opcode.FLT,
            Opcode.IFLOORDIV,
        }
        self.assertTrue(need.issubset(ops))
        self.assertNotIn(Opcode.FX_CMP_INT, ops)
        self.assertNotIn(Opcode.FX_FROM_INT, ops)
        low = {(1, 0): 48 * NUM_SCALE, (1, 1): 100 * NUM_SCALE}
        high = {(1, 0): 70 * NUM_SCALE, (1, 1): 100 * NUM_SCALE}
        self.assertEqual(_exec_vm(prog.artifact, 0, [1], char_cells=low), 101)
        self.assertEqual(_exec_vm(prog.artifact, 0, [1], char_cells=high), 0)

    def test_float_desugaring_neg_abs_min_ne(self) -> None:
        """Verify float neg, abs, min, !=, and truthy lower to erark_vm ops."""
        env = _make_env()

        def fops(row: int, a: int, b: int) -> int:
            fa = float(a) / 2.0
            fb = float(b) / 2.0
            neg = -fa
            mag = abs(neg)
            lo = min(fa, fb)
            hi = max(fa, fb)
            diff = 1 if fa != fb else 0
            nz = 10 if neg else 0
            return int((mag + lo + hi) * 10.0) + diff + nz

        prog = compile_bundle({"fops": fops}, env, strict=True)
        ops = {ins.op for ins in prog.function("fops").instructions}
        need = {Opcode.FSUB, Opcode.FMAX, Opcode.FLT, Opcode.FEQ, Opcode.INOT}
        self.assertTrue(need.issubset(ops))
        for a, b in ((-6, 4), (4, -6), (0, 0), (5, 5)):
            fa, fb = a / 2.0, b / 2.0
            exp = (
                int((abs(-fa) + min(fa, fb) + max(fa, fb)) * 10.0)
                + int(fa != fb)
                + (10 if (-fa) else 0)
            )
            self.assertEqual(_exec_vm(prog.artifact, 0, [0, a, b]), exp)

    def test_short_circuit_and_or_and_chained_compares(self) -> None:
        """Verify short-circuit bool ops and single-eval chained compares."""
        env, calls = _make_env(), []
        probe_id = env.bind_py_escape("py.probe", "tests.probe")

        def check_sc(row: int, x: int) -> int:
            a = (x > 0) and py.probe(x)
            b = (x < 0) or py.probe(x + 1)
            c = 1 <= py.probe(x + 2) < 10
            return a + b + c

        prog = compile_bundle({"check_sc": check_sc}, env, strict=True)

        def probe_impl(v: int) -> int:
            calls.append(v)
            return v

        handlers = {probe_id: probe_impl}
        r1 = _exec_vm(prog.artifact, 0, [0, -2], py_handlers=handlers)
        self.assertEqual((calls, r1), ([0], 1))
        calls.clear()
        r2 = _exec_vm(prog.artifact, 0, [0, 3], py_handlers=handlers)
        self.assertEqual((calls, r2), ([3, 4, 5], 8))

    def test_const_tuple_unrolling_and_const_dict_dispatch(self) -> None:
        """Verify constant-tuple loop unrolling specializes dict rule calls."""
        env = _make_env()

        def g1(row: int) -> int:
            return 1 if not tags.get(row, "busy") else 0

        def g2(row: int) -> int:
            return 1 if tags.get(row, "level") >= 3 else 0

        def g3(row: int) -> int:
            return 1 if not switches.paused() else 0

        handlers = {1: g1, 2: g2, 3: g3}

        def combo(row: int) -> int:
            for k in (1, 2, 3):
                if not handlers[k](row):
                    return 0
            return 1

        rules = {"g1": g1, "g2": g2, "g3": g3, "combo": combo}
        prog = compile_bundle(rules, env, strict=True)
        cfn = prog.function("combo")
        imms = [i.imm for i in cfn.instructions if i.op is Opcode.CALL_RULE]
        self.assertEqual(imms, [0, 1, 2])
        ok = {(1, 2): 0, (1, 3): 5}
        art = prog.artifact
        self.assertEqual(
            _exec_vm(art, 3, [1], char_cells=ok, global_cells={0: 0}), 1
        )
        self.assertEqual(
            _exec_vm(art, 3, [1], char_cells=ok, global_cells={0: 1}), 0
        )

    def test_accessors_emit_callpy_and_enum(self) -> None:
        """Verify enum interning, clock/table accessors, CALLPY, and EMIT."""
        env = _make_env()
        esc_id = env.bind_py_escape("py.extra", "tests.extra")
        sink_id = env.bind_sink("out.log", "notice", 2)

        def rule_io(row: int) -> int:
            if state.kind(row) == "ready":
                bonus = tbl.bonus(2) + clk.hour() + py.extra(row)
                out.log(row, bonus)
                return bonus
            return 0

        prog = compile_bundle({"rule_io": rule_io}, env, strict=True)
        sym_code = prog.artifact.const_pool.symbols.index("ready") + 1
        outbox: list[tuple[int, tuple[int, ...]]] = []
        res = _exec_vm(
            prog.artifact,
            0,
            [1],
            char_cells={(1, 4): sym_code},
            clock=9 * 60 + 30,
            py_handlers={esc_id: lambda r: r + 100},
            outbox=outbox,
        )
        self.assertEqual((res, outbox), (145, [(sink_id, (1, 145))]))

    def test_blockers_on_unsupported_constructs(self) -> None:
        """Verify structured blocker diagnostics for try, while, and lambda."""
        env = _make_env()
        env.bind_py_escape("py.mut", "tests.mut", read_only=False)

        def bad_try(row: int) -> int:
            try:
                return 1
            except Exception:
                return 0

        def bad_while(row: int) -> int:
            x = 0
            while x < 3:
                x += 1
            return x

        def bad_lambda(row: int) -> int:
            return (lambda v: v + 1)(row)

        def bad_escape(row: int) -> int:
            return py.mut(row)

        cases = (
            ("bad_try", bad_try, "UNSUPPORTED_STMT"),
            ("bad_while", bad_while, "UNSUPPORTED_STMT"),
            ("bad_lambda", bad_lambda, "UNSUPPORTED_EXPR"),
            ("bad_escape", bad_escape, "UNSAFE_PY_ESCAPE"),
        )
        for name, fn, code in cases:
            with self.assertRaises(CompileBlockerError) as ctx:
                compile_bundle({name: fn}, env, strict=True)
            self.assertIn(code, {d.code for d in ctx.exception.diagnostics})
        prog = compile_bundle(
            {"bad_try": bad_try, "bad_while": bad_while}, env, strict=False
        )
        self.assertTrue(prog.function("bad_try").is_cold)
        self.assertIn("bad_try", prog.blockers)
