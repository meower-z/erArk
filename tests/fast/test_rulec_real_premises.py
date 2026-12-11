"""真实 182 目标 / 240 目标前提覆盖率、build_rules 写出与 #1632 布局哈希快速测试。

独立子进程 CLI 校验与多场景 live VmEngine 全量对拍见 tests/slow/test_rulec_real_premises.py。
"""

from __future__ import annotations

from pathlib import Path
import tempfile

from Script.Core import num
from Script.Kernel import core, schema, world as kworld
from Script.Modules.gameplay_resolution import rulebook_manifest as rm
from plugins.rulec import (
    DepClass,
    SchemaSnapshot,
    compile_pick,
    decode_program,
)
from tests.fast.base import FastTestCase
from tools import build_rules as build_rules_tool


class RulecRealPremisesTest(FastTestCase):
    """验证 #1632 布局哈希对齐、真实目标前提覆盖率与 build_rules 产物写出。"""

    _cached_report: compile_pick.PickCompileReport | None = None

    def test_compile_real_targets_coverage_and_build_rules_tool(self) -> None:
        """真实 data/data.json 编译覆盖目标、分层与 >=192 原生前提并写出产物。"""
        manifest = rm.build_target_manifest()
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "rulebook.bin"
            out_json = Path(tmp) / "rulebook.json"
            built = build_rules_tool.build_rules(
                out_bin, json_output=out_json, min_native=192
            )
            assert isinstance(built, compile_pick.PickCompileReport)
            raw = out_bin.read_bytes()
            self.assertEqual(raw, built.erar_bytes)
            self.assertTrue(out_json.is_file())
            self.assertGreater(out_json.stat().st_size, 0)
        type(self)._cached_report = built
        self.assertEqual(built.target_count, len(manifest.targets))
        self.assertEqual(built.tier_count, len(manifest.tiers))
        self.assertEqual(
            built.target_premise_count, len(manifest.target_premise_names)
        )
        self.assertEqual(
            built.gate_premise_count, len(manifest.gate_premise_names)
        )
        self.assertGreaterEqual(built.target_native_count, 192)
        self.assertEqual(
            built.target_native_count + built.target_cold_count,
            built.target_premise_count,
        )
        self.assertGreaterEqual(built.gate_native_count, 13)
        for pname in (
            "assistant_live_together_on",
            "ask_masturbation_before_sleep",
            "self_fall",
            "self_fall_obey",
        ):
            fn = built.program.function(pname)
            self.assertEqual(fn.dep_class, DepClass.UNCACHEABLE, pname)
        decoded = decode_program(raw)
        self.assertEqual(
            decoded.layout_hash, built.program.artifact.layout_hash
        )

    def test_layout_hash_matches_world_without_override(self) -> None:
        """回归 #1632：rulec 与 World 布局哈希在默认及自定义 Schema 上逐位一致。"""
        report = self._cached_report
        if report is None:
            manifest = rm.build_target_manifest()
            report = compile_pick.compile_pick_manifest(manifest, strict=False)
            type(self)._cached_report = report
        w = core.world()
        snap = SchemaSnapshot.from_layout(w.layout)
        with w.vm_buffer_export() as exp:
            self.assertEqual(snap.layout_hash, exp.layout_hash)
            self.assertEqual(
                report.program.artifact.layout_hash, exp.layout_hash
            )
        custom = schema.Schema()
        custom.declare_scalar("s.i", "character", schema.Int(3))
        custom.declare_scalar(
            "s.v", "character", schema.Vec(schema.ColumnKind.ENUM, 4, ("a",))
        )
        custom.declare_struct(
            "s.st",
            "character",
            {"x": schema.Num(0, scale=num.SCALE), "ok": schema.Bool(True)},
            sparse=False,
            fold=True,
            derived=True,
        )
        custom.declare_family(
            "s.f", "character", schema.Num(0, scale=num.SCALE)
        )
        custom.declare_bag("s.bg", "character")
        custom.declare_scalar("g.t", "global", schema.Time(None))
        custom.declare_struct("g.st", "global", {"z": schema.Int(0)})
        custom.declare_family("g.f", "global", schema.Int(0))
        custom.declare_bag("g.bg", "global")
        w2 = kworld.World(custom)
        snap2 = SchemaSnapshot.from_layout(w2.layout)
        with w2.vm_buffer_export() as exp2:
            self.assertEqual(snap2.layout_hash, exp2.layout_hash)
