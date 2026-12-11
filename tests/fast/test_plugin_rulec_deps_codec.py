"""Dependency classification, wire ABI, ERAR codec, and layer purity tests."""

import ast
from dataclasses import replace
from pathlib import Path
import random
import struct
import types
from typing import Any, cast
from unittest import mock

from Script.Kernel import schema
from plugins.rulec import (
    ABI_VERSION,
    AccessorKind,
    AccessorPattern,
    CalendarConfig,
    CmpOp,
    CodecError,
    ColumnMeta,
    CompileEnv,
    DepClass,
    Instr,
    MAGIC,
    NO_COMPILED_FN,
    Opcode,
    PROGRAM_FORMAT_VERSION,
    ReadSet,
    SchemaSnapshot,
    TargetSpec,
    TierSpec,
    YieldReason,
    build_req_mask,
    check_program_guards,
    compile_bundle,
    decode_program,
    decode_program_json,
    encode_program,
    encode_program_json,
    fingerprint_function,
)
from tests.fast.base import FastTestCase
from tests.world import ROOT

flags = mode = clk = links = room = py = out = cast(Any, None)

_FORBIDDEN_IMPORTS = (
    "Script",
    "Script.Design",
    "Script.Modules",
    "Script.Settle",
    "Script.StateMachine",
    "Script.Core",
    "Script.Kernel",
)
_FORBIDDEN_PREFIXES = (
    "chara.",
    "body.",
    "activity.",
    "base.",
    "abilities.",
    "mode.",
    "world.",
    "h.",
    "player.",
    "npc.",
    "npc_ai.",
    "roster.",
)
_OPCODE_GROUPS: tuple[tuple[int, str], ...] = (
    (0x00, "NOP LDI LDC MOV LDF64"),
    (
        0x10,
        "IADD ISUB IMUL IFLOORDIV IMOD INEG IABS IMIN IMAX "
        "IEQ INE ILT ILE IGT IGE INOT IBOOL",
    ),
    (
        0x28,
        "FX_FROM_INT FX_FLOOR FX_ADD FX_SUB FX_MUL FX_DIV "
        "FX_TO_F64 FX_CMP_INT FX_CMP_FX",
    ),
    (
        0x38,
        "FADD FSUB FMUL FDIV FMAX FLT FLE FGT FGE FEQ I2F F2I_TRUNC",
    ),
    (0x48, "JMP JZ JNZ IN_CONST_SET CALL_RULE RET"),
    (
        0x58,
        "LD_CHAR LD_GLOBAL LD_ROW_OF_CID LD_CID_OF_ROW "
        "LD_CLOCK LD_HOUR LD_MIN LD_DOW LD_CONST_TBL",
    ),
    (0x68, "ST_CHAR ST_GLOBAL DEL_CHAR"),
    (0x70, "MEMO_PROBE TARGET_KNOWN_FALSE SCAN_TIER"),
    (0x78, "RNG_RANDOM RNG_RANDBELOW RNG_RANDINT RNG_CHOICES_IDX"),
    (0x80, "CALLPY EMIT DEOPT"),
)


def _dep_env() -> CompileEnv:
    cm = ColumnMeta
    snap = SchemaSnapshot.from_columns(
        char_cols=(
            cm(0, "character", "flags", "ready", "bool", False),
            cm(1, "character", "links", "target_cid", "int", -1),
            cm(2, "character", "space", "room", "int", 0),
        ),
        global_cols=(cm(0, "global", "mode", "active", "bool", False),),
    )
    env = CompileEnv(
        schema=snap,
        target_col_slot=1,
        room_col_slot=2,
        primary_int_key=0,
    )
    ap, ak = AccessorPattern, AccessorKind
    for pat in (
        ap("flags.ready", ak.CHAR_COL, table="flags", field="ready"),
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
            field="target_cid",
            is_target_ref=True,
        ),
        ap("room.has_peer", ak.ROOM_QUERY, room_cols=frozenset((2,))),
    ):
        env.bind_accessor(pat)
    env.bind_py_escape("py.unknown", "tests.unknown", read_set=None)
    env.bind_py_escape(
        "py.declared_self",
        "tests.declared_self",
        read_set=ReadSet(self_cols=frozenset((0,))),
    )
    return env


