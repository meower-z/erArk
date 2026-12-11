"""领域无关的决策目标规则集打包编译、产物写出与宿主回调构造入口。"""

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import importlib
import os
from pathlib import Path
import tempfile
from types import MappingProxyType
from typing import Protocol

from plugins.rulec._bundle import CompiledProgram, compile_bundle
from plugins.rulec.codec import decode_program, encode_program_json
from plugins.rulec.env import CompileEnv
from plugins.rulec.ir import TargetSpec, TierSpec, ValType

__all__ = (
    "PickCompileReport",
    "PickManifestProto",
    "build_host_callbacks",
    "collect_enum_symbols",
    "compile_pick_manifest",
    "write_pick_artifacts",
)


class PickManifestProto(Protocol):
    """决策目标与前提清单的领域无关鸭子类型协议。"""

    @property
    def env(self) -> CompileEnv: ...

    @property
    def rules(self) -> Mapping[str, Callable[..., object]]: ...

    @property
    def premise_order(self) -> tuple[str, ...]: ...

    @property
    def target_premise_names(self) -> tuple[str, ...]: ...

    @property
    def gate_premise_names(self) -> tuple[str, ...]: ...

    @property
    def target_names(self) -> tuple[str, ...]: ...

    @property
    def targets(self) -> tuple[TargetSpec, ...]: ...

    @property
    def tiers(self) -> tuple[TierSpec, ...]: ...

    @property
    def config_hash(self) -> int: ...


@dataclass(frozen=True, slots=True)
class PickCompileReport:
    """决策目标规则集编译结果与原生/冷路径覆盖统计摘要。"""

    program: CompiledProgram
    erar_bytes: bytes
    target_count: int
    tier_count: int
    target_premise_count: int
    target_native_count: int
    target_cold_count: int
    gate_premise_count: int
    gate_native_count: int
    gate_cold_count: int
    native_target_premises: tuple[str, ...]
    cold_target_premises: tuple[str, ...]
    native_gate_premises: tuple[str, ...]
    cold_gate_premises: tuple[str, ...]
    dep_class_counts: Mapping[str, int]
    blocker_counts: Mapping[str, int]


def compile_pick_manifest(
    manifest: PickManifestProto, *, strict: bool = False
) -> PickCompileReport:
    """编译声明式目标/前提清单，校验 ERAR 往返并返回覆盖统计报告。"""
    prog = compile_bundle(
        manifest.rules,
        manifest.env,
        targets=manifest.targets,
        tiers=manifest.tiers,
        premise_order=manifest.premise_order,
        strict=strict,
    )
    erar = prog.to_bytes()
    decoded = decode_program(erar)
    if (
        decoded.layout_hash != prog.artifact.layout_hash
        or len(decoded.targets) != len(manifest.targets)
        or len(decoded.tiers) != len(manifest.tiers)
        or len(decoded.premises) != len(manifest.premise_order)
    ):
        raise ValueError("ERAR round-trip verification failed")
    t_native = tuple(
        p for p in manifest.target_premise_names if not prog.function(p).is_cold
    )
    t_cold = tuple(
        p for p in manifest.target_premise_names if prog.function(p).is_cold
    )
    g_native = tuple(
        p for p in manifest.gate_premise_names if not prog.function(p).is_cold
    )
    g_cold = tuple(
        p for p in manifest.gate_premise_names if prog.function(p).is_cold
    )
    dep_counts = Counter(prog.function(p).dep_class.name for p in t_native)
    blk_counts: Counter[str] = Counter()
    for p in dict.fromkeys((*t_cold, *g_cold)):
        for diag in prog.blockers.get(p, ()):
            blk_counts[diag.code] += 1
    return PickCompileReport(
        program=prog,
        erar_bytes=erar,
        target_count=len(manifest.targets),
        tier_count=len(manifest.tiers),
        target_premise_count=len(manifest.target_premise_names),
        target_native_count=len(t_native),
        target_cold_count=len(t_cold),
        gate_premise_count=len(manifest.gate_premise_names),
        gate_native_count=len(g_native),
        gate_cold_count=len(g_cold),
        native_target_premises=t_native,
        cold_target_premises=t_cold,
        native_gate_premises=g_native,
        cold_gate_premises=g_cold,
        dep_class_counts=MappingProxyType(dict(sorted(dep_counts.items()))),
        blocker_counts=MappingProxyType(dict(sorted(blk_counts.items()))),
    )


