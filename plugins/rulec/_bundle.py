"""多规则打包编译、调用图拓扑排序与列默认值编码实现。"""

import ast
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
import math
from types import MappingProxyType

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
    dotted_path,
)
from plugins.rulec._lower_ops import ConstPoolBuilder
from plugins.rulec.codec import encode_program, encode_program_json
from plugins.rulec.deps import analyze_dependencies, build_memo_tables
from plugins.rulec.env import (
    AccessorKind,
    ColumnMeta,
    CompileEnv,
    div_round,
)
from plugins.rulec.fingerprint import fingerprint_function
from plugins.rulec.frontend import (
    DIRECT_RULE_PREFIX,
    ParsedFunc,
    parse_function,
)
from plugins.rulec.ir import (
    ABI_VERSION,
    DepClass,
    FuncFingerprint,
    FuncIR,
    Instr,
    NO_COMPILED_FN,
    NUM_SCALE,
    Opcode,
    PROGRAM_FORMAT_VERSION,
    PremiseDesc,
    ProgramArtifact,
    TargetSpec,
    TierSpec,
    ValType,
)
from plugins.rulec.lower import lower_function


@dataclass(frozen=True, slots=True)
class CompiledProgram:
    """编译完成后的规则包，含按名索引、阻断诊断与编解码快捷入口。"""

    artifact: ProgramArtifact
    fn_index: Mapping[str, int]
    blockers: Mapping[str, tuple[BlockerDiagnostic, ...]]
    rule_py_fn_ids: Mapping[str, int] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def function(self, name: str) -> FuncIR:
        """按规则名返回对应的 FuncIR。"""
        return self.artifact.functions[self.fn_index[name]]

    def to_bytes(self) -> bytes:
        """将底层 ProgramArtifact 编码为规范 ERAR 二进制字节串。"""
        return encode_program(self.artifact)

    def to_json(self) -> str:
        """将底层 ProgramArtifact 编码为调试 JSON 字符串。"""
        return encode_program_json(self.artifact)


_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


def _encode_col_default(meta: ColumnMeta, pool: ConstPoolBuilder) -> int:
    """将列元数据默认值编码为虚拟机列存使用的 64 位整数。"""
    val = meta.default
    if val is None:
        return 0
    kind = meta.kind.lower()
    if kind == "bool":
        return 1 if val else 0
    if kind == "num":
        if meta.scale == NUM_SCALE:
            if type(val) is int:
                return val
            if isinstance(val, Fraction):
                return div_round(val.numerator * NUM_SCALE, val.denominator)
            if isinstance(val, float):
                return round(val * NUM_SCALE)
            return 0
        if meta.scale == 1:
            if type(val) is int and _I64_MIN <= val <= _I64_MAX:
                return val
            if (
                isinstance(val, float)
                and math.isfinite(val)
                and val.is_integer()
            ):
                iv = int(val)
                if _I64_MIN <= iv <= _I64_MAX:
                    return iv
            if isinstance(val, Fraction) and val.denominator == 1:
                if _I64_MIN <= val.numerator <= _I64_MAX:
                    return val.numerator
            return 0
        raise ValueError(f"unsupported num column scale {meta.scale!r}")
    if kind == "enum" and isinstance(val, str):
        return pool.resolve_enum(val)
    if isinstance(val, (int, bool)):
        return int(val)
    return 0


def _build_col_defaults(
    cols: Iterable[ColumnMeta], pool: ConstPoolBuilder
) -> tuple[int, ...]:
    """按列槽位顺序生成列默认值表。"""
    items = list(cols)
    if not items:
        return ()
    out = [0] * (max(m.slot_id for m in items) + 1)
    for meta in items:
        out[meta.slot_id] = _encode_col_default(meta, pool)
    return tuple(out)


def _direct_rule_callees(
    parsed: ParsedFunc, env: CompileEnv
) -> tuple[int, ...]:
    """扫描已解析语法树中通过 CALL_RULE 调用的被调规则编号集合。"""
    deps: list[int] = []
    for stmt in parsed.body:
        for node in ast.walk(stmt):
            if not isinstance(node, ast.Call):
                continue
            path = dotted_path(node.func)
            if path is None:
                continue
            rname: str | None = None
            if path.startswith(DIRECT_RULE_PREFIX):
                rname = path[len(DIRECT_RULE_PREFIX) :]
            elif path in env.accessors:
                pat = env.accessors[path]
                if pat.kind is AccessorKind.RULE_TABLE:
                    if pat.field is not None:
                        if pat.field not in env.premise_ids:
                            rname = pat.field
                    else:
                        fidx = (
                            0
                            if pat.field_arg_index is None
                            else pat.field_arg_index
                        )
                        if fidx < len(node.args):
                            knode = node.args[fidx]
                            if (
                                isinstance(knode, ast.Constant)
                                and type(knode.value) is str
                                and knode.value not in env.premise_ids
                            ):
                                rname = knode.value
            elif path in env.rule_names:
                rname = path
            if rname is not None and rname in env.rule_names:
                deps.append(env.rule_names[rname])
    return tuple(dict.fromkeys(deps))


