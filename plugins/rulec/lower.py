"""类型引导的语法树到寄存器虚拟机字节码降级器与静态读取捕获。"""

import ast

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    dotted_path,
)
from plugins.rulec._lower_calls import (
    lower_accessor,
    lower_builtin_or_rng,
)
from plugins.rulec._lower_views import (
    ViewAlias,
    lower_attribute,
    lower_fixed_op,
    lower_view_subscript,
)
from plugins.rulec._lower_cfg import (
    LoopFrame,
    has_branch_to_end,
    stmts_always_return,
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
    emit_binop,
    emit_const,
    needs_coerce,
    row_to_cid,
)
from plugins.rulec._lower_state import (
    LowerSideSnap,
    apply_side_snap,
    take_side_snap,
)
from plugins.rulec._lower_stmt import (
    emit_fallthrough_return,
    lower_stmt_dispatch,
)
from plugins.rulec.env import AccessorKind, CompileEnv
from plugins.rulec.frontend import DIRECT_RULE_PREFIX, ParsedFunc
from plugins.rulec.ir import FuncIR, Instr, Opcode, ReadSet, ValType


class _Lowerer:
    """将单个 ParsedFunc 降级为 FuncIR，同时捕获静态读取集合与调用点。"""

    def __init__(
        self,
        parsed: ParsedFunc,
        env: CompileEnv,
        pool: ConstPoolBuilder,
        fn_id: int,
        forced_ret_type: ValType | None = None,
    ) -> None:
        """初始化单函数降级状态、入参寄存器与可选目标统一返回类型。"""
        self.parsed = parsed
        self.func_name = parsed.name
        self.env = env
        self.pool = pool
        self.fn_id = fn_id
        self.forced_ret_type = forced_ret_type
        self.code: list[Instr] = []
        self.alloc = RegAlloc(parsed.name)
        self.loops: list[LoopFrame] = []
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
        self.call_sites: list[tuple[int, int]] = []
        self.py_escapes: list[int] = []
        self.view_aliases: dict[str, ViewAlias] = {}
        self.ret_type: ValType | None = forced_ret_type
        self.seen_ret_types: list[ValType] = []
        for idx, arg in enumerate(parsed.args):
            if idx == 0 and env.arg0_is_row:
                self.alloc.bind_arg(arg, ValType.ROW, RowOrigin.SELF)
            else:
                self.alloc.bind_arg(arg, ValType.INT, RowOrigin.NONE)

    def snapshot_side_state(self) -> LowerSideSnap:
        """拍下读取集合与调用列表快照，供循环类型迭代回滚使用。"""
        return take_side_snap(self)

    def restore_side_state(self, snap: object) -> None:
        """从快照恢复读取集合与调用列表状态。"""
        assert isinstance(snap, LowerSideSnap)
        apply_side_snap(self, snap)

    def fail(self, node: ast.AST, code: str, msg: str) -> CompileBlockerError:
        """构造定位到指定语法树节点的编译阻断异常。"""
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
        """将位于 idx 的相对跳转指令目标修补为 target_pc。"""
        old = self.code[idx]
        self.code[idx] = Instr(
            old.op, old.dst, old.a, old.b, target_pc - idx - 1
        )

    def record_char_read(self, origin: RowOrigin, slot_id: int) -> None:
        """按行来源分类记录角色列读取依赖。"""
        if origin is RowOrigin.SELF:
            self.self_cols.add(slot_id)
        elif origin is RowOrigin.PLAYER:
            self.player_cols.add(slot_id)
        elif origin is RowOrigin.REF:
            self.ref_cols.add(slot_id)
        else:
            self.scans_roster = True

    def to_row(self, arg: ast.expr) -> RegState:
        """求值参数并转换为带来源标签的 ROW 寄存器。"""
        if isinstance(arg, ast.Constant) and type(arg.value) is int:
            cid_reg = emit_const(self.code, self.pool, self.alloc, arg.value)
            origin = (
                RowOrigin.PLAYER
                if arg.value == self.env.pinned_player_cid
                else RowOrigin.UNKNOWN
            )
            dst = self.alloc.alloc_temp(ValType.ROW, origin)
            self.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, cid_reg.reg))
            self.alloc.free_temp(cid_reg.reg)
            return dst
        val = self.eval_expr(arg)
        if val.vtype is ValType.ROW:
            return val
        origin = (
            val.origin
            if val.origin is not RowOrigin.NONE
            else RowOrigin.UNKNOWN
        )
        dst = self.alloc.alloc_temp(ValType.ROW, origin)
        self.code.append(Instr(Opcode.LD_ROW_OF_CID, dst.reg, val.reg))
        self.alloc.free_temp(val.reg)
        return dst

    def truthy_reg(self, rs: RegState) -> tuple[int, bool]:
        """返回用于条件跳转的整数真值寄存器及调用方是否需要释放该寄存器。"""
        if rs.vtype is ValType.ROW:
            tmp = self.alloc.alloc_temp(ValType.INT)
            self.code.append(Instr(Opcode.LD_CID_OF_ROW, tmp.reg, rs.reg))
            return (tmp.reg, True)
        if rs.vtype is ValType.F64:
            zero = emit_const(self.code, self.pool, self.alloc, 0.0)
            tmp = self.alloc.alloc_temp(ValType.BOOL)
            self.code.append(Instr(Opcode.FEQ, tmp.reg, rs.reg, zero.reg))
            self.code.append(Instr(Opcode.INOT, tmp.reg, tmp.reg))
            self.alloc.free_temp(zero.reg)
            return (tmp.reg, True)
        return (rs.reg, False)

    def _needs_ret_relower(self) -> ValType | None:
        """检查是否出现晚于早期 return 的类型拓宽，需二遍统一重降级。"""
        if self.forced_ret_type is not None or self.ret_type is None:
            return None
        for vt in self.seen_ret_types:
            if needs_coerce(vt, self.ret_type):
                return self.ret_type
        return None

    def lower(self) -> tuple[FuncIR, ValType | None]:
        """降级函数体并返回 FuncIR 与可选的二遍统一目标返回类型。"""
        for stmt in self.parsed.body:
            self.lower_stmt(stmt)
        fallthrough = (
            not stmts_always_return(self.parsed.body)
            or not self.code
            or self.code[-1].op is not Opcode.RET
            or has_branch_to_end(self.code)
        )
        if fallthrough:
            emit_fallthrough_return(self)
        relower = self._needs_ret_relower()
        if relower is not None:
            return (
                FuncIR(
                    fn_id=self.fn_id,
                    name=self.parsed.name,
                    arg_count=len(self.parsed.args),
                    reg_count=self.alloc.peak,
                    return_type=relower,
                    instructions=(),
                ),
                relower,
            )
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
        return (
            FuncIR(
                fn_id=self.fn_id,
                name=self.parsed.name,
                arg_count=len(self.parsed.args),
                reg_count=self.alloc.peak,
                return_type=self.ret_type or ValType.INT,
                instructions=tuple(self.code),
                read_set=rs,
                callees=tuple(dict.fromkeys(self.callees)),
                py_escapes=tuple(dict.fromkeys(self.py_escapes)),
                call_sites=tuple(dict.fromkeys(self.call_sites)),
            ),
            None,
        )

    def lower_stmt(self, stmt: ast.stmt) -> None:
        """降级单条受限 Python 语句并维护当前控制流点局部状态。"""
        lower_stmt_dispatch(self, stmt)

    def eval_expr(self, node: ast.expr) -> RegState:
        """降级表达式节点为带类型与来源标签的寄存器状态。"""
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
            return lower_view_subscript(self, node)
        if isinstance(node, ast.Attribute):
            return lower_attribute(self, node)
        if isinstance(node, ast.Call):
            return self._eval_call(node)
        raise self.fail(node, "UNSUPPORTED_EXPR", type(node).__name__)

    def call_rule(
        self, rule_name: str, args: list[ast.expr], node: ast.Call
    ) -> RegState:
        """发射 CALL_RULE 指令，传播被调规则真实返回类型并记录实参来源。"""
        target_id = self.env.rule_names.get(rule_name)
        if target_id is None:
            raise self.fail(node, "UNKNOWN_RULE", rule_name)
        self.callees.append(target_id)
        vals: list[RegState] = []
        for idx, a in enumerate(args):
            if idx == 0 and self.env.arg0_is_row:
                vals.append(self.to_row(a))
            else:
                vals.append(
                    row_to_cid(self.code, self.alloc, self.eval_expr(a))
                )
        arg0_origin = RowOrigin.UNKNOWN
        if vals:
            if vals[0].vtype is ValType.ROW:
                arg0_origin = vals[0].origin
            elif (
                isinstance(args[0], ast.Constant)
                and type(args[0].value) is int
                and args[0].value == self.env.pinned_player_cid
            ):
                arg0_origin = RowOrigin.PLAYER
        self.call_sites.append((target_id, int(arg0_origin)))
        base = self.alloc.alloc_block(len(vals))
        for i, v in enumerate(vals):
            self.code.append(Instr(Opcode.MOV, base + i, v.reg))
            self.alloc.free_temp(v.reg)
        ret_vt = self.env.rule_return_types.get(target_id, ValType.INT)
        dst = self.alloc.alloc_temp(ret_vt)
        self.code.append(
            Instr(Opcode.CALL_RULE, dst.reg, base, len(vals), target_id)
        )
        self.alloc.free_block(base, len(vals))
        return dst

    def _eval_call(self, node: ast.Call) -> RegState:
        """按静态调用路径分派直接规则调用、访问器与内建/随机数原语。"""
        path = dotted_path(node.func)
        if path is None:
            raise self.fail(node, "UNSUPPORTED_CALLEE", "dynamic callee")
        if path.startswith(DIRECT_RULE_PREFIX):
            return self.call_rule(
                path[len(DIRECT_RULE_PREFIX) :], node.args, node
            )
        if path in self.env.accessors:
            pat = self.env.accessors[path]
            if pat.kind is AccessorKind.FIXED_OP:
                return lower_fixed_op(self, pat, node)
            return lower_accessor(self, pat, node)
        if path in self.env.rule_names:
            return self.call_rule(path, node.args, node)
        return lower_builtin_or_rng(self, path, node)


def lower_function(
    parsed: ParsedFunc,
    env: CompileEnv,
    pool: ConstPoolBuilder,
    fn_id: int,
    *,
    forced_ret_type: ValType | None = None,
) -> FuncIR:
    """将已校验的 ParsedFunc 降级为 FuncIR，必要时自动二遍统一返回类型。"""
    fir, relower = _Lowerer(
        parsed, env, pool, fn_id, forced_ret_type=forced_ret_type
    ).lower()
    if relower is not None and forced_ret_type is None:
        fir, _ = _Lowerer(
            parsed, env, pool, fn_id, forced_ret_type=relower
        ).lower()
    return fir
