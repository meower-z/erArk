"""Dependency classification, fingerprinting, codec, and layer purity tests."""

import ast
from pathlib import Path
import random
import types
from typing import Any
from unittest import mock

from Script.Kernel import schema
from plugins.rulec import (
    ABI_VERSION,
    AccessorKind,
    AccessorPattern,
    CodecError,
    ColumnMeta,
    CompileEnv,
    DepClass,
    Instr,
    MAGIC,
    NUM_SCALE,
    Opcode,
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

flags: Any = None
mode: Any = None
clk: Any = None
links: Any = None
room: Any = None
py: Any = None
out: Any = None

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


def _dep_env() -> CompileEnv:
    snap = SchemaSnapshot.from_columns(
        char_cols=(
            ColumnMeta(0, "character", "flags", "ready", "bool", False),
            ColumnMeta(1, "character", "links", "target_cid", "int", -1),
            ColumnMeta(2, "character", "space", "room", "int", 0),
        ),
        global_cols=(ColumnMeta(0, "global", "mode", "active", "bool", False),),
    )
    env = CompileEnv(schema=snap)
    env.bind_accessor(
        AccessorPattern(
            "flags.ready", AccessorKind.CHAR_COL, table="flags", field="ready"
        )
    )
    env.bind_accessor(
        AccessorPattern(
            "mode.active",
            AccessorKind.GLOBAL_COL,
            table="mode",
            field="active",
            row_arg_index=None,
        )
    )
    env.bind_accessor(
        AccessorPattern("clk.hour", AccessorKind.CLOCK, clock_op="hour")
    )
    env.bind_accessor(
        AccessorPattern(
            "links.target",
            AccessorKind.REF_ROW,
            table="links",
            field="target_cid",
            is_target_ref=True,
        )
    )
    env.bind_accessor(
        AccessorPattern(
            "room.has_peer",
            AccessorKind.ROOM_QUERY,
            room_cols=frozenset((2,)),
        )
    )
    env.bind_py_escape("py.unknown", "tests.unknown", read_set=None)
    env.bind_py_escape(
        "py.declared_self",
        "tests.declared_self",
        read_set=ReadSet(self_cols=frozenset((0,))),
    )
    return env


class RulecDepsCodecTest(FastTestCase):
    """Tests for 4-class deps, fingerprints, binary/JSON codec, and purity."""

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

        prog = compile_bundle(
            {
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
            },
            env,
            strict=True,
        )
        self.assertEqual(prog.function("r_self").dep_class, DepClass.SELF)
        self.assertEqual(prog.function("r_global").dep_class, DepClass.GLOBAL)
        self.assertTrue(prog.function("r_global").read_set.clock_hour)
        self.assertEqual(
            prog.function("r_pair_player").dep_class, DepClass.PAIR
        )
        self.assertIn(0, prog.function("r_pair_player").read_set.player_cols)
        self.assertEqual(prog.function("r_pair_ref").dep_class, DepClass.PAIR)
        self.assertIn(0, prog.function("r_pair_ref").read_set.ref_cols)
        self.assertEqual(prog.function("r_room").dep_class, DepClass.ROOM)
        self.assertEqual(prog.function("r_rng").dep_class, DepClass.UNCACHEABLE)
        self.assertEqual(
            prog.function("r_escape_unknown").dep_class, DepClass.UNCACHEABLE
        )
        self.assertEqual(
            prog.function("r_escape_declared").dep_class, DepClass.SELF
        )
        self.assertEqual(prog.function("r_chain_top").dep_class, DepClass.PAIR)
        self.assertEqual(prog.function("r_chain_room").dep_class, DepClass.ROOM)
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

        fn_a.__module__ = mod.__name__
        fn_b.__module__ = mod.__name__
        mod.__dict__["fn_a"] = fn_a

        fp1 = fingerprint_function(
            fn_a, fn_id=0, layout_hash=11, config_hash=22
        )
        fp2 = fingerprint_function(
            fn_a, fn_id=0, layout_hash=11, config_hash=22
        )
        fp_diff = fingerprint_function(
            fn_a, fn_id=0, layout_hash=99, config_hash=22
        )
        self.assertEqual(fp1.code_sha256, fp2.code_sha256)
        self.assertEqual(len(fp1.code_sha256), 32)
        self.assertNotEqual(fp1.code_sha256, fp_diff.code_sha256)

        with mock.patch.dict("sys.modules", {mod.__name__: mod}):
            mask_ok, reasons_ok = check_program_guards(
                (fp1,), environ={}, layout_hash=11, config_hash=22
            )
            self.assertEqual(mask_ok, 0)
            self.assertEqual(reasons_ok, ())

            mod.__dict__["fn_a"] = fn_b
            mask_bad, reasons_bad = check_program_guards(
                (fp1,),
                environ={"ERARK_KEYED_RANDOM": "1"},
                layout_hash=11,
                config_hash=22,
            )
            self.assertEqual(mask_bad, 1)
            self.assertEqual(
                reasons_bad,
                (YieldReason.MOD_PATCHED, YieldReason.KEYED_RANDOM_ACTIVE),
            )

    def test_binary_and_json_codec_roundtrip_and_errors(self) -> None:
        """Verify rulebook.bin and debug JSON round-trip and header checks."""
        env = _dep_env()
        env.config_hash = 0xCAFEBABE
        env.bind_sink("out.note", "note", 1)

        def p0(row: int) -> int:
            out.note(row)
            return 1 if flags.ready(row) else 0

        mask = build_req_mask((0, 64, 129))
        self.assertEqual(mask, (1, 1, 2, 0))
        tier = TierSpec(
            tier_index=0,
            first_only=True,
            threshold=100,
            targets=(
                TargetSpec(
                    target_id=7,
                    state_machine_id=42,
                    premise_ids=(0,),
                    req_mask=build_req_mask((0,)),
                ),
            ),
        )
        prog = compile_bundle(
            {"p0": p0}, env, tiers=(tier,), premise_order=("p0",), strict=True
        )
        raw = encode_program(prog.artifact)
        self.assertEqual(raw[:4], MAGIC)
        self.assertEqual(int.from_bytes(raw[4:8], "little"), ABI_VERSION)
        self.assertEqual(int.from_bytes(raw[8:12], "little"), NUM_SCALE)
        decoded = decode_program(raw)
        self.assertEqual(decoded, prog.artifact)

        js = encode_program_json(prog.artifact)
        self.assertEqual(decode_program_json(js), prog.artifact)

        sample = Instr(Opcode.FX_CMP_INT, 3, 4, 5, -7)
        self.assertEqual(Instr.unpack(sample.pack()), sample)

        with self.assertRaises(CodecError):
            decode_program(raw[:-1])
        corrupt = bytearray(raw)
        corrupt[20] ^= 0xFF
        with self.assertRaises(CodecError):
            decode_program(bytes(corrupt))
        self.assertEqual(len(YieldReason), 12)

    def test_layer_purity_zero_domain_knowledge(self) -> None:
        """Verify plugins/rulec has zero gameplay imports, keys, or comments."""
        domain_keys = set(schema.default_schema().tables())
        rulec_dir = Path(ROOT) / "plugins" / "rulec"
        py_files = sorted(rulec_dir.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 8)
        for path in py_files:
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            self.assertLessEqual(
                len(text.splitlines()), 400, f"{rel} exceeds 400 LOC"
            )
            tree = ast.parse(text, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in _FORBIDDEN_IMPORTS:
                            self.assertFalse(
                                alias.name == bad
                                or alias.name.startswith(bad + "."),
                                f"{rel} imports forbidden {alias.name}",
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in _FORBIDDEN_IMPORTS:
                        self.assertFalse(
                            mod == bad or mod.startswith(bad + "."),
                            f"{rel} imports forbidden {mod}",
                        )
                elif isinstance(node, ast.Constant) and isinstance(
                    node.value, str
                ):
                    self.assertNotIn(
                        node.value,
                        domain_keys,
                        f"{rel} contains domain key {node.value!r}",
                    )
                    for pref in _FORBIDDEN_PREFIXES:
                        self.assertFalse(
                            node.value.startswith(pref),
                            f"{rel} contains forbidden prefix {node.value!r}",
                        )
