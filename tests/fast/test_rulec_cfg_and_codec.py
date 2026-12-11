"""规则编译器依赖重映射、指纹、编解码校验、文档规范与编码对齐测试。"""

import ast
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import struct
from typing import Any, cast

from Script.Kernel import schema
from plugins.rulec import (
    ABI_VERSION,
    AccessorKind,
    AccessorPattern,
    CmpOp,
    CodecError,
    ColumnMeta,
    CompileBlockerError,
    CompileEnv,
    DepClass,
    Instr,
    MAGIC,
    NUM_SCALE,
    Opcode,
    PROGRAM_FORMAT_VERSION,
    ReadSet,
    SchemaSnapshot,
    ValType,
    YieldReason,
    check_function_live,
    classify_read_set,
    compile_bundle,
    decode_program,
    decode_program_json,
    div_round,
    encode_program,
    encode_program_json,
    fingerprint_function,
    is_keyed_random_active,
)
from tests.fast.base import FastTestCase
from tests.fast.test_rulec_regressions import run_vm
from tests.world import ROOT

flags = mode = clk = links = state = rt = cast(Any, None)


def _dep_env(enum_codes: dict[str, int] | None = None) -> CompileEnv:
    """构造用于依赖传播、规则表调用与前端特化测试的环境。"""
    cm = ColumnMeta
    snap = SchemaSnapshot.from_columns(
        char_cols=(
            cm(0, "character", "flags", "ready", "bool", False),
            cm(1, "character", "links", "target", "int", -1),
            cm(2, "character", "state", "kind", "enum", "idle"),
        ),
        global_cols=(cm(0, "global", "mode", "active", "bool", False),),
        enum_codes=enum_codes,
    )
    env = CompileEnv(schema=snap, target_col_slot=1)
    ap, ak = AccessorPattern, AccessorKind
    for pat in (
        ap("flags.ready", ak.CHAR_COL, table="flags", field="ready"),
        ap("state.kind", ak.CHAR_COL, table="state", field="kind"),
        ap(
            "mode.active",
            ak.GLOBAL_COL,
            table="mode",
            field="active",
            row_arg_index=None,
        ),
        ap("clk.hour", ak.CLOCK, clock_op="hour"),
        ap(
            "links.target",
            ak.REF_ROW,
            table="links",
            field="target",
            is_target_ref=True,
        ),
        ap("links.player", ak.REF_ROW, is_player_ref=True),
        ap("rt.call", ak.RULE_TABLE),
    ):
        env.bind_accessor(pat)
    return env