def _topo_order(
    parsed_map: Mapping[int, ParsedFunc],
    names_by_id: Sequence[str],
    env: CompileEnv,
) -> tuple[list[int], dict[int, CompileBlockerError]]:
    """对规则调用图做被调优先拓扑排序，并检出直接或间接递归环。"""
    adj: dict[int, tuple[int, ...]] = {
        fid: _direct_rule_callees(pf, env) for fid, pf in parsed_map.items()
    }
    color: dict[int, int] = {}
    order: list[int] = []
    cyclic_errs: dict[int, CompileBlockerError] = {}

    def _dfs(fid: int, stack: list[int]) -> None:
        color[fid] = 1
        stack.append(fid)
        for callee in adj.get(fid, ()):
            if callee not in parsed_map:
                continue
            st = color.get(callee, 0)
            if st == 1:
                idx = stack.index(callee)
                for member in stack[idx:]:
                    if member not in cyclic_errs:
                        mname = names_by_id[member]
                        cyclic_errs[member] = CompileBlockerError(
                            mname,
                            (
                                BlockerDiagnostic(
                                    "CYCLIC_RULE_CALL",
                                    f"cyclic call involving {names_by_id[callee]}",
                                ),
                            ),
                        )
            elif st == 0:
                _dfs(callee, stack)
        stack.pop()
        color[fid] = 2
        if fid not in cyclic_errs:
            order.append(fid)

    for fid in parsed_map:
        if color.get(fid, 0) == 0:
            _dfs(fid, [])
    return order, cyclic_errs


def _cold_func(fn_id: int, name: str, exc: CompileBlockerError) -> FuncIR:
    """为无法编译的规则构造回退冷路径 FuncIR 描述符。"""
    return FuncIR(
        fn_id=fn_id,
        name=name,
        arg_count=0,
        reg_count=0,
        return_type=ValType.INT,
        instructions=(),
        dep_class=DepClass.UNCACHEABLE,
        is_cold=True,
        blocker=str(exc),
    )