def _write_atomic(path: Path, data: bytes) -> None:
    """通过同目录临时文件与原子替换写出字节文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_pick_artifacts(
    report: PickCompileReport,
    bin_path: str | Path,
    *,
    json_path: str | Path | None = None,
) -> Path:
    """将 ERAR 二进制规则包及可选调试 JSON 原子写入磁盘。"""
    out = Path(bin_path)
    _write_atomic(out, report.erar_bytes)
    if json_path is not None:
        jout = Path(json_path)
        _write_atomic(
            jout, encode_program_json(report.program.artifact).encode("utf-8")
        )
    return out


def _import_qualname(qualname: str) -> Callable[..., object]:
    """按 module.attr 全限定名动态导入只读宿主逃逸函数。"""
    mod_name, attr_name = qualname.rsplit(".", 1)
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr_name)
    if not callable(obj):
        raise TypeError(f"resolved escape {qualname!r} is not callable")
    return obj


def _coerce_rule_return(val: object, ret_type: ValType) -> object:
    """按 FuncIR.return_type 规范化规则宿主回调返回值，避免 F64 寄存器读入整数位。"""
    if ret_type is ValType.F64:
        if val is None:
            return 0.0
        if isinstance(val, (bool, int, float)):
            return float(val)
    elif ret_type is ValType.BOOL and isinstance(val, (bool, int, float)):
        return 1 if val else 0
    return val


def build_host_callbacks(
    program: CompiledProgram,
    rules: Mapping[str, Callable[..., object]],
    *,
    row_to_cid: Callable[[int], int],
    escape_resolver: (
        Callable[[str, tuple[str, ...]], Callable[..., object] | None] | None
    ) = None,
    arg0_is_row: bool = True,
) -> dict[int, Callable[..., object]]:
    """为 VmEngine 构造完整只读宿主回调表，涵盖声明式逃逸与冷规则回退。"""
    symbols = program.artifact.const_pool.symbols
    callbacks: dict[int, Callable[..., object]] = {}
    for spec in program.artifact.py_escapes:
        resolved = (
            escape_resolver(spec.qualname, symbols)
            if escape_resolver is not None
            else None
        )
        callbacks[spec.py_fn_id] = (
            resolved
            if resolved is not None
            else _import_qualname(spec.qualname)
        )
    for rname, py_id in program.rule_py_fn_ids.items():
        fn = rules.get(rname)
        if fn is None:
            continue
        ret_vt = program.function(rname).return_type
        needs_coerce = ret_vt in (ValType.F64, ValType.BOOL)
        if not arg0_is_row and not needs_coerce:
            callbacks[py_id] = fn
            continue

        def _wrap(
            *args: int,
            _fn: Callable[..., object] = fn,
            _r2c: Callable[[int], int] = row_to_cid,
            _arg0_is_row: bool = arg0_is_row,
            _ret_vt: ValType = ret_vt,
        ) -> object:
            res = (
                _fn()
                if not args
                else (
                    _fn(_r2c(args[0]), *args[1:])
                    if _arg0_is_row
                    else _fn(*args)
                )
            )
            return _coerce_rule_return(res, _ret_vt)

        callbacks[py_id] = _wrap
    return callbacks


def collect_enum_symbols(
    env: CompileEnv, program: CompiledProgram
) -> tuple[str, ...]:
    """按确定性顺序收集模式枚举默认值与常量池中的全部字符串符号。"""
    seen: dict[str, None] = {}
    for cols in (
        env.schema.char_columns.values(),
        env.schema.global_columns.values(),
    ):
        for meta in sorted(cols, key=lambda m: m.slot_id):
            if meta.kind.lower() == "enum" and type(meta.default) is str:
                seen[meta.default] = None
    for sym in program.artifact.const_pool.symbols:
        seen[sym] = None
    return tuple(seen)
