"""规则编译器语义修复回归测试（写入转换、跨规则返回、引用来源与三元）。"""

from collections.abc import Callable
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
    DepClass,
    NUM_SCALE,
    Opcode,
    ProgramArtifact,
    SchemaSnapshot,
    ValType,
    compile_bundle,
)
from tests.fast.base import FastTestCase

metrics = tags = state = switches = links = writer = cast(Any, None)


def f2i(v: float) -> int:
    """将 Python 浮点数编码为有符号 64 位整数位模式。"""
    return int(struct.unpack("<q", struct.pack("<d", v))[0])


def i2f(b: int) -> float:
    """将 64 位整数寄存器位模式解码为 IEEE-754 浮点数。"""
    return float(struct.unpack("<d", struct.pack("<q", b))[0])


def _cmp(op: CmpOp, a: int, b: int) -> int:
    """按 CmpOp 谓词对两整数执行比较并返回 0/1。"""
    return int((a == b, a != b, a < b, a <= b, a > b, a >= b)[int(op)])


_IBIN: dict[Opcode, Callable[[int, int], int]] = {
    Opcode.IADD: _op.add,
    Opcode.ISUB: _op.sub,
    Opcode.IMUL: _op.mul,
    Opcode.IFLOORDIV: _op.floordiv,
    Opcode.IMOD: _op.mod,
    Opcode.IEQ: lambda x, y: int(x == y),
    Opcode.INE: lambda x, y: int(x != y),
    Opcode.ILT: lambda x, y: int(x < y),
    Opcode.ILE: lambda x, y: int(x <= y),
    Opcode.IGT: lambda x, y: int(x > y),
    Opcode.IGE: lambda x, y: int(x >= y),
    Opcode.FX_ADD: _op.add,
    Opcode.FX_SUB: _op.sub,
    Opcode.FX_MUL: lambda x, y: (x * y) // NUM_SCALE,
    Opcode.FX_DIV: lambda x, y: (x * NUM_SCALE) // y,
}
_IUN: dict[Opcode, Callable[[int], int]] = {
    Opcode.MOV: lambda x: x,
    Opcode.INEG: _op.neg,
    Opcode.IABS: abs,
    Opcode.INOT: lambda x: int(x == 0),
    Opcode.IBOOL: lambda x: int(x != 0),
    Opcode.FX_FROM_INT: lambda x: x * NUM_SCALE,
    Opcode.FX_FLOOR: lambda x: x // NUM_SCALE,
    Opcode.FX_TO_F64: lambda x: f2i(x / NUM_SCALE),
    Opcode.I2F: lambda x: f2i(float(x)),
    Opcode.F2I_TRUNC: lambda x: int(i2f(x)),
}
_FBIN: dict[Opcode, Callable[[float, float], int]] = {
    Opcode.FADD: lambda x, y: f2i(x + y),
    Opcode.FSUB: lambda x, y: f2i(x - y),
    Opcode.FMUL: lambda x, y: f2i(x * y),
    Opcode.FDIV: lambda x, y: f2i(x / y),
    Opcode.FMAX: lambda x, y: f2i(y if y > x else x),
    Opcode.FLT: lambda x, y: int(x < y),
    Opcode.FLE: lambda x, y: int(x <= y),
    Opcode.FGT: lambda x, y: int(x > y),
    Opcode.FGE: lambda x, y: int(x >= y),
    Opcode.FEQ: lambda x, y: int(x == y),
}


