"""Type-directed AST-to-register-VM lowering and static ReadSet capture."""

import ast

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    dotted_path,
)
from plugins.rulec._lower_calls import (
    lower_accessor,
    lower_builtin_or_rng,
    lower_subscript,
)
from plugins.rulec._lower_expr import (
    lower_boolop,
    lower_compare,
    lower_ifexp,
    lower_unary,
)
from plugins.rulec._lower_ops import (
    ConstPoolBuilder,
    RegAlloc,
    RegState,
    RowOrigin,
    coerce,
    emit_binop,
    emit_const,
)
from plugins.rulec.env import CompileEnv
from plugins.rulec.frontend import DIRECT_RULE_PREFIX, ParsedFunc
from plugins.rulec.ir import FuncIR, Instr, Opcode, ReadSet, ValType


class _Lowerer:
    """Lower a single ParsedFunc into FuncIR with static ReadSet tracking."""

    def __init__(
        self,
        parsed: ParsedFunc,
        env: CompileEnv,
        pool: ConstPoolBuilder,
        fn_id: int,
    ) -> None:
        self.parsed = parsed
        self.func_name = parsed.name
        self.env = env
        self.pool = pool
        self.fn_id = fn_id
        self.code: list[Instr] = []
        self.alloc = RegAlloc(parsed.name)
        self.loops: list[tuple[list[int], list[int]]] = []
        self.self_cols: set[int] = set()
        self.global_cols: set[int] = set()
        self.player_cols: set[int] = set()
        self.ref_cols: set[int] = set()
        self.room_cols: set[int] = set()
        self.clock_min = False
        self.clock_hour = False
        self.clock_day = False
        self.reads_room = False
        self.uses_rng = False
        self.has_untracked_escape = False
        self.scans_roster = False
        self.callees: list[int] = []
        self.py_escapes: list[int] = []
        self.ret_type: ValType | None = None
        for idx, arg in enumerate(parsed.args):
            if idx == 0 and env.arg0_is_row:
                self.alloc.bind_arg(arg, ValType.ROW, RowOrigin.SELF)
            else:
                self.alloc.bind_arg(arg, ValType.INT, RowOrigin.NONE)

    def fail(self, node: ast.AST, code: str, msg: str) -> CompileBlockerError:
        """Build a CompileBlockerError anchored at node."""
        return CompileBlockerError(
            self.parsed.name,
            (
                BlockerDiagnostic(
                    code,
                    msg,
                    getattr(node, "lineno", 0),
                    getattr(node, "col_offset", 0),
                ),
            ),
        )

    def patch(self, idx: int, target_pc: int) -> None:
        """Patch a relative jump instruction at idx to target target_pc."""
        old = self.code[idx]
        self.code[idx] = Instr(
            old.op, old.dst, old.a, old.b, target_pc - idx - 1
        )

    def record_char_read(self, origin: RowOrigin, slot_id: int) -> None:
        """Record a character column read under its row provenance."""
        if origin is RowOrigin.SELF:
            self.self_cols.add(slot_id)
        elif origin is RowOrigin.PLAYER:
            self.player_cols.add(slot_id)
        elif origin is RowOrigin.REF:
            self.ref_cols.add(slot_id)
        else:
            self.scans_roster = True

    def to_row(self, arg: ast.expr) -> RegState:
        """Evaluate arg and convert to a ValType.ROW register with origin."""
        if isinstance(arg, ast.Constant) and type(arg.value) is int:
            cid_reg = emit_const(self.code, self.pool, self.alloc, arg.value)
            origin = (
                RowOrigin.PLAYER
                if arg.value == self.env.pinned_player_cid
                else RowOrigin.OTHER
            )
            dst = self.alloc.alloc_temp(ValType.ROW, origin)
            self.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, cid_reg.reg))
            self.alloc.free_temp(cid_reg.reg)
            return dst
        val = self.eval_expr(arg)
        if val.vtype is ValType.ROW:
            return val
        dst = self.alloc.alloc_temp(ValType.ROW, val.origin or RowOrigin.OTHER)
        self.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, val.reg))
        self.alloc.free_temp(val.reg)
        return dst

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]:
        """Return an integer truthy register and whether caller must free it."""
        if rs.vtype is ValType.F64:
            zero = emit_const(self.code, self.pool, self.alloc, 0.0)
            tmp = self.alloc.alloc_temp(ValType.BOOL)
            self.code.append(Instr(Opcode.FEQ, tmp.reg, rs.reg, zero.reg))
            self.code.append(Instr(Opcode.INOT, tmp.reg, tmp.reg))
            self.alloc.free_temp(zero.reg)
            return (tmp.reg, True)
        return (rs.reg, False)

    def lower(self) -> FuncIR:
        """Lower function body and return FuncIR."""
        for stmt in self.parsed.body:
            self.lower_stmt(stmt)
        if not self.code or self.code[-1].op is not Opcode.RET:
            z = self.alloc.alloc_temp(ValType.INT)
            self.code.append(Instr(Opcode.LDI, z.reg, imm=0))
            self.code.append(Instr(Opcode.RET, a=z.reg))
            self.alloc.free_temp(z.reg)
        rs = ReadSet(
            self_cols=frozenset(self.self_cols),
            global_cols=frozenset(self.global_cols),
            player_cols=frozenset(self.player_cols),
            ref_cols=frozenset(self.ref_cols),
            room_cols=frozenset(self.room_cols),
            clock_min=self.clock_min,
            clock_hour=self.clock_hour,
            clock_day=self.clock_day,
            reads_room=self.reads_room,
            uses_rng=self.uses_rng,
            has_untracked_escape=self.has_untracked_escape,
            scans_roster=self.scans_roster,
        )
        return FuncIR(
            fn_id=self.fn_id,
            name=self.parsed.name,
            arg_count=len(self.parsed.args),
            reg_count=self.alloc.peak,
            return_type=self.ret_type or ValType.INT,
            instructions=tuple(self.code),
            read_set=rs,
            callees=tuple(dict.fromkeys(self.callees)),
            py_escapes=tuple(dict.fromkeys(self.py_escapes)),
        )

    def lower_stmt(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.Pass):
            return
        if isinstance(stmt, ast.Return):
            val = (
                emit_const(self.code, self.pool, self.alloc, 0)
                if stmt.value is None
                else self.eval_expr(stmt.value)
            )
            if self.ret_type is None:
                self.ret_type = val.vtype
            elif self.ret_type is ValType.F64 and val.vtype is not ValType.F64:
                val = coerce(self.code, self.alloc, val, ValType.F64)
            elif val.vtype is ValType.F64:
                self.ret_type = ValType.F64
            self.code.append(Instr(Opcode.RET, a=val.reg))
            self.alloc.free_temp(val.reg)
            return
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            target = (
                stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
            )
            assert isinstance(target, ast.Name) and stmt.value is not None
            val = self.eval_expr(stmt.value)
            dst = self.alloc.set_local(target.id, val.vtype, val.origin)
            if dst.reg != val.reg:
                self.code.append(Instr(Opcode.MOV, dst.reg, val.reg))
                self.alloc.free_temp(val.reg)
            return
        if isinstance(stmt, ast.AugAssign):
            assert isinstance(stmt.target, ast.Name)
            cur = self.alloc.locals.get(stmt.target.id)
            if cur is None:
                raise self.fail(stmt, "UNBOUND_LOCAL", stmt.target.id)
            rhs = self.eval_expr(stmt.value)
            res = emit_binop(
                self.code,
                self.alloc,
                stmt.op,
                cur,
                rhs,
                self.parsed.name,
                stmt.lineno,
            )
            dst = self.alloc.set_local(stmt.target.id, res.vtype, res.origin)
            if dst.reg != res.reg:
                self.code.append(Instr(Opcode.MOV, dst.reg, res.reg))
                self.alloc.free_temp(res.reg)
            return
        if isinstance(stmt, ast.If):
            self._lower_if(stmt)
        elif isinstance(stmt, ast.For):
            self._lower_for_range(stmt)
        elif isinstance(stmt, ast.Break):
            if not self.loops:
                raise self.fail(stmt, "BREAK_OUTSIDE_LOOP", "break")
            self.code.append(Instr(Opcode.JMP, imm=0))
            self.loops[-1][0].append(len(self.code) - 1)
        elif isinstance(stmt, ast.Continue):
            if not self.loops:
                raise self.fail(stmt, "CONTINUE_OUTSIDE_LOOP", "continue")
            self.code.append(Instr(Opcode.JMP, imm=0))
            self.loops[-1][1].append(len(self.code) - 1)
        elif isinstance(stmt, ast.Expr):
            val = self.eval_expr(stmt.value)
            self.alloc.free_temp(val.reg)
        else:
            raise self.fail(stmt, "UNSUPPORTED_STMT", type(stmt).__name__)

    def _lower_if(self, stmt: ast.If) -> None:
        cond = self.eval_expr(stmt.test)
        creg, owned = self.truthy_reg(cond)
        self.code.append(Instr(Opcode.JZ, a=creg, imm=0))
        jz_idx = len(self.code) - 1
        if owned:
            self.alloc.free_temp(creg)
        self.alloc.free_temp(cond.reg)
        for s in stmt.body:
            self.lower_stmt(s)
        if stmt.orelse:
            self.code.append(Instr(Opcode.JMP, imm=0))
            jmp_end = len(self.code) - 1
            self.patch(jz_idx, len(self.code))
            for s in stmt.orelse:
                self.lower_stmt(s)
            self.patch(jmp_end, len(self.code))
        else:
            self.patch(jz_idx, len(self.code))

    def _lower_for_range(self, stmt: ast.For) -> None:
        assert isinstance(stmt.target, ast.Name)
        if not (
            isinstance(stmt.iter, ast.Call) and len(stmt.iter.args) in (1, 2, 3)
        ):
            raise self.fail(
                stmt, "UNSUPPORTED_RANGE", "range expects 1..3 args"
            )
        args = stmt.iter.args
        start = (
            emit_const(self.code, self.pool, self.alloc, 0)
            if len(args) == 1
            else self.eval_expr(args[0])
        )
        stop = self.eval_expr(args[0] if len(args) == 1 else args[1])
        step = (
            self.eval_expr(args[2])
            if len(args) == 3
            else emit_const(self.code, self.pool, self.alloc, 1)
        )
        ivar = self.alloc.set_local(stmt.target.id, ValType.INT)
        self.code.append(Instr(Opcode.MOV, ivar.reg, start.reg))
        self.alloc.free_temp(start.reg)
        cond_pc = len(self.code)
        cmp_r = self.alloc.alloc_temp(ValType.BOOL)
        self.code.append(Instr(Opcode.ILT, cmp_r.reg, ivar.reg, stop.reg))
        self.code.append(Instr(Opcode.JZ, a=cmp_r.reg, imm=0))
        exit_idx = len(self.code) - 1
        self.alloc.free_temp(cmp_r.reg)
        breaks: list[int] = []
        conts: list[int] = []
        self.loops.append((breaks, conts))
        for s in stmt.body:
            self.lower_stmt(s)
        self.loops.pop()
        step_pc = len(self.code)
        for ci in conts:
            self.patch(ci, step_pc)
        self.code.append(Instr(Opcode.IADD, ivar.reg, ivar.reg, step.reg))
        self.code.append(Instr(Opcode.JMP, imm=cond_pc - len(self.code) - 1))
        end_pc = len(self.code)
        self.patch(exit_idx, end_pc)
        for bi in breaks:
            self.patch(bi, end_pc)
        self.alloc.free_temp(stop.reg)
        self.alloc.free_temp(step.reg)

    def eval_expr(self, node: ast.expr) -> RegState:
        """Lower an expression into a typed register."""
        if isinstance(node, ast.Constant):
            return emit_const(self.code, self.pool, self.alloc, node.value)
        if isinstance(node, ast.Name):
            st = self.alloc.locals.get(node.id)
            if st is None:
                raise self.fail(node, "UNBOUND_NAME", node.id)
            return st
        if isinstance(node, ast.UnaryOp):
            return lower_unary(self, node)
        if isinstance(node, ast.BinOp):
            lhs = self.eval_expr(node.left)
            rhs = self.eval_expr(node.right)
            return emit_binop(
                self.code,
                self.alloc,
                node.op,
                lhs,
                rhs,
                self.parsed.name,
                node.lineno,
            )
        if isinstance(node, ast.BoolOp):
            return lower_boolop(self, node)
        if isinstance(node, ast.Compare):
            return lower_compare(self, node)
        if isinstance(node, ast.IfExp):
            return lower_ifexp(self, node)
        if isinstance(node, ast.Subscript):
            return lower_subscript(self, node)
        if isinstance(node, ast.Call):
            return self._eval_call(node)
        raise self.fail(node, "UNSUPPORTED_EXPR", type(node).__name__)

    def call_rule(
        self, rule_name: str, args: list[ast.expr], node: ast.Call
    ) -> RegState:
        """Emit a direct CALL_RULE instruction to another compiled rule."""
        target_id = self.env.rule_names.get(rule_name)
        if target_id is None:
            raise self.fail(node, "UNKNOWN_RULE", rule_name)
        self.callees.append(target_id)
        vals = [self.eval_expr(a) for a in args]
        base = self.alloc.alloc_block(len(vals))
        for i, v in enumerate(vals):
            self.code.append(Instr(Opcode.MOV, base + i, v.reg))
            self.alloc.free_temp(v.reg)
        dst = self.alloc.alloc_temp(ValType.INT)
        self.code.append(
            Instr(Opcode.CALL_RULE, dst.reg, base, len(vals), target_id)
        )
        self.alloc.free_block(base, len(vals))
        return dst

    def _eval_call(self, node: ast.Call) -> RegState:
        path = dotted_path(node.func)
        if path is None:
            raise self.fail(node, "UNSUPPORTED_CALLEE", "dynamic callee")
        if path.startswith(DIRECT_RULE_PREFIX):
            return self.call_rule(
                path[len(DIRECT_RULE_PREFIX) :], node.args, node
            )
        if path in self.env.accessors:
            return lower_accessor(self, self.env.accessors[path], node)
        if path in self.env.rule_names:
            return self.call_rule(path, node.args, node)
        return lower_builtin_or_rng(self, path, node)


def lower_function(
    parsed: ParsedFunc,
    env: CompileEnv,
    pool: ConstPoolBuilder,
    fn_id: int,
) -> FuncIR:
    """Lower a validated ParsedFunc to FuncIR using linear-scan registers."""
    return _Lowerer(parsed, env, pool, fn_id).lower()