def compile_bundle(
    rules: Mapping[str, Callable[..., object]],
    env: CompileEnv,
    *,
    targets: Sequence[TargetSpec] = (),
    tiers: Sequence[TierSpec] = (),
    premise_order: Sequence[str] = (),
    strict: bool = False,
) -> CompiledProgram:
    """将命名 Python 规则映射编译为自包含 CompiledProgram，不修改入参环境。"""
    ordered = list(rules.items())
    names_by_id = [name for name, _ in ordered]
    fn_index: dict[str, int] = {}
    rule_by_callable: dict[Callable[..., object], str] = {}
    for fn_id, (name, fn) in enumerate(ordered):
        fn_index[name] = fn_id
        rule_by_callable[fn] = name
    premise_ids = {
        rname: prem_id for prem_id, rname in enumerate(premise_order)
    }
    bundle_env = env.for_bundle(fn_index, rule_by_callable, premise_ids)
    pool = ConstPoolBuilder(bundle_env.merged_enum_codes())
    for tid in sorted(bundle_env.const_tables):
        pool.add_const_table(tid, bundle_env.const_tables[tid])
    raw_funcs: list[FuncIR | None] = [None] * len(ordered)
    blockers: dict[str, tuple[BlockerDiagnostic, ...]] = {}
    fingerprints: list[FuncFingerprint] = []
    parsed_map: dict[int, ParsedFunc] = {}
    for fn_id, (name, fn) in enumerate(ordered):
        fingerprints.append(
            fingerprint_function(
                fn,
                fn_id=fn_id,
                layout_hash=bundle_env.schema.layout_hash,
                config_hash=bundle_env.config_hash,
                registry_key=name,
            )
        )
        try:
            parsed_map[fn_id] = parse_function(fn, bundle_env, name=name)
        except CompileBlockerError as exc:
            if strict:
                raise
            blockers[name] = exc.diagnostics
            raw_funcs[fn_id] = _cold_func(fn_id, name, exc)
    topo_ids, cyclic_errs = _topo_order(parsed_map, names_by_id, bundle_env)
    for fn_id, exc in cyclic_errs.items():
        if strict:
            raise exc
        name = names_by_id[fn_id]
        blockers[name] = exc.diagnostics
        raw_funcs[fn_id] = _cold_func(fn_id, name, exc)
    for fn_id in topo_ids:
        name = names_by_id[fn_id]
        try:
            fir = lower_function(parsed_map[fn_id], bundle_env, pool, fn_id)
        except CompileBlockerError as exc:
            if strict:
                raise
            blockers[name] = exc.diagnostics
            fir = _cold_func(fn_id, name, exc)
        raw_funcs[fn_id] = fir
        bundle_env.rule_return_types[fn_id] = fir.return_type
    base_py_id = max(bundle_env.py_escapes, default=-1) + 1
    rule_py_ids = {
        name: base_py_id + fn_id for fn_id, (name, _) in enumerate(ordered)
    }
    final_raw = [
        replace(f, py_fn_id=base_py_id + f.fn_id)
        for f in raw_funcs
        if f is not None
    ]
    analyzed = list(analyze_dependencies(final_raw, bundle_env.py_escapes))
    char_defs = _build_col_defaults(
        bundle_env.schema.char_columns.values(), pool
    )
    global_defs = _build_col_defaults(
        bundle_env.schema.global_columns.values(), pool
    )
    premises: list[PremiseDesc] = []
    for prem_id, rname in enumerate(premise_order):
        fir = analyzed[fn_index[rname]]
        if fir.is_cold:
            wire_fn = NO_COMPILED_FN
        elif fir.return_type is ValType.F64:
            wire_fn = fir.fn_id
        else:
            conv = (
                Opcode.FX_TO_F64
                if fir.return_type is ValType.NUM
                else Opcode.I2F
            )
            wire_fn = len(analyzed)
            analyzed.append(
                FuncIR(
                    fn_id=wire_fn,
                    name=f"__prem_f64__{rname}",
                    arg_count=1,
                    reg_count=2,
                    return_type=ValType.F64,
                    instructions=(
                        Instr(Opcode.CALL_RULE, 1, 0, 1, fir.fn_id),
                        Instr(conv, 1, 1),
                        Instr(Opcode.RET, a=1),
                    ),
                    dep_class=fir.dep_class,
                    read_set=fir.read_set,
                    static_op_cost=fir.static_op_cost + 3,
                    callees=(fir.fn_id,),
                    py_fn_id=fir.py_fn_id,
                )
            )
        premises.append(
            PremiseDesc(
                prem_id=prem_id,
                fn_id=wire_fn,
                py_fn_id=fir.py_fn_id,
                dep_class=fir.dep_class,
            )
        )
    all_funcs = tuple(analyzed)
    memo_tables = build_memo_tables(
        premises,
        all_funcs,
        char_col_count=len(char_defs),
        global_col_count=len(global_defs),
        calendar=bundle_env.calendar,
        target_col_slot=bundle_env.target_col_slot,
        target_col_is_row_index=bundle_env.target_col_is_row_index,
        room_col_slot=bundle_env.room_col_slot,
        primary_int_key=bundle_env.primary_int_key,
    )
    artifact = ProgramArtifact(
        format_version=PROGRAM_FORMAT_VERSION,
        abi_version=ABI_VERSION,
        layout_hash=bundle_env.schema.layout_hash,
        config_hash=bundle_env.config_hash,
        num_scale=NUM_SCALE,
        calendar=bundle_env.calendar,
        char_col_defaults=char_defs,
        global_col_defaults=global_defs,
        const_pool=pool.build(),
        functions=all_funcs,
        premises=tuple(premises),
        targets=tuple(targets),
        tiers=tuple(tiers),
        memo_tables=memo_tables,
        py_escapes=tuple(
            bundle_env.py_escapes[k] for k in sorted(bundle_env.py_escapes)
        ),
        sinks=tuple(bundle_env.sinks[k] for k in sorted(bundle_env.sinks)),
        fingerprints=tuple(fingerprints),
    )
    return CompiledProgram(
        artifact=artifact,
        fn_index=fn_index,
        blockers=blockers,
        rule_py_fn_ids=MappingProxyType(rule_py_ids),
    )