def run_vm(
    art: ProgramArtifact,
    fn_id: int,
    args: list[int],
    *,
    char_cells: dict[tuple[int, int], int] | None = None,
    global_cells: dict[int, int] | None = None,
    row_to_cid: dict[int, int] | None = None,
    cid_to_row: dict[int, int] | None = None,
) -> int:
    """用于回归测试的精简参考虚拟机解释器，支持读写、行键转换与跨规则调用。"""
    fn = art.functions[fn_id]
    regs = [0] * max(fn.reg_count, len(args), 1)
    regs[: len(args)] = args
    cc = char_cells if char_cells is not None else {}
    gc = global_cells if global_cells is not None else {}
    r2c = row_to_cid if row_to_cid is not None else {}
    c2r = cid_to_row if cid_to_row is not None else {}
    cal = art.calendar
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
            regs[d] = _FBIN[op](i2f(regs[a]), i2f(regs[b]))
        elif op is Opcode.LDI:
            regs[d] = imm
        elif op is Opcode.LDC:
            regs[d] = cp.ints[imm]
        elif op is Opcode.LDF64:
            regs[d] = f2i(cp.floats[imm])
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
            regs[d] = run_vm(
                art,
                imm,
                sub,
                char_cells=cc,
                global_cells=gc,
                row_to_cid=r2c,
                cid_to_row=c2r,
            )
        elif op is Opcode.RET:
            return regs[a]
        elif op is Opcode.LD_CHAR:
            default_val = (
                art.char_col_defaults[imm]
                if imm < len(art.char_col_defaults)
                else 0
            )
            regs[d] = cc.get((regs[a], imm), default_val)
        elif op is Opcode.LD_GLOBAL:
            default_val = (
                art.global_col_defaults[imm]
                if imm < len(art.global_col_defaults)
                else 0
            )
            regs[d] = gc.get(imm, default_val)
        elif op is Opcode.LD_ROW_OF_CID:
            regs[d] = c2r.get(regs[a], regs[a])
        elif op is Opcode.LD_CID_OF_ROW:
            regs[d] = r2c.get(regs[a], regs[a])
        elif op is Opcode.LD_HOUR:
            regs[d] = (regs[a] // cal.mins_per_hour) % cal.hours_per_day
        elif op is Opcode.LD_MIN:
            regs[d] = regs[a] % cal.mins_per_hour
        elif op is Opcode.LD_DOW:
            mpd = cal.mins_per_hour * cal.hours_per_day
            regs[d] = (regs[a] // mpd + cal.day_offset) % cal.days_per_week
        elif op is Opcode.ST_CHAR:
            cc[(regs[a], imm)] = regs[b]
        elif op is Opcode.ST_GLOBAL:
            gc[imm] = regs[a]
    raise AssertionError("fell off end of bytecode without RET")


def make_reg_env(*, target_is_row_index: bool = False) -> CompileEnv:
    """构造回归测试通用的领域无关表结构与访问器环境。"""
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
            cm(1, "character", "tags", "busy", "bool", False),
            cm(2, "character", "tags", "level", "int", 1),
            cm(3, "character", "state", "kind", "enum", "idle"),
            cm(4, "character", "links", "target", "int", -1),
            cm(5, "character", "links", "aux", "int", -1),
        ),
        global_cols=(
            cm(0, "global", "switches", "paused", "bool", False),
            cm(1, "global", "switches", "rate", "num", NUM_SCALE, NUM_SCALE),
        ),
    )
    env = CompileEnv(
        schema=snap,
        target_col_slot=4,
        target_col_is_row_index=target_is_row_index,
    )
    ap, ak = AccessorPattern, AccessorKind
    for pat in (
        ap("metrics.hp", ak.CHAR_COL, table="metrics", field="hp"),
        ap("tags.busy", ak.CHAR_COL, table="tags", field="busy"),
        ap("tags.level", ak.CHAR_COL, table="tags", field="level"),
        ap("state.kind", ak.CHAR_COL, table="state", field="kind"),
        ap(
            "links.target",
            ak.REF_ROW,
            table="links",
            field="target",
            is_target_ref=True,
        ),
        ap(
            "links.aux",
            ak.REF_ROW,
            table="links",
            field="aux",
            is_target_ref=False,
        ),
        ap(
            "writer.set_hp",
            ak.CHAR_WRITE,
            table="metrics",
            field="hp",
            row_arg_index=0,
            value_arg_index=1,
        ),
        ap(
            "writer.set_busy",
            ak.CHAR_WRITE,
            table="tags",
            field="busy",
            row_arg_index=0,
            value_arg_index=1,
        ),
        ap(
            "writer.set_level",
            ak.CHAR_WRITE,
            table="tags",
            field="level",
            row_arg_index=0,
            value_arg_index=1,
        ),
        ap(
            "writer.set_paused",
            ak.GLOBAL_WRITE,
            table="switches",
            field="paused",
            row_arg_index=None,
        ),
        ap(
            "writer.set_rate",
            ak.GLOBAL_WRITE,
            table="switches",
            field="rate",
            row_arg_index=None,
        ),
    ):
        env.bind_accessor(pat)
    return env