class RulecDepsCodecRegressionTest(FastTestCase):
    """覆盖 I12/I15/I16/I17/I18/I19/I20/I22/I24/I26/I28/I30/I34 回归。"""

    def test_i12_i20_dep_remapping_and_classification(self) -> None:
        """验证跨调用行来源重映射与 classify_read_set 优先级顺序。"""
        self.assertEqual(classify_read_set(ReadSet()), DepClass.GLOBAL)
        self.assertEqual(
            classify_read_set(
                ReadSet(
                    self_cols=frozenset((0,)),
                    global_cols=frozenset((0,)),
                    clock_hour=True,
                )
            ),
            DepClass.SELF,
        )
        self.assertEqual(
            classify_read_set(
                ReadSet(scans_roster=True, self_cols=frozenset((0,)))
            ),
            DepClass.UNCACHEABLE,
        )
        env = _dep_env()

        def leaf_self(row: int) -> int:
            return 1 if flags.ready(row) else 0

        def leaf_ref(row: int) -> int:
            return 1 if flags.ready(links.target(row)) else 0

        def call_self(row: int) -> int:
            return leaf_self(row)

        def call_player(row: int) -> int:
            return leaf_self(links.player())

        def call_ref(row: int) -> int:
            return leaf_self(links.target(row))

        def call_chained_ref(row: int) -> int:
            return leaf_ref(links.target(row))

        def mixed_self_global(row: int) -> int:
            return 1 if (flags.ready(row) and clk.hour() >= 6) else 0

        def pure_const(row: int) -> int:
            return 42

        prog = compile_bundle(
            {
                "leaf_self": leaf_self,
                "leaf_ref": leaf_ref,
                "call_self": call_self,
                "call_player": call_player,
                "call_ref": call_ref,
                "call_chained_ref": call_chained_ref,
                "mixed_self_global": mixed_self_global,
                "pure_const": pure_const,
            },
            env,
            strict=True,
        )
        self.assertEqual(prog.function("call_self").dep_class, DepClass.SELF)
        self.assertEqual(prog.function("call_player").dep_class, DepClass.PAIR)
        self.assertIn(0, prog.function("call_player").read_set.player_cols)
        self.assertEqual(prog.function("call_ref").dep_class, DepClass.PAIR)
        self.assertIn(0, prog.function("call_ref").read_set.ref_cols)
        self.assertEqual(
            prog.function("call_chained_ref").dep_class, DepClass.UNCACHEABLE
        )
        self.assertEqual(
            prog.function("mixed_self_global").dep_class, DepClass.SELF
        )
        self.assertEqual(prog.function("pure_const").dep_class, DepClass.GLOBAL)

    def test_i15_i18_i19_i28_i30_frontend_and_bundle_isolation(self) -> None:
        """验证仅限位置参数、默认规则表下标、集合排序、环境隔离与普通字符串。"""
        env = _dep_env()
        env.bind_const("x", 999)

        def posonly_rule(row: int, /, x: int) -> int:
            return x + (1 if flags.ready(row) else 0)

        def leaf(row: int) -> int:
            return 7 if flags.ready(row) else 3

        key_map = {1: "leaf"}

        def dispatch_via_rule_table(row: int) -> int:
            return rt.call(key_map[1], row)

        def str_matches_rule_name(row: int) -> int:
            return 1 if state.kind(row) == key_map[1] else 0

        s1 = frozenset(("zeta", "alpha", "mid"))
        s2 = frozenset(("mid", "zeta", "alpha"))

        def unroll_a(row: int) -> int:
            out = 0
            for tag in s1:
                out = out * 10 + (1 if state.kind(row) == tag else 2)
            return out

        def unroll_b(row: int) -> int:
            out = 0
            for tag in s2:
                out = out * 10 + (1 if state.kind(row) == tag else 2)
            return out

        prog = compile_bundle(
            {
                "posonly_rule": posonly_rule,
                "leaf": leaf,
                "dispatch": dispatch_via_rule_table,
                "str_match": str_matches_rule_name,
                "ua": unroll_a,
                "ub": unroll_b,
            },
            env,
            strict=True,
        )
        self.assertEqual(env.rule_names, {})
        self.assertEqual(env.rule_by_callable, {})
        self.assertEqual(env.premise_ids, {})
        self.assertEqual(prog.function("posonly_rule").arg_count, 2)
        self.assertEqual(
            run_vm(prog.artifact, 0, [1, 5], char_cells={(1, 0): 1}), 6
        )
        self.assertEqual(
            run_vm(prog.artifact, 2, [1], char_cells={(1, 0): 1}), 7
        )
        leaf_code = prog.artifact.const_pool.symbols.index("leaf") + 1
        self.assertEqual(
            run_vm(prog.artifact, 3, [1], char_cells={(1, 2): leaf_code}), 1
        )
        self.assertEqual(
            prog.function("ua").instructions, prog.function("ub").instructions
        )
        prog2 = compile_bundle({"only_leaf": leaf}, env, strict=True)
        self.assertEqual(len(prog2.artifact.functions), 1)

    def test_i16_i26_closure_fingerprint_and_strict_keyed_random(self) -> None:
        """验证闭包捕获内容纳入指纹摘要且 ERARK_KEYED_RANDOM 严格匹配 '1'。"""

        def make_rule(bias: int, cfg: dict[str, int]) -> Any:
            def rule(row: int) -> int:
                return row + bias + cfg["k"]

            return rule

        r1 = make_rule(10, {"k": 1, "m": 2})
        r1_same = make_rule(10, {"m": 2, "k": 1})
        r2 = make_rule(20, {"k": 1, "m": 2})
        fp1 = fingerprint_function(r1, fn_id=0)
        fp1_same = fingerprint_function(r1_same, fn_id=0)
        fp2 = fingerprint_function(r2, fn_id=0)
        self.assertEqual(fp1.code_sha256, fp1_same.code_sha256)
        self.assertNotEqual(fp1.code_sha256, fp2.code_sha256)
        self.assertIsNone(check_function_live(fp1, r1_same))
        self.assertEqual(check_function_live(fp1, r2), YieldReason.MOD_PATCHED)
        self.assertTrue(is_keyed_random_active({"ERARK_KEYED_RANDOM": "1"}))
        for raw in ("true", "TRUE", "yes", "on", " 1 ", "0", ""):
            self.assertFalse(
                is_keyed_random_active({"ERARK_KEYED_RANDOM": raw})
            )
        self.assertFalse(is_keyed_random_active({}))

    def test_i17_i22_strict_wire_and_json_validation(self) -> None:
        """验证 validate_program 拦截越界操作数且 JSON 解码统一抛 CodecError。"""
        env = _dep_env()

        def ok_fn(row: int) -> int:
            return 1

        art = compile_bundle({"ok": ok_fn}, env, strict=True).artifact
        base_fn = art.functions[0]
        ret0 = Instr(Opcode.RET, a=0)
        bad_cases = (
            replace(
                base_fn, reg_count=2, instructions=(Instr(Opcode.LDI, 2), ret0)
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.JMP, imm=1), ret0),
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.JMP, imm=-2), ret0),
            ),
            replace(
                base_fn, reg_count=2, instructions=(Instr(Opcode.LDC, 0), ret0)
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.LDF64, 0), ret0),
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.IN_CONST_SET, 0, 0), ret0),
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.LD_CONST_TBL, 0, 0), ret0),
            ),
            replace(
                base_fn,
                reg_count=2,
                instructions=(Instr(Opcode.CALL_RULE, 0, 0, 0, 5), ret0),
            ),
            replace(base_fn, fn_id=-1),
        )
        for bad_fn in bad_cases:
            bad_art = replace(art, functions=(bad_fn,))
            with self.assertRaises(CodecError):
                encode_program(bad_art)
            with self.assertRaises(CodecError):
                decode_program_json(encode_program_json(bad_art))
        raw_js = encode_program_json(art)
        for bad_json in (
            "{not-json",
            "[]",
            "{}",
            '{"calendar": 123}',
            raw_js.replace('"premise_count":0', '"premise_count":true'),
            raw_js.replace('"all_ref_mask":[0,0,0,0]', '"all_ref_mask":[0,0]'),
        ):
            with self.assertRaises(CodecError):
                decode_program_json(bad_json)

    def test_i34_fraction_defaults_enum_codes_and_abi_parity(self) -> None:
        """验证 Fraction 四舍六入五成双默认值、外部枚举编码表与 ERAR ABI 不变。"""
        self.assertEqual(div_round(5, 2), 2)
        self.assertEqual(div_round(7, 2), 4)
        self.assertEqual(div_round(-5, 2), -2)
        self.assertEqual(div_round(-7, 2), -4)
        s = schema.Schema()
        s.declare_scalar("kind", "character", schema.Enum("ready"))
        s.declare_scalar(
            "scaled_num", "character", schema.Num(2_400_000, scale=NUM_SCALE)
        )
        s.declare_scalar("raw_num", "character", schema.Num(200))
        s.declare_scalar("spilled_num", "character", schema.Num(-1.0))
        snap = SchemaSnapshot.from_layout(
            s.column_layout(), enum_codes={"idle": 11, "ready": 22}
        )
        env = CompileEnv(schema=snap)
        env.bind_accessor(
            AccessorPattern(
                "state.kind", AccessorKind.CHAR_COL, table="kind", field=None
            )
        )

        def check_enum(row: int) -> int:
            if state.kind(row) == "ready":
                return 1
            if state.kind(row) == "extra":
                return 2
            return 0

        art = compile_bundle({"ce": check_enum}, env, strict=True).artifact
        self.assertEqual(
            art.char_col_defaults[snap.char_slot("scaled_num").slot_id],
            2_400_000,
        )
        self.assertEqual(
            art.char_col_defaults[snap.char_slot("raw_num").slot_id], 200
        )
        self.assertEqual(
            art.char_col_defaults[snap.char_slot("spilled_num").slot_id], -1
        )
        with self.assertRaises(ValueError):
            snap.char_slot("spilled_num").val_type()
        env.bind_accessor(
            AccessorPattern(
                "state.spilled",
                AccessorKind.CHAR_COL,
                table="spilled_num",
                field=None,
            )
        )

        def read_spilled(row: int) -> int:
            return 1 if state.spilled(row) < 0 else 0

        with self.assertRaises(CompileBlockerError) as ctx:
            compile_bundle({"rs": read_spilled}, env, strict=True)
        self.assertEqual(
            ctx.exception.diagnostics[0].code, "UNSUPPORTED_COLUMN"
        )
        soft_spilled = compile_bundle({"rs": read_spilled}, env, strict=False)
        self.assertTrue(soft_spilled.function("rs").is_cold)
        frac_snap = SchemaSnapshot.from_columns(
            char_cols=(
                ColumnMeta(
                    0,
                    "character",
                    "third",
                    None,
                    "num",
                    Fraction(1, 3),
                    NUM_SCALE,
                ),
                ColumnMeta(
                    1,
                    "character",
                    "he",
                    None,
                    "num",
                    Fraction(1, 20_000),
                    NUM_SCALE,
                ),
                ColumnMeta(
                    2,
                    "character",
                    "ho",
                    None,
                    "num",
                    Fraction(3, 20_000),
                    NUM_SCALE,
                ),
            )
        )

        def noop(row: int) -> int:
            return 0

        frac_art = compile_bundle(
            {"noop": noop}, CompileEnv(schema=frac_snap), strict=True
        ).artifact
        self.assertEqual(frac_art.char_col_defaults, (3333, 0, 2))
        kind_slot = snap.char_slot("kind").slot_id
        self.assertEqual(art.char_col_defaults[kind_slot], 22)
        self.assertEqual(
            run_vm(art, 0, [1], char_cells={(1, kind_slot): 22}), 1
        )
        self.assertEqual(
            run_vm(art, 0, [1], char_cells={(1, kind_slot): 23}), 2
        )
        raw = encode_program(art)
        self.assertEqual(raw[:4], MAGIC)
        self.assertEqual(
            struct.unpack_from("<II", raw, 4),
            (PROGRAM_FORMAT_VERSION, ABI_VERSION),
        )
        self.assertEqual(len(Opcode), 71)
        self.assertEqual(len(CmpOp), 7)
        self.assertEqual(len(DepClass), 5)
        self.assertEqual(len(YieldReason), 12)
        self.assertEqual(encode_program(decode_program(raw)), raw)

    def test_default_schema_num_scales_and_defaults(self) -> None:
        """验证真实 default_schema 下定点与未缩放 Num 列的 ValType、默认值与哈希区分。"""
        snap = SchemaSnapshot.from_layout(
            schema.default_schema().column_layout()
        )
        hunger = snap.char_slot("body.needs", "hunger")
        tired = snap.char_slot("body.needs", "tired")
        eja = snap.char_slot("h.meters", "eja")
        sanity_cost = snap.char_slot(
            "player.ability", "today_sanity_point_cost"
        )
        absorbed = snap.char_slot("body.dirty", "absorbed_total_semen")
        office = snap.global_slot("base.office_work")
        eff = snap.global_slot("base.effectiveness")
        storage = snap.global_slot("base.power_storage")
        last_inf = snap.global_slot(
            "world.country", "last_week_all_country_infection_rate"
        )
        for meta in (hunger, tired, eja, sanity_cost, absorbed):
            self.assertEqual(meta.scale, NUM_SCALE)
            self.assertEqual(meta.val_type(), ValType.INT)
        for meta in (office, eff):
            self.assertEqual(meta.scale, 1)
            self.assertEqual(meta.val_type(), ValType.INT)
        for meta in (storage, last_inf):
            self.assertEqual(meta.scale, 1)
            with self.assertRaises(ValueError):
                meta.val_type()
        status_spec = schema.default_schema().table("body.status").value
        self.assertIsNotNone(status_spec)
        assert status_spec is not None
        self.assertEqual(status_spec.scale, NUM_SCALE)

        def noop(row: int) -> int:
            return 0

        art = compile_bundle(
            {"noop": noop}, CompileEnv(schema=snap), strict=True
        ).artifact
        self.assertEqual(art.char_col_defaults[hunger.slot_id], 2_400_000)
        self.assertEqual(art.char_col_defaults[tired.slot_id], 0)
        self.assertEqual(art.global_col_defaults[office.slot_id], 200)
        self.assertEqual(art.global_col_defaults[eff.slot_id], 100)
        self.assertEqual(art.global_col_defaults[storage.slot_id], 0)
        self.assertEqual(art.global_col_defaults[last_inf.slot_id], -1)
        s1, s2 = schema.Schema(), schema.Schema()
        s1.declare_scalar("v", "character", schema.Num(0, scale=1))
        s2.declare_scalar("v", "character", schema.Num(0, scale=NUM_SCALE))
        self.assertNotEqual(
            SchemaSnapshot.from_layout(s1.column_layout()).layout_hash,
            SchemaSnapshot.from_layout(s2.column_layout()).layout_hash,
        )

    def test_i24_chinese_docstrings_and_400_loc_cap(self) -> None:
        """验证 plugins/rulec 下所有模块与函数具备中文文档串且严格不超过 400 行。"""
        rulec_dir = Path(ROOT) / "plugins" / "rulec"
        for path in sorted(rulec_dir.glob("*.py")):
            src = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(src.splitlines()), 400, path.name)
            tree = ast.parse(src, filename=path.name)
            mod_doc = ast.get_docstring(tree) or ""
            self.assertTrue(
                any("\u4e00" <= ch <= "\u9fff" for ch in mod_doc), path.name
            )
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    doc = ast.get_docstring(node) or ""
                    self.assertTrue(
                        any("\u4e00" <= ch <= "\u9fff" for ch in doc),
                        f"{path.name}:{node.name}",
                    )
