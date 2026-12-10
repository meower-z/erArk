"""Domain-free restricted-Python rule compiler and bytecode codec."""

from collections.abc import Callable, Mapping, Sequence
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
    CmpOp,
    ConstPool,
    DepClass,
    FuncFingerprint,
    FuncIR,
    Instr,
    MAGIC,
    MAX_REGS,
    NUM_SCALE,
    Opcode,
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
    "CmpOp",
    "CodecError",
    "ColumnMeta",
    "CompileBlockerError",
    "CompileEnv",
    "CompiledProgram",
    "ConstPool",
    "DepClass",
    "FuncFingerprint",
    "FuncIR",
    "Instr",
    "MAGIC",
    "MAX_REGS",
    "NUM_SCALE",
    "Opcode",
    "ParsedFunc",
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
        """Encode the underlying ProgramArtifact as binary rulebook.bin."""
        return encode_program(self.artifact)

    def to_json(self) -> str:
        """Encode the underlying ProgramArtifact as debug JSON."""
        return encode_program_json(self.artifact)


def compile_bundle(
    rules: Mapping[str, Callable[..., object]],
    env: CompileEnv,
    *,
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
    premise_fn_ids = tuple(fn_index[rname] for rname in premise_order)
    artifact = ProgramArtifact(
        abi_version=ABI_VERSION,
        layout_hash=env.schema.layout_hash,
        config_hash=env.config_hash,
        num_scale=NUM_SCALE,
        const_pool=pool.build(),
        functions=analyzed,
        tiers=tuple(tiers),
        py_escapes=tuple(env.py_escapes[k] for k in sorted(env.py_escapes)),
        sinks=tuple(env.sinks[k] for k in sorted(env.sinks)),
        fingerprints=tuple(fingerprints),
        premise_fn_ids=premise_fn_ids,
    )
    return CompiledProgram(
        artifact=artifact, fn_index=fn_index, blockers=blockers
    )