class RulecCoreRegressionTest(FastTestCase):
    """覆盖 I01、I03、I04、I05 的回归测试集。"""

    def test_i01_write_coercion_and_incompatible_rejection(self) -> None:
        """验证 CHAR_WRITE/GLOBAL_WRITE 写入前类型转换与非法类型拒绝。"""
        env = make_reg_env()

        def write_ok(row: int) -> int:
            writer.set_hp(row, 5 * NUM_SCALE)
            writer.set_busy(row, 7)
            writer.set_paused(0.5)
            writer.set_rate(3 * NUM_SCALE)
            return 1

        prog = compile_bundle({"write_ok": write_ok}, env, strict=True)
        cc: dict[tuple[int, int], int] = {}
        gc: dict[int, int] = {}
        run_vm(prog.artifact, 0, [2], char_cells=cc, global_cells=gc)
        self.assertEqual(cc[(2, 0)], 5 * NUM_SCALE)
        self.assertEqual(cc[(2, 1)], 1)
        self.assertEqual(gc[0], 1)
        self.assertEqual(gc[1], 3 * NUM_SCALE)

        def bad_f64_to_int(row: int) -> int:
            writer.set_level(row, 1.5)
            return 0

        def bad_f64_to_num(row: int) -> int:
            writer.set_hp(row, 1.5)
            return 0

        for name, fn in (
            ("bad_f64_to_int", bad_f64_to_int),
            ("bad_f64_to_num", bad_f64_to_num),
        ):
            with self.assertRaises(CompileBlockerError):
                compile_bundle({name: fn}, env, strict=True)

    def test_i03_callee_return_type_propagation_and_cycles(self) -> None:
        """验证被调规则 F64/NUM 返回类型按拓扑顺序传播，且循环调用报错。"""
        env = make_reg_env()

        def caller(row: int) -> int:
            return 1 if weight(row) > 0.5 else 0

        def weight(row: int) -> float:
            return 0.75 if tags.level(row) > 1 else 0.25

        def caller_num(row: int) -> int:
            return get_hp(row) + 2 * NUM_SCALE

        def get_hp(row: int) -> Any:
            return metrics.hp(row)

        prog = compile_bundle(
            {
                "caller": caller,
                "weight": weight,
                "caller_num": caller_num,
                "get_hp": get_hp,
            },
            env,
            strict=True,
        )
        self.assertEqual(prog.function("weight").return_type, ValType.F64)
        self.assertEqual(prog.function("get_hp").return_type, ValType.INT)
        art = prog.artifact
        self.assertEqual(run_vm(art, 0, [1], char_cells={(1, 2): 5}), 1)
        self.assertEqual(run_vm(art, 0, [1], char_cells={(1, 2): 0}), 0)
        self.assertEqual(
            run_vm(art, 2, [1], char_cells={(1, 0): 10 * NUM_SCALE}),
            12 * NUM_SCALE,
        )

        def cyc_a(row: int) -> int:
            return cyc_b(row)

        def cyc_b(row: int) -> int:
            return cyc_a(row)

        with self.assertRaises(CompileBlockerError) as ctx:
            compile_bundle({"cyc_a": cyc_a, "cyc_b": cyc_b}, env, strict=True)
        self.assertEqual(ctx.exception.diagnostics[0].code, "CYCLIC_RULE_CALL")
        soft = compile_bundle(
            {"cyc_a": cyc_a, "cyc_b": cyc_b}, env, strict=False
        )
        self.assertTrue(soft.function("cyc_a").is_cold)
        self.assertTrue(soft.function("cyc_b").is_cold)

    def test_i04_unify_all_return_paths(self) -> None:
        """验证早期 INT 返回与后续 F64/NUM 返回全部统一转换到目标类型。"""
        env = make_reg_env()

        def early_int_then_f64(row: int, x: int) -> float:
            if x > 0:
                return 1
            return 2.5

        def early_int_then_num(row: int, x: int) -> object:
            if x > 0:
                return 3 * NUM_SCALE
            return metrics.hp(row)

        prog = compile_bundle(
            {"f": early_int_then_f64, "n": early_int_then_num},
            env,
            strict=True,
        )
        self.assertEqual(prog.function("f").return_type, ValType.F64)
        self.assertEqual(prog.function("n").return_type, ValType.INT)
        art = prog.artifact
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 1])), 1.0)
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 0])), 2.5)
        self.assertEqual(run_vm(art, 1, [1, 1]), 3 * NUM_SCALE)
        self.assertEqual(
            run_vm(art, 1, [1, 0], char_cells={(1, 0): 42 * NUM_SCALE}),
            42 * NUM_SCALE,
        )

    def test_i05_ref_row_origin_and_row_index_mode(self) -> None:
        """验证 REF_ROW 仅对 SELF+target_ref 标 REF，行下标直存跳过转换。"""
        env = make_reg_env(target_is_row_index=False)

        def direct_ref(row: int) -> int:
            t = links.target(row)
            return tags.level(t)

        def chained_ref(row: int) -> int:
            t1 = links.target(row)
            t2 = links.target(t1)
            return tags.level(t2)

        def aux_ref(row: int) -> int:
            a = links.aux(row)
            return tags.level(a)

        prog = compile_bundle(
            {"direct": direct_ref, "chained": chained_ref, "aux": aux_ref},
            env,
            strict=True,
        )
        self.assertEqual(prog.function("direct").dep_class, DepClass.PAIR)
        self.assertEqual(
            prog.function("chained").dep_class, DepClass.UNCACHEABLE
        )
        self.assertTrue(prog.function("chained").read_set.scans_roster)
        self.assertEqual(prog.function("aux").dep_class, DepClass.UNCACHEABLE)
        self.assertIn(
            Opcode.LD_ROW_OF_CID,
            {i.op for i in prog.function("direct").instructions},
        )
        env_idx = make_reg_env(target_is_row_index=True)
        prog_idx = compile_bundle(
            {"direct": direct_ref, "aux": aux_ref}, env_idx, strict=True
        )
        self.assertNotIn(
            Opcode.LD_ROW_OF_CID,
            {i.op for i in prog_idx.function("direct").instructions},
        )
        self.assertEqual(prog_idx.function("direct").dep_class, DepClass.PAIR)
        self.assertIn(
            Opcode.LD_ROW_OF_CID,
            {i.op for i in prog_idx.function("aux").instructions},
        )
        self.assertEqual(
            prog_idx.function("aux").dep_class, DepClass.UNCACHEABLE
        )

    def test_row_cid_conversions_and_helper_tuple_inlining(self) -> None:
        """验证 ROW/INT 比较与 CALL_RULE 转换及尾返回常量元组辅助函数展开。"""
        env = make_reg_env()

        def is_player_or_level_match(cid: int) -> int:
            if cid == 0:
                return 0
            return 1 if tags.level(0) == cid else 0

        def check_player_busy(cid: int) -> int:
            return 1 if is_busy_rule(0) else 0

        def is_busy_rule(cid: int) -> int:
            return 1 if tags.busy(cid) else 0

        table = {1: is_busy_rule, 2: is_player_or_level_match}

        def check_combo(cid: int, keys: tuple[int, ...]) -> int:
            if cid == 0:
                return 1
            for k in keys:
                if not table[k](cid):
                    return 0
            return 1

        def combo_self(cid: int) -> int:
            return check_combo(cid, (1, 2))

        def combo_target(cid: int) -> int:
            return check_combo(links.target(cid), (1,))

        prog = compile_bundle(
            {
                "is_match": is_player_or_level_match,
                "check_p": check_player_busy,
                "is_busy": is_busy_rule,
                "combo_self": combo_self,
                "combo_target": combo_target,
            },
            env,
            strict=True,
        )
        self.assertIn(
            Opcode.LD_CID_OF_ROW,
            {i.op for i in prog.function("is_match").instructions},
        )
        self.assertIn(
            Opcode.LD_ROW_OF_CID,
            {i.op for i in prog.function("check_p").instructions},
        )
        self.assertEqual(
            len(
                [
                    i
                    for i in prog.function("combo_self").instructions
                    if i.op is Opcode.CALL_RULE
                ]
            ),
            2,
        )
        self.assertEqual(prog.function("combo_target").dep_class, DepClass.PAIR)
        art = prog.artifact
        r2c = {0: 7, 5: 0}
        c2r = {7: 0, 0: 5}
        cc = {(5, 2): 7, (5, 1): 1, (0, 1): 1, (0, 4): 0}
        self.assertEqual(
            run_vm(art, 0, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 0, [5], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            0,
        )
        self.assertEqual(
            run_vm(
                art,
                1,
                [0],
                char_cells={(0, 1): 0, (5, 1): 1},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(art, 3, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 3, [5], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 4, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
