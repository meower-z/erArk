"""真实 182 目标 / 240 目标前提 + 门控前提的 live VmEngine 对拍与 #1632 布局哈希测试。"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
from typing import Any
from unittest import mock

from Script.Core import constant, num
from Script.Design import game_time
from Script.Kernel import _native, core, schema, world as kworld
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    body_manage,
    chara_life,
    flags,
    h_state,
    modes,
    physical_exam,
    relations,
)
from Script.Modules.gameplay_resolution import rulebook_manifest as rm
from Script.Modules.gameplay_resolution._rulebook_escapes import (
    resolve_escape_callback,
)
from Script.System.Education_System import education_constant
from plugins.rulec import (
    DepClass,
    SchemaSnapshot,
    compile_pick,
    decode_program,
)
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase
from tools import build_rules as build_rules_tool


def _sync_enum_codes(
    w: kworld.World, symbols: tuple[str, ...]
) -> dict[str, int]:
    """将编译期字符串符号同步驻留到目标 World 的 EnumInterner 并返回编码映射。"""
    return {sym: w._interner.intern(sym) for sym in symbols}


class RulecRealPremisesTest(FastTestCase):
    """验证 #1632 布局哈希对齐、真实目标前提覆盖率及 live VmEngine 100% 精确对拍。"""

    _base_manifest: rm.RulebookManifest | None = None
    _base_report: compile_pick.PickCompileReport | None = None
    _enum_symbols: tuple[str, ...] = ()

    @classmethod
    def _cached_compile(
        cls,
    ) -> tuple[
        rm.RulebookManifest, compile_pick.PickCompileReport, tuple[str, ...]
    ]:
        if cls._base_manifest is None or cls._base_report is None:
            manifest = rm.build_target_manifest()
            report = compile_pick.compile_pick_manifest(manifest, strict=False)
            syms = compile_pick.collect_enum_symbols(
                manifest.env, report.program
            )
            cls._base_manifest = manifest
            cls._base_report = report
            cls._enum_symbols = syms
        return cls._base_manifest, cls._base_report, cls._enum_symbols

    def _native_mod(self) -> ModuleType:
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_layout_hash_matches_world_without_override(self) -> None:
        """回归 #1632：rulec 与 World 布局哈希在默认及自定义 Schema 上逐位一致。"""
        _, report, _ = self._cached_compile()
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

    def test_compile_real_targets_coverage_and_build_rules_tool(self) -> None:
        """真实 data/data.json 编译覆盖目标、分层与 >=192 原生前提并写出产物。"""
        manifest, report, _ = self._cached_compile()
        self.assertEqual(report.target_count, len(manifest.targets))
        self.assertEqual(report.tier_count, len(manifest.tiers))
        self.assertEqual(
            report.target_premise_count, len(manifest.target_premise_names)
        )
        self.assertEqual(
            report.gate_premise_count, len(manifest.gate_premise_names)
        )
        self.assertGreaterEqual(report.target_native_count, 192)
        self.assertEqual(
            report.target_native_count + report.target_cold_count,
            report.target_premise_count,
        )
        self.assertGreaterEqual(report.gate_native_count, 13)
        for pname in (
            "assistant_live_together_on",
            "ask_masturbation_before_sleep",
            "self_fall",
            "self_fall_obey",
        ):
            fn = report.program.function(pname)
            self.assertEqual(fn.dep_class, DepClass.UNCACHEABLE, pname)
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "rulebook.bin"
            out_json = Path(tmp) / "rulebook.json"
            built = build_rules_tool.build_rules(
                out_bin, json_output=out_json, min_native=192
            )
            assert isinstance(built, compile_pick.PickCompileReport)
            raw = out_bin.read_bytes()
            self.assertEqual(raw, report.erar_bytes)
            self.assertTrue(out_json.is_file())
            self.assertGreater(out_json.stat().st_size, 0)
            decoded = decode_program(raw)
            self.assertEqual(
                decoded.layout_hash, report.program.artifact.layout_hash
            )

    def test_build_rules_cli_subprocess_matches_live_world_layout(
        self,
    ) -> None:
        """独立子进程执行 tools/build_rules.py 产出完整后端布局哈希并可被 live VmEngine 执行。"""
        manifest, report, _ = self._cached_compile()
        script = build_rules_tool.ROOT / "tools" / "build_rules.py"
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "rulebook.bin"
            proc = subprocess.run(
                [sys.executable, str(script), "-o", str(out_bin)],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"build_rules CLI failed:\n"
                f"stdout={proc.stdout}\nstderr={proc.stderr}",
            )
            cli_bytes = out_bin.read_bytes()
        decoded = decode_program(cli_bytes)
        w = core.world()
        with w.vm_buffer_export() as exp:
            self.assertEqual(decoded.layout_hash, exp.layout_hash)
        self.assertEqual(cli_bytes, report.erar_bytes)
        mod = _native.load_native()
        if mod is not None:
            self.world.chara(0, "博士")
            self.world.chara(1, "阿米娅")
            w_live = core.world()
            vm_prog = mod.VmProgram.from_bytes(cli_bytes)
            eng = mod.VmEngine(vm_prog)
            cbs = compile_pick.build_host_callbacks(
                report.program,
                manifest.rules,
                row_to_cid=lambda r: int(core.world().key_of(r)),
                escape_resolver=resolve_escape_callback,
            )
            status, _ = eng.eval_premise(w_live, 0, w_live.row_of("1"), cbs)
            self.assertEqual(status, "Completed")
            self._assert_zero_deopts(eng)

    def _assert_all_premises_match(
        self,
        eng: Any,
        w: kworld.World,
        manifest: rm.RulebookManifest,
        callbacks: dict[int, Callable[..., object]],
        cids: tuple[int, ...],
        label: str,
    ) -> None:
        eval_p = eng.eval_premise
        for cid in cids:
            row = w.row_of(str(cid))
            for pid, pname in enumerate(manifest.premise_order):
                py_fn = manifest.rules[pname]
                py_raw = py_fn(cid)
                assert isinstance(py_raw, (bool, int, float))
                py_w = float(py_raw)
                expected = py_w if py_w > 0.0 else 0.0
                status, vm_w = eval_p(w, pid, row, callbacks)
                self.assertEqual(
                    status,
                    "Completed",
                    f"{label} cid={cid} prem={pname} status={status}",
                )
                self.assertEqual(
                    vm_w,
                    expected,
                    f"{label} cid={cid} prem={pname} vm={vm_w!r} py={expected!r}",
                )

    def _build_live_engine(
        self, mod: ModuleType, w: kworld.World, enum_syms: tuple[str, ...]
    ) -> tuple[rm.RulebookManifest, Any, dict[int, Callable[..., object]]]:
        enum_codes = _sync_enum_codes(w, enum_syms)
        manifest = rm.build_target_manifest(w.layout, enum_codes=enum_codes)
        report = compile_pick.compile_pick_manifest(manifest, strict=False)
        with w.vm_buffer_export() as exp:
            self.assertEqual(
                report.program.artifact.layout_hash, exp.layout_hash
            )
        vm_prog = mod.VmProgram.from_bytes(report.erar_bytes)
        with mock.patch.dict(os.environ, {"ERARK_VM_AUDIT_MEMO": "1"}):
            eng = mod.VmEngine(vm_prog)
        self.assertTrue(eng.audit_memo)
        callbacks = compile_pick.build_host_callbacks(
            report.program,
            manifest.rules,
            row_to_cid=lambda r: int(core.world().key_of(r)),
            escape_resolver=resolve_escape_callback,
        )
        return manifest, eng, callbacks

    def _assert_zero_deopts(self, eng: Any) -> None:
        yc = eng.stats()["yield_counts"]
        self.assertEqual(yc.get("DeoptTrap", 0), 0)
        self.assertEqual(yc.get("DeoptOverflow", 0), 0)
        self.assertEqual(yc.get("DeoptSpill", 0), 0)
        self.assertEqual(yc.get("StepFailed", 0), 0)

    def test_live_vm_differential_parity_across_world_fixtures_and_memo(
        self,
    ) -> None:
        """在 live VmEngine（含 AUDIT_MEMO）下对全部目标与门控前提做多场景精确对拍。"""
        mod = self._native_mod()
        _, _, enum_syms = self._cached_compile()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        self.world.chara(7, "凯尔希")

        workday_morning = game_time.GameTime(2019, 3, 1, 8, 45)
        with kernel_data.writing():
            behave(0, constant.Behavior.WAIT, start_time=workday_morning)
            behave(1, constant.Behavior.WAIT, start_time=workday_morning)
            behave(7, constant.Behavior.WAIT, start_time=workday_morning)
            chara_life.work_type.set(1, 11)
            chara_life.work_type.set(7, education_constant.STUDENT_WORK_TYPE)
        core.reset_state(kernel_data.reprojected(core.state()))
        w1 = core.world()
        m1, eng1, cbs1 = self._build_live_engine(mod, w1, enum_syms)
        self._assert_all_premises_match(
            eng1, w1, m1, cbs1, (1, 7), "workday_baseline"
        )
        self._assert_all_premises_match(
            eng1, w1, m1, cbs1, (1, 7), "workday_memo_hit"
        )
        self.assertGreater(eng1.stats()["memo_hits"], 0)

        w1.set_struct_field("1", flags.KEY, "sleep", True)
        w1.set_struct_field("1", flags.KEY, "eat_food", 2)
        w1.set_struct_field("1", "body.needs", "tired", num.from_int(160))
        w1.set_struct_field("1", "body.needs", "urine", num.Num(240 * 15500))
        w1.set_table("1", activity.POSITION, ("生娱", "食堂"))
        w1.set_table(None, modes.TIME_STOP, True)
        w1.set_clock(w1.clock + 75)
        self._assert_all_premises_match(
            eng1, w1, m1, cbs1, (1, 7), "in_place_journal_memo_invalidation"
        )
        self._assert_zero_deopts(eng1)

        late_night = game_time.GameTime(2019, 3, 1, 23, 10)
        with kernel_data.writing():
            behave(1, constant.Behavior.SLEEP, start_time=late_night)
            behave(7, constant.Behavior.WAIT, start_time=late_night)
            kernel_data.set_needs(
                1,
                tired=num.from_int(160),
                hunger=num.Num(240 * 8500),
                urine=num.Num(240 * 15500),
                milk=num.Num(200 * 8500),
                mana=num.Num(0),
                hit=num.from_int(50),
                hit_max=100,
            )
            flags.set(
                1,
                sleep=True,
                rest=True,
                eat_food=1,
                morning_salutation=1,
                unconscious_h=1,
            )
            relations.assistant_character_id.set(0, 1)
            relations.assistant_services.set(
                1,
                {
                    **relations.assistant_services(1),
                    1: 1,
                    3: 1,
                    4: 1,
                    5: 2,
                    6: 1,
                    7: 1,
                },
            )
            chara_life.entertainment_type.set(1, [174, 172, 171])
            body_manage.set(1, 22, 1)
            abilities.talent(1)[201] = 1
            h_state.set_body_item(1, 9, True)
            physical_exam.add(physical_exam.WAITING, 1)
            action_info.set(0, "plan_to_wake_time", (7, 30))
            action_info.set(0, "plan_to_sleep_time", (22, 30))
            self.world.move(1, ["生娱", "食堂"])
            self.world.move(7, ["大浴场", "温泉"])
            activity.set_target(7, 1)
        core.reset_state(kernel_data.reprojected(core.state()))
        w2 = core.world()
        m2, eng2, cbs2 = self._build_live_engine(mod, w2, enum_syms)
        self._assert_all_premises_match(
            eng2, w2, m2, cbs2, (1, 7), "high_needs_and_rooms"
        )
        self._assert_zero_deopts(eng2)

        sunday_noon = workday_morning + datetime.timedelta(days=2, hours=4)
        with kernel_data.writing():
            behave(0, constant.Behavior.WAIT, start_time=sunday_noon)
            behave(1, constant.Behavior.WAIT, start_time=sunday_noon)
            behave(7, constant.Behavior.WAIT, start_time=sunday_noon)
            modes.set_time_stop(True)
            modes.set_group_sex(True)
            modes.set_sex_class(True)
            chara_life.work_type.set(7, education_constant.TEACHER_WORK_TYPE)
            physical_exam.discard(physical_exam.WAITING, 1)
            self.world.move(1, ["中枢", "博士房间"])
            self.world.move(0, ["中枢", "博士房间"])
        core.reset_state(kernel_data.reprojected(core.state()))
        w3 = core.world()
        m3, eng3, cbs3 = self._build_live_engine(mod, w3, enum_syms)
        self._assert_all_premises_match(
            eng3, w3, m3, cbs3, (1, 7), "sunday_modes_and_same_room"
        )
        self._assert_zero_deopts(eng3)
