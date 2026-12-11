"""真实 182 目标 / 240 目标前提的独立 CLI 子进程与多场景 live VmEngine 对拍慢速测试。"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
from typing import TYPE_CHECKING, Any
from unittest import mock

from tests import kernel_data
from tests.chara_activity import behave
from tests.slow.base import SmallWorldTestCase

if TYPE_CHECKING:
    from Script.Kernel import world as kworld
    from Script.Modules.gameplay_resolution import rulebook_manifest as rm


def _sync_enum_codes(
    w: kworld.World, symbols: tuple[str, ...]
) -> dict[str, int]:
    """将编译期字符串符号同步驻留到目标 World 的 EnumInterner 并返回编码映射。"""
    return {sym: w._interner.intern(sym) for sym in symbols}


class RulecRealPremisesSlowTest(SmallWorldTestCase):
    """验证独立 build_rules 子进程及多场景 live VmEngine 全量对拍（含 AUDIT_MEMO）。"""

    def _native_mod(self) -> ModuleType:
        from Script.Kernel import _native

        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def _assert_zero_deopts(self, eng: Any) -> None:
        yc = eng.stats()["yield_counts"]
        self.assertEqual(yc.get("DeoptTrap", 0), 0)
        self.assertEqual(yc.get("DeoptOverflow", 0), 0)
        self.assertEqual(yc.get("DeoptSpill", 0), 0)
        self.assertEqual(yc.get("StepFailed", 0), 0)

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
        from Script.Kernel import core
        from Script.Modules.gameplay_resolution import rulebook_manifest as rm
        from Script.Modules.gameplay_resolution._rulebook_escapes import (
            resolve_escape_callback,
        )
        from plugins.rulec import compile_pick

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

    def test_build_rules_cli_subprocess_matches_live_world_layout(
        self,
    ) -> None:
        """独立子进程执行 tools/build_rules.py 产出完整后端布局哈希并可被 live VmEngine 执行。"""
        from Script.Kernel import _native, core
        from Script.Modules.gameplay_resolution import rulebook_manifest as rm
        from Script.Modules.gameplay_resolution._rulebook_escapes import (
            resolve_escape_callback,
        )
        from plugins.rulec import compile_pick, decode_program
        from tools import build_rules as build_rules_tool

        manifest = rm.build_target_manifest()
        report = compile_pick.compile_pick_manifest(manifest, strict=False)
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
            self.small_world.chara(0, "博士")
            self.small_world.chara(1, "阿米娅")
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

    def test_live_vm_differential_parity_across_world_fixtures_and_memo(
        self,
    ) -> None:
        """在 live VmEngine（含 AUDIT_MEMO）下对全部目标与门控前提做多场景精确对拍。"""
        from Script.Core import constant, num
        from Script.Design import game_time
        from Script.Kernel import core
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
        from Script.System.Education_System import education_constant
        from plugins.rulec import compile_pick

        mod = self._native_mod()
        base_manifest = rm.build_target_manifest()
        base_report = compile_pick.compile_pick_manifest(
            base_manifest, strict=False
        )
        enum_syms = compile_pick.collect_enum_symbols(
            base_manifest.env, base_report.program
        )
        self.small_world.chara(0, "博士")
        self.small_world.chara(1, "阿米娅")
        self.small_world.chara(7, "凯尔希")

        workday_morning = game_time.GameTime(2019, 3, 1, 8, 45)
        with kernel_data.writing():
            behave(0, constant.Behavior.WAIT, start_time=workday_morning)
            behave(1, constant.Behavior.WAIT, start_time=workday_morning)
            behave(7, constant.Behavior.WAIT, start_time=workday_morning)
            chara_life.work_type.set(1, 11)
            chara_life.work_type.set(7, education_constant.STUDENT_WORK_TYPE)
        core.reset_state(kernel_data.reprojected(core.world()))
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
            self.small_world.move(1, ["生娱", "食堂"])
            self.small_world.move(7, ["大浴场", "温泉"])
            activity.set_target(7, 1)
        core.reset_state(kernel_data.reprojected(core.world()))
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
            self.small_world.move(1, ["中枢", "博士房间"])
            self.small_world.move(0, ["中枢", "博士房间"])
        core.reset_state(kernel_data.reprojected(core.world()))
        w3 = core.world()
        m3, eng3, cbs3 = self._build_live_engine(mod, w3, enum_syms)
        self._assert_all_premises_match(
            eng3, w3, m3, cbs3, (1, 7), "sunday_modes_and_same_room"
        )
        self._assert_zero_deopts(eng3)