class RulecDepsCodecTest(FastTestCase):
    """Tests for wire ABI, 4-class deps, fingerprints, ERAR codec, and purity."""

    def test_exact_erark_vm_wire_abi_discriminants_and_bit_layout(self) -> None:
        """Verify Opcode, CmpOp, DepClass, YieldReason, and Instr packing."""
        expected: dict[str, int] = {}
        for base, names in _OPCODE_GROUPS:
            for off, name in enumerate(names.split()):
                expected[name] = base + off
        self.assertEqual({op.name: int(op) for op in Opcode}, expected)
        self.assertEqual(len(Opcode), 71)
        self.assertEqual([int(c) for c in CmpOp], list(range(7)))
        self.assertEqual([int(d) for d in DepClass], list(range(5)))
        self.assertEqual([int(y) for y in YieldReason], list(range(12)))
        self.assertEqual((PROGRAM_FORMAT_VERSION, ABI_VERSION), (1, 1))
        self.assertEqual(NO_COMPILED_FN, 0xFFFFFFFF)
        ins = Instr(Opcode.FX_CMP_INT, 3, 4, 5, -7)
        word = ins.pack()
        fields = (
            word & 0xFF,
            (word >> 8) & 0xFF,
            (word >> 16) & 0xFF,
            (word >> 24) & 0xFF,
            (word >> 32) & 0xFFFFFFFF,
        )
        self.assertEqual(fields, (0x2F, 3, 4, 5, (-7) & 0xFFFFFFFF))
        self.assertEqual(Instr.unpack(word), ins)

    def test_transitive_four_class_dep_classification(self) -> None:
        """Verify SELF/GLOBAL/PAIR/ROOM/UNCACHEABLE and transitive propagation."""
        env = _dep_env()

        def r_self(row: int) -> int:
            return 1 if flags.ready(row) else 0

        def r_global(row: int) -> int:
            return 1 if (mode.active() or clk.hour() >= 8) else 0

        def r_pair_player(row: int) -> int:
            return 1 if flags.ready(0) else 0

        def r_pair_ref(row: int) -> int:
            other = links.target(row)
            return 1 if flags.ready(other) else 0

        def r_room(row: int) -> int:
            return 1 if room.has_peer(row) else 0

        def r_rng(row: int) -> int:
            return 1 if random.random() < 0.5 else 0

        def r_escape_unknown(row: int) -> int:
            return py.unknown(row)

        def r_escape_declared(row: int) -> int:
            return py.declared_self(row)

        def r_chain_mid(row: int) -> int:
            return r_pair_ref(row)

        def r_chain_top(row: int) -> int:
            return r_self(row) and r_chain_mid(row)

        def r_chain_room(row: int) -> int:
            return r_global(row) and r_room(row)

        rules = {
            "r_self": r_self,
            "r_global": r_global,
            "r_pair_player": r_pair_player,
            "r_pair_ref": r_pair_ref,
            "r_room": r_room,
            "r_rng": r_rng,
            "r_escape_unknown": r_escape_unknown,
            "r_escape_declared": r_escape_declared,
            "r_chain_mid": r_chain_mid,
            "r_chain_top": r_chain_top,
            "r_chain_room": r_chain_room,
        }
        prog = compile_bundle(rules, env, strict=True)
        expected_dep = {
            "r_self": DepClass.SELF,
            "r_global": DepClass.GLOBAL,
            "r_pair_player": DepClass.PAIR,
            "r_pair_ref": DepClass.PAIR,
            "r_room": DepClass.ROOM,
            "r_rng": DepClass.UNCACHEABLE,
            "r_escape_unknown": DepClass.UNCACHEABLE,
            "r_escape_declared": DepClass.SELF,
            "r_chain_top": DepClass.PAIR,
            "r_chain_room": DepClass.ROOM,
        }
        for name, dep in expected_dep.items():
            self.assertEqual(prog.function(name).dep_class, dep)
        self.assertTrue(prog.function("r_global").read_set.clock_hour)
        self.assertIn(0, prog.function("r_pair_player").read_set.player_cols)
        self.assertIn(0, prog.function("r_pair_ref").read_set.ref_cols)
        self.assertGreater(prog.function("r_chain_top").static_op_cost, 0)

    def test_schema_snapshot_from_kernel_layout(self) -> None:
        """Verify duck-typed SchemaSnapshot.from_layout works on SchemaLayout."""
        s = schema.Schema()
        s.declare_scalar("score", "character", schema.Int(0))
        s.declare_struct(
            "stats", "character", {"a": schema.Num(1), "b": schema.Bool(False)}
        )
        s.declare_scalar("tick", "global", schema.Time(0))
        layout = s.column_layout()
        snap1 = SchemaSnapshot.from_layout(layout)
        snap2 = SchemaSnapshot.from_layout(layout)
        self.assertEqual(snap1.layout_hash, snap2.layout_hash)
        self.assertEqual(snap1.char_slot("stats", "a").kind, "num")
        self.assertEqual(snap1.global_slot("tick").kind, "time")

    def test_fingerprint_and_monkeypatch_keyed_random_guards(self) -> None:
        """Verify SHA-256 fingerprinting, patch detection, and keyed random."""
        mod = types.ModuleType("_rulec_test_mod")

        def fn_a(row: int) -> int:
            return row + 1

        def fn_b(row: int) -> int:
            return row + 2

        fn_a.__module__ = fn_b.__module__ = mod.__name__
        mod.__dict__["fn_a"] = fn_a
        kw = {"fn_id": 0, "layout_hash": 11, "config_hash": 22}
        fp1 = fingerprint_function(fn_a, **kw)
        fp2 = fingerprint_function(fn_a, **kw)
        fp3 = fingerprint_function(
            fn_a, fn_id=0, layout_hash=99, config_hash=22
        )
        self.assertEqual(fp1.code_sha256, fp2.code_sha256)
        self.assertEqual(len(fp1.code_sha256), 32)
        self.assertNotEqual(fp1.code_sha256, fp3.code_sha256)
        gkw = {"layout_hash": 11, "config_hash": 22}
        with mock.patch.dict("sys.modules", {mod.__name__: mod}):
            self.assertEqual(
                check_program_guards((fp1,), environ={}, **gkw), (0, ())
            )
            mod.__dict__["fn_a"] = fn_b
            bad = check_program_guards(
                (fp1,), environ={"ERARK_KEYED_RANDOM": "1"}, **gkw
            )
            want = (YieldReason.MOD_PATCHED, YieldReason.KEYED_RANDOM_ACTIVE)
            self.assertEqual(bad, (1, want))

    def test_erar_binary_and_json_codec_roundtrip_and_errors(self) -> None:
        """Verify exact ERAR binary layout, round-trip, and error checks."""
        env = _dep_env()
        env.config_hash = 0xCAFEBABE
        env.calendar = CalendarConfig(60, 24, 7, 3)
        env.bind_sink("out.note", "note", 1)

        def p0(row: int) -> int:
            out.note(row)
            return 1 if (flags.ready(row) and clk.hour() >= 6) else 0

        def p1(row: int) -> int:
            return 1 if room.has_peer(row) else 0

        self.assertEqual(build_req_mask((0, 64, 129)), (1, 1, 2, 0))
        tgt = TargetSpec(7, 42, 3, build_req_mask((0, 1)), (0, 1), 1.0, 50.0)
        tier = TierSpec(0, (0,), 99.0)
        prog = compile_bundle(
            {"p0": p0, "p1": p1},
            env,
            targets=(tgt,),
            tiers=(tier,),
            premise_order=("p0", "p1"),
            strict=True,
        )
        art = prog.artifact
        raw = encode_program(art)
        magic, fmt_v, abi_v, lhash = struct.unpack_from("<4sIIQ", raw, 0)
        self.assertEqual((magic, fmt_v, abi_v), (MAGIC, 1, 1))
        self.assertEqual(lhash, art.layout_hash & 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(struct.unpack_from("<4q", raw, 20), (60, 24, 7, 3))
        dec = decode_program(raw)
        self.assertEqual(encode_program(dec), raw)
        self.assertEqual(dec.calendar, art.calendar)
        self.assertEqual(dec.char_col_defaults, (0, -1, 0))
        self.assertEqual(dec.global_col_defaults, (0,))
        self.assertEqual(dec.premises, art.premises)
        self.assertEqual(dec.targets, art.targets)
        self.assertEqual(dec.tiers, art.tiers)
        self.assertEqual(dec.memo_tables, art.memo_tables)
        self.assertEqual(dec.memo_tables.clock_hour_mask, (1, 0, 0, 0))
        self.assertEqual(dec.memo_tables.room_watched_cols, (2,))
        self.assertEqual(
            [f.instructions for f in dec.functions],
            [f.instructions for f in art.functions],
        )
        self.assertEqual(decode_program_json(encode_program_json(art)), art)
        for bad in (
            raw[:-1],
            raw + b"\x00",
            b"NOPE" + raw[4:],
            raw[:4] + struct.pack("<I", 99) + raw[8:],
            raw[:8] + struct.pack("<I", 99) + raw[12:],
        ):
            with self.assertRaises(CodecError):
                decode_program(bad)
        bad_fn = replace(
            art.functions[0], instructions=(Instr(Opcode.LDI, 64),)
        )
        bad_reg = replace(
            art, functions=(bad_fn,), premises=(), targets=(), tiers=()
        )
        with self.assertRaises(CodecError):
            encode_program(bad_reg)

    def test_layer_purity_zero_domain_knowledge(self) -> None:
        """Verify plugins/rulec has zero gameplay imports, keys, or comments."""
        domain_keys = set(schema.default_schema().tables())
        rulec_dir = Path(ROOT) / "plugins" / "rulec"
        py_files = sorted(rulec_dir.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 8)
        for path in py_files:
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(text.splitlines()), 400, f"{rel} > 400")
            for node in ast.walk(ast.parse(text, filename=rel)):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in _FORBIDDEN_IMPORTS:
                            self.assertFalse(
                                alias.name == bad
                                or alias.name.startswith(bad + ".")
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in _FORBIDDEN_IMPORTS:
                        self.assertFalse(
                            mod == bad or mod.startswith(bad + ".")
                        )
                elif isinstance(node, ast.Constant) and isinstance(
                    node.value, str
                ):
                    self.assertNotIn(node.value, domain_keys)
                    for pref in _FORBIDDEN_PREFIXES:
                        self.assertFalse(node.value.startswith(pref))
