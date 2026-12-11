"""视图别名控制流隔离、单次求值、表族符号编码、前提直降 F64 与 pick 编译测试。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any

from Script.Kernel import schema
from Script.Kernel.world import World
from tests.fast.base import FastTestCase
from plugins.rulec import (
    AccessorKind,
    AccessorPattern,
    ColumnMeta,
    CompileBlockerError,
    CompileEnv,
    Opcode,
    PyEscapeSpec,
    ReadSet,
    SchemaSnapshot,
    TargetSpec,
    TierSpec,
    ValType,
    build_req_mask,
    check_program_guards,
    compile_bundle,
)
from plugins.rulec._frontend_inline import resolve_local_import
from plugins.rulec.compile_pick import (
    build_host_callbacks,
    collect_enum_symbols,
    compile_pick_manifest,
    write_pick_artifacts,
)
import ast


def _build_env() -> CompileEnv:
    """构造含结构体、全局列、表族、向量列与定点原语的测试编译环境。"""
    snap = SchemaSnapshot(
        layout_hash=0x1234,
        char_columns={
            ("stats", "hp"): ColumnMeta(0, "character", "stats", "hp", "int"),
            ("stats", "mp"): ColumnMeta(
                1, "character", "stats", "mp", "num", scale=10_000
            ),
            ("stats", "tag"): ColumnMeta(
                2, "character", "stats", "tag", "enum", default="idle"
            ),
            ("stats", "vec"): ColumnMeta(3, "character", "stats", "vec", "vec"),
            ("stats", "target"): ColumnMeta(
                4, "character", "stats", "target", "int"
            ),
            ("fam_tbl", "slot"): ColumnMeta(
                5, "character", "fam_tbl", "slot", "int"
            ),
        },
        global_columns={
            ("world", "ts"): ColumnMeta(0, "global", "world", "ts", "time"),
            ("world", "flag"): ColumnMeta(1, "global", "world", "flag", "int"),
        },
        char_families={},
        global_families={},
        char_bags=frozenset(),
        global_bags=frozenset(),
    )
    return CompileEnv(
        schema=snap,
        accessors={
            "view_a.of": AccessorPattern(
                "view_a.of",
                AccessorKind.CHAR_STRUCT,
                table="stats",
                row_arg_index=0,
            ),
            "view_b.of": AccessorPattern(
                "view_b.of", AccessorKind.GLOBAL_STRUCT, table="world"
            ),
            "fam.of": AccessorPattern(
                "fam.of",
                AccessorKind.CHAR_FAMILY,
                table="fam_tbl",
                row_arg_index=0,
                py_fn_id=10,
                read_only=True,
                return_type=ValType.INT,
                declared_read_set=ReadSet(self_cols=frozenset((5,))),
            ),
            "fam.get": AccessorPattern(
                "fam.get",
                AccessorKind.PY_ESCAPE,
                py_fn_id=10,
                read_only=True,
                return_type=ValType.INT,
                declared_read_set=ReadSet(self_cols=frozenset((5,))),
            ),
            "fam_untracked.of": AccessorPattern(
                "fam_untracked.of",
                AccessorKind.CHAR_FAMILY,
                table="ghost_tbl",
                row_arg_index=0,
                py_fn_id=11,
                read_only=True,
                return_type=ValType.INT,
                declared_read_set=ReadSet(global_cols=frozenset((1,))),
            ),
            "vec_col.get": AccessorPattern(
                "vec_col.get",
                AccessorKind.CHAR_COL,
                table="stats",
                field_arg_index=1,
                row_arg_index=0,
                reject_kinds=frozenset(("vec",)),
            ),
            "gcol.get": AccessorPattern(
                "gcol.get",
                AccessorKind.GLOBAL_COL,
                table="world",
                field_arg_index=0,
                reject_kinds=frozenset(("time",)),
            ),
            "fx.from_int": AccessorPattern(
                "fx.from_int", AccessorKind.FIXED_OP, fixed_op="from_int"
            ),
            "fx.to_float": AccessorPattern(
                "fx.to_float", AccessorKind.FIXED_OP, fixed_op="to_float"
            ),
            "act.target": AccessorPattern(
                "act.target",
                AccessorKind.REF_ROW,
                table="stats",
                field="target",
                row_arg_index=0,
                is_target_ref=True,
            ),
        },
        py_escapes={
            10: PyEscapeSpec(
                10,
                "tests.fast.test_rulec_views_and_pick._dummy_escape",
                read_only=True,
                read_set=ReadSet(self_cols=frozenset((5,))),
            ),
            11: PyEscapeSpec(
                11,
                "tests.fast.test_rulec_views_and_pick._dummy_escape",
                read_only=True,
                read_set=ReadSet(global_cols=frozenset((1,))),
            ),
            12: PyEscapeSpec(
                12,
                "tests.fast.test_rulec_views_and_pick._dummy_escape",
                read_only=True,
            ),
        },
        vec_read_py_fn_id=12,
    )


def _dummy_escape(*args: int) -> int:
    return sum(args)


view_a = SimpleNamespace(of=lambda cid: {"hp": cid, "mp": cid, "tag": "idle"})
view_b = SimpleNamespace(of=lambda: {"flag": 1, "ts": 0})
fam = SimpleNamespace(of=lambda cid: {"k": cid}, get=lambda cid, k: cid)
fam_untracked = SimpleNamespace(of=lambda cid: {"k": cid})
vec_col = SimpleNamespace(get=lambda cid, f: (0,))
gcol = SimpleNamespace(get=lambda f: 0)
fx = SimpleNamespace(
    from_int=lambda x: x * 10_000, to_float=lambda x: x / 10_000.0
)
act = SimpleNamespace(target=lambda cid: cid)


@dataclass(frozen=True)
class _MiniManifest:
    env: CompileEnv
    rules: Mapping[str, Callable[..., object]]
    premise_order: tuple[str, ...]
    target_premise_names: tuple[str, ...]
    gate_premise_names: tuple[str, ...]
    target_names: tuple[str, ...]
    targets: tuple[TargetSpec, ...]
    tiers: tuple[TierSpec, ...]
    config_hash: int = 7


class RulecViewsAndPickTest(FastTestCase):
    """覆盖视图别名控制流与求值序、表族符号编码、前提直降 F64 与 pick 编译工具。"""

    def test_view_alias_branch_isolation_and_stale_local_removal(self) -> None:
        env = _build_env()

        def branch_leak(cid: int) -> int:
            v: Any = 0
            if cid > 0:
                v = view_a.of(cid)
            return v["hp"]

        with self.assertRaises(CompileBlockerError):
            compile_bundle({"r": branch_leak}, env, strict=True)

        def stale_local(cid: int) -> int:
            v = 123
            v = view_a.of(cid)
            return v

        with self.assertRaises(CompileBlockerError):
            compile_bundle({"r": stale_local}, env, strict=True)

        def branch_merge(cid: int) -> int:
            if cid > 0:
                v = view_a.of(cid)
            else:
                v = view_a.of(act.target(cid))
            return v["hp"]

        prog = compile_bundle({"r": branch_merge}, env, strict=True)
        rs = prog.function("r").read_set
        self.assertTrue(rs.scans_roster)

    def test_view_alias_captures_row_once_at_binding(self) -> None:
        env = _build_env()

        def helper(cid: int) -> int:
            return cid + 1

        def capture_once(cid: int) -> int:
            v = view_a.of(helper(cid))
            cid = 999
            return v["hp"] + v["hp"]

        prog = compile_bundle(
            {"helper": helper, "r": capture_once}, env, strict=True
        )
        ops = [ins.op for ins in prog.function("r").instructions]
        self.assertEqual(ops.count(Opcode.CALL_RULE), 1)
        self.assertEqual(ops.count(Opcode.LD_CHAR), 2)

    def test_relative_local_import_uses_module_package(self) -> None:
        node = ast.parse("from .ir import ValType").body[0]
        assert isinstance(node, ast.ImportFrom)
        lc: dict[str, object] = {}
        ok = resolve_local_import(
            node, "plugins.rulec.frontend", lc, lambda obj: obj
        )
        self.assertTrue(ok)
        self.assertIs(lc["ValType"], ValType)

        pkg_node = ast.parse("from .ir import Opcode").body[0]
        assert isinstance(pkg_node, ast.ImportFrom)
        lc2: dict[str, object] = {}
        ok2 = resolve_local_import(
            pkg_node, "plugins.rulec", lc2, lambda obj: obj
        )
        self.assertTrue(ok2)
        self.assertIs(lc2["Opcode"], Opcode)

    def test_char_family_symbol_parity_and_non_self_deps(self) -> None:
        env = _build_env()

        def via_sub(cid: int) -> int:
            return fam.of(cid)["k"]

        def via_call(cid: int) -> int:
            return fam.get(cid, "k")

        prog = compile_bundle(
            {"sub": via_sub, "call": via_call}, env, strict=True
        )
        self.assertEqual(prog.artifact.const_pool.symbols[0], "k")
        sub_ldis = [
            ins.imm
            for ins in prog.function("sub").instructions
            if ins.op is Opcode.LDI
        ]
        call_ldis = [
            ins.imm
            for ins in prog.function("call").instructions
            if ins.op is Opcode.LDI
        ]
        self.assertEqual(sub_ldis, [0])
        self.assertEqual(call_ldis, [0])

        def dyn_key(cid: int) -> int:
            k = "k" if cid > 0 else "m"
            return fam.get(cid, k)

        with self.assertRaises(CompileBlockerError):
            compile_bundle({"dyn": dyn_key}, env, strict=True)

        def other_row_family(cid: int) -> int:
            return fam.of(act.target(cid))["k"]

        def untracked_other_row(cid: int) -> int:
            return fam_untracked.of(act.target(cid))["k"]

        p_dep = compile_bundle(
            {"ref_f": other_row_family, "untr": untracked_other_row},
            env,
            strict=True,
        )
        self.assertIn(5, p_dep.function("ref_f").read_set.ref_cols)
        self.assertTrue(p_dep.function("untr").read_set.has_untracked_escape)

    def test_fixed_op_and_reject_kinds_guards(self) -> None:
        env = _build_env()

        def bad_fixed_float(cid: int) -> float:
            return fx.to_float(1.5)

        def bad_fixed_enum(cid: int) -> int:
            return fx.from_int(view_a.of(cid)["tag"])

        def bad_global_time(cid: int) -> int:
            return gcol.get("ts")

        def bad_vec_sub(cid: int) -> int:
            return vec_col.get(cid, "vec")[0]

        for name, fn in (
            ("f", bad_fixed_float),
            ("e", bad_fixed_enum),
            ("g", bad_global_time),
            ("v", bad_vec_sub),
        ):
            with self.subTest(name=name):
                with self.assertRaises(CompileBlockerError):
                    compile_bundle({name: fn}, env, strict=True)

    def test_premise_direct_f64_override_and_compile_pick_callbacks(
        self,
    ) -> None:
        env = _build_env()

        def prem_int(cid: int) -> int:
            return view_a.of(cid)["hp"]

        def zero_arg() -> int:
            return 7

        def two_arg(cid: int, delta: int) -> int:
            return cid + delta

        manifest = _MiniManifest(
            env=env,
            rules={"p0": prem_int, "z0": zero_arg, "m2": two_arg},
            premise_order=("p0",),
            target_premise_names=("p0",),
            gate_premise_names=(),
            target_names=("t0",),
            targets=(
                TargetSpec(0, 1, 0, build_req_mask((0,)), (0,), 1.0, 1.0),
            ),
            tiers=(TierSpec(0, (0,), 10.0),),
        )
        report = compile_pick_manifest(manifest, strict=True)
        prog = report.program
        self.assertEqual(len(prog.artifact.functions), 3)
        self.assertEqual(prog.function("p0").return_type, ValType.F64)
        self.assertEqual(
            prog.artifact.premises[0].fn_id, prog.function("p0").fn_id
        )
        mask, reasons = check_program_guards(
            prog.artifact.fingerprints,
            live_callables={prog.function("p0").fn_id: lambda cid: 99.0},
            layout_hash=prog.artifact.layout_hash,
            config_hash=prog.artifact.config_hash,
        )
        self.assertTrue(mask & (1 << prog.artifact.premises[0].fn_id))
        self.assertTrue(reasons)

        cbs = build_host_callbacks(
            prog,
            manifest.rules,
            row_to_cid=lambda r: r + 100,
        )
        self.assertEqual(cbs[prog.rule_py_fn_ids["z0"]](), 7)
        self.assertEqual(cbs[prog.rule_py_fn_ids["m2"]](2, 5), 107)
        cbs_raw = build_host_callbacks(
            prog,
            manifest.rules,
            row_to_cid=lambda r: r + 100,
            arg0_is_row=False,
        )
        self.assertEqual(cbs_raw[prog.rule_py_fn_ids["m2"]](2, 5), 7)
        self.assertIn("idle", collect_enum_symbols(env, prog))

        with tempfile.TemporaryDirectory() as tmp:
            bpath = Path(tmp) / "rulebook.bin"
            jpath = Path(tmp) / "rulebook.json"
            write_pick_artifacts(report, bpath, json_path=jpath)
            self.assertEqual(bpath.read_bytes(), report.erar_bytes)
            self.assertTrue(jpath.read_text(encoding="utf-8").startswith("{"))

    def test_empty_journal_raw_feed_is_aligned_readonly(self) -> None:
        reg = schema.Schema()
        w = World(reg)
        j = w.journal
        mv = j.raw_feed
        self.assertEqual(len(mv), 0)
        self.assertTrue(mv.readonly)
        self.assertEqual(mv.format, "q")
        self.assertEqual(mv.itemsize, 8)
