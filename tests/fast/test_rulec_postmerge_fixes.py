"""针对 rulec 合并后七项审查问题（#1677–#1683）的回归测试。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import inspect
import linecache
import textwrap
from types import SimpleNamespace

from plugins.rulec import (
    AccessorKind,
    AccessorPattern,
    ColumnMeta,
    CompileBlockerError,
    CompileEnv,
    DepClass,
    Opcode,
    PyEscapeSpec,
    ReadSet,
    SchemaSnapshot,
    TargetSpec,
    TierSpec,
    ValType,
    build_req_mask,
    compile_bundle,
)
from plugins.rulec._lower_cfg import LoopFrame
from plugins.rulec._lower_views import ViewAlias, bind_view_alias
from plugins.rulec.compile_pick import (
    build_host_callbacks,
    compile_pick_manifest,
)
from tests.fast.base import FastTestCase

GLOBAL_SHADOW = 999


def _dummy_escape(*args: int) -> int:
    return sum(args)


def _sum_const(cid: int, vals: tuple[int, ...]) -> int:
    acc = cid
    for v in vals:
        acc += v
    return acc


def _make_env() -> CompileEnv:
    """构造含表族、行参数逃逸与结构体视图的测试编译环境。"""
    snap = SchemaSnapshot(
        layout_hash=0x5678,
        char_columns={
            ("stats", "hp"): ColumnMeta(0, "character", "stats", "hp", "int"),
            ("stats", "target"): ColumnMeta(
                1, "character", "stats", "target", "int"
            ),
            ("fam_col", "slot"): ColumnMeta(
                5, "character", "fam_col", "slot", "int"
            ),
        },
        global_columns={
            ("world", "flag"): ColumnMeta(1, "global", "world", "flag", "int"),
        },
        char_families={"fam_only": 0},
        global_families={},
        char_bags=frozenset(),
        global_bags=frozenset(),
    )
    env = CompileEnv(
        schema=snap,
        accessors={
            "view_a.of": AccessorPattern(
                "view_a.of",
                AccessorKind.CHAR_STRUCT,
                table="stats",
                row_arg_index=0,
            ),
            "fam.of": AccessorPattern(
                "fam.of",
                AccessorKind.CHAR_FAMILY,
                table="fam_only",
                row_arg_index=0,
                py_fn_id=10,
                read_only=True,
                return_type=ValType.INT,
                declared_read_set=ReadSet(self_cols=frozenset((5,))),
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
                "tests.fast.test_rulec_postmerge_fixes._dummy_escape",
                read_only=True,
                read_set=ReadSet(self_cols=frozenset((5,))),
            ),
        },
    )
    env.bind_py_escape(
        "esc_notbl.get",
        "tests.fast.test_rulec_postmerge_fixes._dummy_escape",
        read_only=True,
        read_set=ReadSet(self_cols=frozenset((5,))),
        row_arg_index=0,
    )
    env.bind_py_escape(
        "esc_fam.get",
        "tests.fast.test_rulec_postmerge_fixes._dummy_escape",
        read_only=True,
        read_set=ReadSet(self_cols=frozenset((5,))),
        table="fam_only",
        row_arg_index=0,
    )
    env.bind_py_escape(
        "esc_untracked.get",
        "tests.fast.test_rulec_postmerge_fixes._dummy_escape",
        read_only=True,
        read_set=ReadSet(global_cols=frozenset((1,))),
        table="fam_only",
        row_arg_index=0,
    )
    return env


view_a = SimpleNamespace(of=lambda cid: {"hp": cid, "target": cid})
fam = SimpleNamespace(of=lambda *args: args[0] if len(args) > 1 else {"k": 1})
act = SimpleNamespace(target=lambda cid: cid)
esc_notbl = SimpleNamespace(get=lambda cid, key: cid)
esc_fam = SimpleNamespace(get=lambda cid, key: cid)
esc_untracked = SimpleNamespace(get=lambda cid, key: cid)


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
    config_hash: int = 11


class RulecPostmergeFixesTest(FastTestCase):
    """覆盖合并后七项审查发现（I01–I07）的回归测试集。"""

    def test_i01_char_family_direct_call_assign_and_binop_hoist(self) -> None:
        env = _make_env()

        def assign_direct(cid: int) -> int:
            v = fam.of(cid, "k")
            return v + 1

        def hoist_direct(cid: int) -> int:
            return fam.of(cid, "k") + _sum_const(cid, (1, 2))

        def view_alias_still_works(cid: int) -> int:
            v = fam.of(cid)
            return v["k"]

        def direct_other_row(cid: int) -> int:
            v = fam.of(act.target(cid), "k")
            return v + 1

        prog = compile_bundle(
            {
                "assign_direct": assign_direct,
                "hoist_direct": hoist_direct,
                "view_alias": view_alias_still_works,
                "direct_other": direct_other_row,
            },
            env,
            strict=True,
        )
        ops_assign = [
            ins.op for ins in prog.function("assign_direct").instructions
        ]
        self.assertIn(Opcode.CALLPY, ops_assign)
        self.assertIn(Opcode.IADD, ops_assign)
        ops_hoist = [
            ins.op for ins in prog.function("hoist_direct").instructions
        ]
        self.assertIn(Opcode.CALLPY, ops_hoist)
        self.assertIn(
            Opcode.CALLPY,
            [ins.op for ins in prog.function("view_alias").instructions],
        )
        self.assertEqual(prog.function("direct_other").dep_class, DepClass.PAIR)
        self.assertIn(5, prog.function("direct_other").read_set.ref_cols)

    def test_i02_py_escape_row_tracking_without_char_column_entry(self) -> None:
        env = _make_env()

        def self_notbl(cid: int) -> int:
            return esc_notbl.get(cid, "k")

        def ref_notbl(cid: int) -> int:
            return esc_notbl.get(act.target(cid), "k")

        def player_notbl(cid: int) -> int:
            return esc_notbl.get(0, "k")

        def unknown_notbl(cid: int) -> int:
            return esc_notbl.get(cid + 1, "k")

        def ref_fam(cid: int) -> int:
            return esc_fam.get(act.target(cid), "k")

        def ref_untracked(cid: int) -> int:
            return esc_untracked.get(act.target(cid), "k")

        prog = compile_bundle(
            {
                "self_notbl": self_notbl,
                "ref_notbl": ref_notbl,
                "player_notbl": player_notbl,
                "unknown_notbl": unknown_notbl,
                "ref_fam": ref_fam,
                "ref_untracked": ref_untracked,
            },
            env,
            strict=True,
        )
        self.assertEqual(prog.function("self_notbl").dep_class, DepClass.SELF)
        self.assertEqual(prog.function("ref_notbl").dep_class, DepClass.PAIR)
        self.assertIn(5, prog.function("ref_notbl").read_set.ref_cols)
        self.assertEqual(prog.function("player_notbl").dep_class, DepClass.PAIR)
        self.assertIn(5, prog.function("player_notbl").read_set.player_cols)
        self.assertEqual(
            prog.function("unknown_notbl").dep_class, DepClass.UNCACHEABLE
        )
        self.assertTrue(prog.function("unknown_notbl").read_set.scans_roster)
        self.assertEqual(prog.function("ref_fam").dep_class, DepClass.PAIR)
        self.assertIn(5, prog.function("ref_fam").read_set.ref_cols)
        self.assertEqual(
            prog.function("ref_untracked").dep_class, DepClass.UNCACHEABLE
        )
        self.assertTrue(
            prog.function("ref_untracked").read_set.has_untracked_escape
        )

    def test_i03_view_alias_protocol_and_loop_frame_typed(self) -> None:
        sig = inspect.signature(bind_view_alias)
        self.assertIsNot(sig.parameters["ctx"].annotation, object)
        self.assertNotEqual(str(sig.parameters["ctx"].annotation), "typing.Any")
        self.assertEqual(
            LoopFrame.__annotations__["header_views"], dict[str, ViewAlias]
        )

    def _compile_dynamic_fn(self, name: str, src: str) -> Callable[..., object]:
        dedented = textwrap.dedent(src).lstrip("\n")
        filename = f"<rulec_postmerge_test:{name}>"
        linecache.cache[filename] = (
            len(dedented),
            None,
            dedented.splitlines(keepends=True),
            filename,
        )
        self.addCleanup(linecache.cache.pop, filename, None)
        ns: dict[str, object] = dict(globals())
        exec(compile(dedented, filename, "exec"), ns)
        fn = ns[name]
        assert callable(fn)
        return fn

    def test_i04_conditional_local_import_no_stale_fold(self) -> None:
        env = _make_env()

        cond_import_shadows_global = self._compile_dynamic_fn(
            "cond_import_shadows_global",
            """
            def cond_import_shadows_global(cid: int) -> int:
                if cid > 0:
                    from plugins.rulec.ir import NUM_SCALE as GLOBAL_SHADOW
                return GLOBAL_SHADOW
            """,
        )

        with self.assertRaises(CompileBlockerError) as ctx_g:
            compile_bundle({"r": cond_import_shadows_global}, env, strict=True)
        self.assertEqual(ctx_g.exception.diagnostics[0].code, "UNBOUND_NAME")

        loop_import_shadows_global = self._compile_dynamic_fn(
            "loop_import_shadows_global",
            """
            def loop_import_shadows_global(cid: int) -> int:
                for _ in range(view_a.of(cid)["hp"]):
                    from plugins.rulec.ir import NUM_SCALE as GLOBAL_SHADOW
                return GLOBAL_SHADOW
            """,
        )

        with self.assertRaises(CompileBlockerError) as ctx_l:
            compile_bundle({"r": loop_import_shadows_global}, env, strict=True)
        self.assertEqual(ctx_l.exception.diagnostics[0].code, "UNBOUND_NAME")

        def cond_import_shadows_outer_scalar_import(cid: int) -> int:
            from plugins.rulec.ir import ABI_VERSION as val

            if cid > 0:
                from plugins.rulec.ir import NUM_SCALE as val
            return val

        prog = compile_bundle(
            {"r": cond_import_shadows_outer_scalar_import}, env, strict=True
        )
        fn = prog.function("r")
        self.assertTrue(
            any(
                ins.op is Opcode.LDI and ins.imm == 10_000
                for ins in fn.instructions
            )
            or (
                10_000 in prog.artifact.const_pool.ints
                and any(ins.op is Opcode.LDC for ins in fn.instructions)
            )
        )

        def cond_non_scalar_overwrites_runtime_local(cid: int) -> object:
            x: object = 1
            if cid > 0:
                from plugins.rulec import ir as x
            return x

        with self.assertRaises(CompileBlockerError) as ctx_ns:
            compile_bundle(
                {"r": cond_non_scalar_overwrites_runtime_local},
                env,
                strict=True,
            )
        self.assertEqual(
            ctx_ns.exception.diagnostics[0].code, "UNSUPPORTED_STMT"
        )

    def test_i05_compile_pick_deduplicates_overlapping_cold_blockers(
        self,
    ) -> None:
        env = _make_env()

        def cold_shared(cid: int) -> int:
            try:
                return cid
            except Exception:
                return 0

        manifest = _MiniManifest(
            env=env,
            rules={"shared_cold": cold_shared},
            premise_order=("shared_cold",),
            target_premise_names=("shared_cold",),
            gate_premise_names=("shared_cold",),
            target_names=("t0",),
            targets=(
                TargetSpec(0, 1, 0, build_req_mask((0,)), (0,), 1.0, 1.0),
            ),
            tiers=(TierSpec(0, (0,), 10.0),),
        )
        report = compile_pick_manifest(manifest, strict=False)
        self.assertEqual(report.blocker_counts, {"UNSUPPORTED_STMT": 1})

    def test_i06_host_callbacks_coerce_f64_premise_and_bool_returns(
        self,
    ) -> None:
        env = _make_env()

        def prem_bool(cid: int) -> bool:
            return cid > 0

        def prem_cold(cid: int) -> bool:
            try:
                return cid > 0
            except Exception:
                return False

        def helper_int(cid: int) -> int:
            return cid + 3

        def helper_bool(cid: int) -> bool:
            return cid > 0

        manifest = _MiniManifest(
            env=env,
            rules={
                "p_bool": prem_bool,
                "p_cold": prem_cold,
                "h_int": helper_int,
                "h_bool": helper_bool,
            },
            premise_order=("p_bool", "p_cold"),
            target_premise_names=("p_bool", "p_cold"),
            gate_premise_names=(),
            target_names=("t0",),
            targets=(
                TargetSpec(0, 1, 0, build_req_mask((0,)), (0,), 1.0, 1.0),
            ),
            tiers=(TierSpec(0, (0,), 10.0),),
        )
        report = compile_pick_manifest(manifest, strict=False)
        prog = report.program
        self.assertEqual(prog.function("p_bool").return_type, ValType.F64)
        self.assertEqual(prog.function("p_cold").return_type, ValType.F64)
        self.assertEqual(prog.function("h_int").return_type, ValType.INT)
        self.assertEqual(prog.function("h_bool").return_type, ValType.BOOL)

        for arg0_is_row in (True, False):
            cbs = build_host_callbacks(
                prog,
                {
                    "p_bool": lambda cid: True if cid > 0 else None,
                    "p_cold": lambda cid: 5,
                    "h_int": helper_int,
                    "h_bool": lambda cid: 1.5,
                },
                row_to_cid=lambda r: r + 10,
                arg0_is_row=arg0_is_row,
            )
            res_true = cbs[prog.rule_py_fn_ids["p_bool"]](1)
            self.assertIs(type(res_true), float)
            self.assertEqual(res_true, 1.0)
            res_none = cbs[prog.rule_py_fn_ids["p_bool"]](-20)
            self.assertIs(type(res_none), float)
            self.assertEqual(res_none, 0.0)
            res_cold = cbs[prog.rule_py_fn_ids["p_cold"]](1)
            self.assertIs(type(res_cold), float)
            self.assertEqual(res_cold, 5.0)
            res_int = cbs[prog.rule_py_fn_ids["h_int"]](2)
            self.assertIs(type(res_int), int)
            self.assertEqual(res_int, 15 if arg0_is_row else 5)
            res_bool = cbs[prog.rule_py_fn_ids["h_bool"]](2)
            self.assertIs(type(res_bool), int)
            self.assertEqual(res_bool, 1)

    def test_i07_reassign_view_alias_from_self_read(self) -> None:
        env = _make_env()

        def sub_self_reassign(cid: int) -> int:
            v = view_a.of(cid)
            v = v["hp"]
            return v + 1

        def attr_self_reassign(cid: int) -> int:
            v = view_a.of(cid)
            v = v.hp
            return v + 1

        def view_self_rebind(cid: int) -> int:
            v = view_a.of(cid)
            v = view_a.of(v["target"])
            return v["hp"]

        prog = compile_bundle(
            {
                "sub": sub_self_reassign,
                "attr": attr_self_reassign,
                "rebind": view_self_rebind,
            },
            env,
            strict=True,
        )
        for name in ("sub", "attr", "rebind"):
            self.assertFalse(prog.function(name).is_cold)
            self.assertIn(
                Opcode.LD_CHAR,
                [ins.op for ins in prog.function(name).instructions],
            )
