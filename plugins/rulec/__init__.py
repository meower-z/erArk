"""Domain-free restricted-Python rule compiler and bytecode codec."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
)
from plugins.rulec._lower_ops import ConstPoolBuilder
from plugins.rulec.codec import (
    CodecError,
    decode_program,
    decode_program_json,
    encode_program,
    encode_program_json,
)
from plugins.rulec.deps import (
    analyze_dependencies,
    build_memo_tables,
    build_req_mask,
    classify_read_set,
    estimate_op_cost,
)
from plugins.rulec.env import (
    AccessorKind,
    AccessorPattern,
    ColumnMeta,
    CompileEnv,
    SchemaSnapshot,
)
from plugins.rulec.fingerprint import (
    check_function_live,
    check_program_guards,
    fingerprint_function,
    is_keyed_random_active,
)
from plugins.rulec.frontend import ParsedFunc, parse_function
from plugins.rulec.ir import (
    ABI_VERSION,
    COL_ABSENT,
    COL_INLINE,
    COL_SPILLED,
    CalendarConfig,
    CmpOp,
    ConstPool,
    DepClass,
    EMPTY_MASK,
    FuncFingerprint,
    FuncIR,
    Instr,
    MAGIC,
    MAX_REGS,
    MemoInvalidationTables,
    NO_COMPILED_FN,
    NUM_SCALE,
    Opcode,
    PROGRAM_FORMAT_VERSION,
    PremiseDesc,
    ProgramArtifact,
    PyEscapeSpec,
    ReadSet,
    SinkSpec,
    TargetSpec,
    TierSpec,
    ValType,
    YieldReason,
)
from plugins.rulec.lower import lower_function

__all__ = [
    "ABI_VERSION",
    "AccessorKind",
    "AccessorPattern",
    "BlockerDiagnostic",
    "COL_ABSENT",
    "COL_INLINE",
    "COL_SPILLED",
    "CalendarConfig",
    "CmpOp",
    "CodecError",
    "ColumnMeta",
    "CompileBlockerError",
    "CompileEnv",
    "CompiledProgram",
    "ConstPool",
    "DepClass",
    "EMPTY_MASK",
    "FuncFingerprint",
    "FuncIR",
    "Instr",
    "MAGIC",
    "MAX_REGS",
    "MemoInvalidationTables",
    "NO_COMPILED_FN",
    "NUM_SCALE",
    "Opcode",
    "PROGRAM_FORMAT_VERSION",
    "ParsedFunc",
    "PremiseDesc",
    "ProgramArtifact",
    "PyEscapeSpec",
    "ReadSet",
    "SchemaSnapshot",
    "SinkSpec",
    "TargetSpec",
    "TierSpec",
    "ValType",
    "YieldReason",
    "analyze_dependencies",
    "build_memo_tables",
    "build_req_mask",
    "check_function_live",
    "check_program_guards",
    "classify_read_set",
    "compile_bundle",
    "decode_program",
    "decode_program_json",
    "encode_program",
    "encode_program_json",
    "estimate_op_cost",
    "fingerprint_function",
    "is_keyed_random_active",
    "parse_function",
]


@dataclass(frozen=True, slots=True)
class CompiledProgram:
    """Compiled rule bundle with lookup indices, blockers, and serialization."""

    artifact: ProgramArtifact
    fn_index: Mapping[str, int]
    blockers: Mapping[str, tuple[BlockerDiagnostic, ...]]

    def function(self, name: str) -> FuncIR:
        """Return the compiled FuncIR for rule name."""
        return self.artifact.functions[self.fn_index[name]]

    def to_bytes(self) -> bytes:
        """Encode the underlying ProgramArtifact as canonical ERAR binary."""
        return encode_program(self.artifact)

    def to_json(self) -> str:
        """Encode the underlying ProgramArtifact as debug JSON."""
        return encode_program_json(self.artifact)


def _encode_col_default(meta: ColumnMeta, pool: ConstPoolBuilder) -> int:
    val = meta.default
    if val is None:
        return 0
    kind = meta.kind.lower()
    if kind == "bool":
        return 1 if val else 0
    if (
        kind == "num"
        and isinstance(val, (int, float))
        and not isinstance(val, bool)
    ):
        return val * NUM_SCALE if type(val) is int else round(val * NUM_SCALE)
    if kind == "enum" and isinstance(val, str):
        return pool.add_symbol(val) + 1
    if isinstance(val, (int, bool)):
        return int(val)
    return 0


def _build_col_defaults(
    cols: Iterable[ColumnMeta], pool: ConstPoolBuilder
) -> tuple[int, ...]:
    items = list(cols)
    if not items:
        return ()
    out = [0] * (max(m.slot_id for m in items) + 1)
    for meta in items:
        out[meta.slot_id] = _encode_col_default(meta, pool)
    return tuple(out)


def compile_bundle(
    rules: Mapping[str, Callable[..., object]],
    env: CompileEnv,
    *,
    targets: Sequence[TargetSpec] = (),
    tiers: Sequence[TierSpec] = (),
    premise_order: Sequence[str] = (),
    strict: bool = False,
) -> CompiledProgram:
    """Compile a mapping of named Python rules into a CompiledProgram."""
    ordered = list(rules.items())
    fn_index: dict[str, int] = {}
    for fn_id, (name, fn) in enumerate(ordered):
        fn_index[name] = fn_id
        env.rule_names[name] = fn_id
        env.rule_by_callable[fn] = name
    for prem_id, rname in enumerate(premise_order):
        env.premise_ids[rname] = prem_id
    pool = ConstPoolBuilder()
    for tid in sorted(env.const_tables):
        pool.add_const_table(tid, env.const_tables[tid])
    raw_funcs: list[FuncIR] = []
    blockers: dict[str, tuple[BlockerDiagnostic, ...]] = {}
    fingerprints: list[FuncFingerprint] = []
    for fn_id, (name, fn) in enumerate(ordered):
        fingerprints.append(
            fingerprint_function(
                fn,
                fn_id=fn_id,
                layout_hash=env.schema.layout_hash,
                config_hash=env.config_hash,
                registry_key=name,
            )
        )
        try:
            parsed = parse_function(fn, env, name=name)
            fir = lower_function(parsed, env, pool, fn_id)
        except CompileBlockerError as exc:
            if strict:
                raise
            blockers[name] = exc.diagnostics
            fir = FuncIR(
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
        raw_funcs.append(fir)
    analyzed = analyze_dependencies(raw_funcs, env.py_escapes)
    char_defs = _build_col_defaults(env.schema.char_columns.values(), pool)
    global_defs = _build_col_defaults(env.schema.global_columns.values(), pool)
    premises: list[PremiseDesc] = []
    for prem_id, rname in enumerate(premise_order):
        fir = analyzed[fn_index[rname]]
        wire_fn = NO_COMPILED_FN if fir.is_cold else fir.fn_id
        premises.append(
            PremiseDesc(
                prem_id=prem_id,
                fn_id=wire_fn,
                py_fn_id=fir.py_fn_id,
                dep_class=fir.dep_class,
            )
        )
    memo_tables = build_memo_tables(
        premises,
        analyzed,
        char_col_count=len(char_defs),
        global_col_count=len(global_defs),
        calendar=env.calendar,
        target_col_slot=env.target_col_slot,
        target_col_is_row_index=env.target_col_is_row_index,
        room_col_slot=env.room_col_slot,
        primary_int_key=env.primary_int_key,
    )
    artifact = ProgramArtifact(
        format_version=PROGRAM_FORMAT_VERSION,
        abi_version=ABI_VERSION,
        layout_hash=env.schema.layout_hash,
        config_hash=env.config_hash,
        num_scale=NUM_SCALE,
        calendar=env.calendar,
        char_col_defaults=char_defs,
        global_col_defaults=global_defs,
        const_pool=pool.build(),
        functions=analyzed,
        premises=tuple(premises),
        targets=tuple(targets),
        tiers=tuple(tiers),
        memo_tables=memo_tables,
        py_escapes=tuple(env.py_escapes[k] for k in sorted(env.py_escapes)),
        sinks=tuple(env.sinks[k] for k in sorted(env.sinks)),
        fingerprints=tuple(fingerprints),
    )
    return CompiledProgram(
        artifact=artifact, fn_index=fn_index, blockers=blockers
    )
