"""整数时钟辅助、异常位常量映射与目标前提声明式清单的快速测试。"""

import datetime
from types import MappingProxyType

from Script.Config import game_config
from Script.Core import constant, num
from Script.Design import game_time, handle_premise
from Script.Design.handle_premise import handle_premise_time, state_views
from Script.Kernel import core
from Script.Modules.domains import (
    action_info,
    activity,
    chara_life,
    dirty,
    entertainment,
    flags,
    h_meters,
    h_state,
    hypnosis,
    location,
    modes,
    needs,
    official,
    playthrough,
    relations,
    work,
)
from Script.Modules.gameplay_resolution import rulebook_manifest as rm
from Script.System.Education_System import education_constant
from plugins.rulec import (
    AccessorKind,
    DepClass,
    Opcode,
    compile_bundle,
    decode_program,
)
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase
from tests.fast.test_rulec_regressions import run_vm


class RulebookManifestTest(FastTestCase):
    """验证整数时钟辅助、行为开始时间访问器、异常位展开与声明式清单。"""

    def test_integer_clock_helpers_match_game_time_at_and_now(self) -> None:
        """clock_hour / clock_minute / clock_day_of_week 与 GameTime 一致。"""
        anchor_m = game_time.minutes(game_time.CALENDAR_ANCHOR)
        samples = (
            172_800,
            172_801,
            174_239,
            174_240,
            anchor_m - game_time.MINUTES_PER_DAY,
            anchor_m,
            anchor_m + 8 * 60 + 40,
            anchor_m + 23 * 60 + 59,
            anchor_m + 6 * game_time.MINUTES_PER_DAY + 13 * 60 + 5,
            anchor_m + game_time.YEAR_DAY * game_time.MINUTES_PER_DAY + 45,
        )
        for m in samples:
            dt = game_time.at(m)
            self.assertEqual(game_time.clock_hour(m), dt.hour, m)
            self.assertEqual(game_time.clock_minute(m), dt.minute, m)
            self.assertEqual(game_time.clock_day_of_week(m), dt.weekday(), m)
        now_dt = game_time.now()
        self.assertEqual(game_time.clock_hour(), now_dt.hour)
        self.assertEqual(game_time.clock_minute(), now_dt.minute)
        self.assertEqual(game_time.clock_day_of_week(), now_dt.weekday())
        self.assertEqual(
            game_time.get_week_day_text(),
            game_config.config_week_day[now_dt.weekday()].name,
        )
        self.assertFalse(hasattr(game_time, "working"))
        self.assertFalse(hasattr(game_time, "behavior_start_minutes"))

    def test_behavior_start_time_and_work_entertainment_helpers(self) -> None:
        """activity.behavior_start_time 支持 StateView 且与原 datetime 一致。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.writing():
            activity.set_behavior(1)
        self.assertEqual(activity.behavior_start_time(1), 0)
        self.assertEqual(activity.behavior_start_time(1, core.state()), 0)
        self.assertEqual(game_time.judge_work_today(1), 1)
        self.assertEqual(game_time.judge_entertainment_time(1), 0)

        anchor = game_time.GameTime(2019, 3, 1, 0, 0)
        for day_off in range(7):
            dt = anchor + datetime.timedelta(days=day_off)
            with kernel_data.writing():
                behave(1, constant.Behavior.WAIT, start_time=dt)
            expected_min = game_time.minutes(dt)
            self.assertEqual(activity.behavior_start_time(1), expected_min)
            self.assertEqual(
                activity.behavior_start_time(1, core.state()), expected_min
            )
            expected_work = 1 if dt.weekday() < 6 else 0
            self.assertEqual(game_time.judge_work_today(1), expected_work)

        for hour in range(24):
            dt = game_time.GameTime(2020, 12, 22, hour, 15)
            with kernel_data.writing():
                behave(1, constant.Behavior.WAIT, start_time=dt)
            expected_slot = (
                1
                if 9 <= hour < 12
                else 2 if 14 <= hour < 18 else 3 if 19 <= hour < 22 else 0
            )
            self.assertEqual(
                game_time.judge_entertainment_time(1), expected_slot
            )

    def test_time_premises_match_expected_weights_and_boundaries(self) -> None:
        """时间前提在关键边界、休息日、学生岗及未设开始时间下保持精确等价。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")

        with kernel_data.writing():
            activity.set_behavior(1)
            kernel_data.set_needs(1, tired=num.from_int(0))
        self.assertEqual(
            handle_premise_time.handle_tired_ge_75_or_sleep_time(1), 0
        )

        workday = game_time.GameTime(2019, 3, 1, 8, 40)
        self.assertEqual(workday.weekday(), 4)
        sunday = workday + datetime.timedelta(days=2)
        self.assertEqual(sunday.weekday(), 6)

        with kernel_data.writing():
            behave(0, constant.Behavior.WAIT, start_time=workday)
            behave(1, constant.Behavior.WAIT, start_time=workday)
            chara_life.work_type.set(1, 11)
        self.assertTrue(state_views.global_work_today_0())
        self.assertEqual(handle_premise_time.handle_to_work_time(1), 50)
        self.assertEqual(handle_premise_time.handle_work_time(1), 0)
        self.assertEqual(
            handle_premise_time.handle_to_work_time_or_work_time(1), 1
        )
        self.assertEqual(handle_premise_time.handle_eat_time(1), 1)
        self.assertEqual(handle_premise_time.handle_time_morning(1), 0)

        before_to_work = game_time.GameTime(2019, 3, 1, 8, 39)
        with kernel_data.writing():
            behave(1, constant.Behavior.WAIT, start_time=before_to_work)
        self.assertEqual(handle_premise_time.handle_to_work_time(1), 0)

        daytime_work = game_time.GameTime(2019, 3, 1, 10, 0)
        with kernel_data.writing():
            behave(1, constant.Behavior.WAIT, start_time=daytime_work)
        self.assertEqual(handle_premise_time.handle_work_time(1), 50)
        self.assertEqual(
            handle_premise_time.handle_all_entertainment_time(1), 0
        )
        self.assertEqual(
            handle_premise_time.handle_not_all_entertainment_time(1), 50
        )

        with kernel_data.writing():
            chara_life.work_type.set(1, education_constant.STUDENT_WORK_TYPE)
        self.assertEqual(
            handle_premise_time.handle_all_entertainment_time(1), 50
        )
        self.assertEqual(
            handle_premise_time.handle_not_all_entertainment_time(1), 0
        )

        with kernel_data.writing():
            chara_life.work_type.set(1, 11)
            behave(0, constant.Behavior.WAIT, start_time=sunday)
        self.assertFalse(state_views.global_work_today_0())
        self.assertEqual(handle_premise_time.handle_work_time(1), 0)
        self.assertEqual(
            handle_premise_time.handle_all_entertainment_time(1), 50
        )

        late_night = game_time.GameTime(2019, 3, 1, 23, 0)
        with kernel_data.writing():
            behave(1, constant.Behavior.WAIT, start_time=late_night)
            action_info.set(0, "plan_to_sleep_time", (22, 30))
        self.assertEqual(handle_premise_time.handle_shower_time(1), 800)
        self.assertEqual(handle_premise_time.handle_not_shower_time(1), 0)
        self.assertEqual(handle_premise_time.handle_sleep_time(1), 200)
        self.assertEqual(handle_premise_time.handle_not_sleep_time(1), 0)
        self.assertEqual(
            handle_premise_time.handle_night_salutation_time(1), 50
        )
        self.assertEqual(
            handle_premise_time.handle_tired_ge_75_or_sleep_time(1), 200
        )

        morning = game_time.GameTime(2019, 3, 1, 7, 15)
        with kernel_data.writing():
            behave(1, constant.Behavior.WAIT, start_time=morning)
            action_info.set(0, "plan_to_wake_time", (7, 0))
        self.assertEqual(handle_premise_time.handle_time_morning(1), 1)
        self.assertEqual(
            handle_premise_time.handle_morning_salutation_time(1), 125
        )
        self.assertEqual(
            handle_premise_time.handle_before_morning_salutation_time(1), 0
        )

    def test_normal_handlers_constant_and_combo_helper_unrolling(self) -> None:
        """_NORMAL_HANDLERS 不可变，且 rulec 自动展开常量元组辅助调用。"""
        handlers = handle_premise._NORMAL_HANDLERS
        self.assertIsInstance(handlers, MappingProxyType)
        self.assertEqual(tuple(handlers.keys()), (1, 2, 3, 4, 5, 6, 7))
        for bit in range(1, 8):
            self.assertIs(
                handlers[bit], getattr(handle_premise, f"handle_normal_{bit}")
            )

        manifest = rm.build_target_manifest()
        prog = compile_bundle(
            manifest.rules,
            manifest.env,
            targets=manifest.targets,
            tiers=manifest.tiers,
            premise_order=manifest.premise_order,
            strict=False,
        )
        expected_calls = {
            "normal_all": 7,
            "normal_1267": 4,
            "normal_123467": 6,
            "unnormal_2": 1,
            "unnormal_27": 2,
            "normal_all_except_special_hypnosis": 3,
        }
        for name, call_count in expected_calls.items():
            fir = prog.function(name)
            self.assertFalse(fir.is_cold, f"{name}: {fir.blocker}")
            calls = [
                ins for ins in fir.instructions if ins.op is Opcode.CALL_RULE
            ]
            self.assertEqual(len(calls), call_count, name)

    def test_compiled_fixed_point_and_row_cid_parity(self) -> None:
        """验证定点前提无二次缩放，且 cid!=row 时比较与调用语义与 Python 一致。"""
        m = rm.build_target_manifest()
        prog = compile_bundle(
            m.rules,
            m.env,
            targets=m.targets,
            tiers=m.tiers,
            premise_order=m.premise_order,
            strict=False,
        )
        snap = m.env.schema
        art = prog.artifact
        r2c = {0: 7, 5: 0}
        c2r = {7: 0, 0: 5}

        tired_slot = snap.char_slot(needs.KEY, "tired").slot_id
        urine_slot = snap.char_slot(needs.KEY, "urine").slot_id
        for pname in ("tired_ge_10", "tired_l_100"):
            fir = prog.function(pname)
            self.assertFalse(fir.is_cold, f"{pname}: {fir.blocker}")
            ops = {ins.op for ins in fir.instructions}
            self.assertNotIn(Opcode.FX_CMP_INT, ops, pname)
        extra_prog = compile_bundle(
            {
                "tired_ge_75_or_sleep_time": (
                    handle_premise_time.handle_tired_ge_75_or_sleep_time
                ),
                "pl_urinate_le_49": handle_premise.handle_pl_urinate_le_49,
            },
            m.env,
            strict=True,
        )
        for pname in ("tired_ge_75_or_sleep_time", "pl_urinate_le_49"):
            self.assertNotIn(
                Opcode.FX_CMP_INT,
                {i.op for i in extra_prog.function(pname).instructions},
                pname,
            )
        self.assertEqual(
            run_vm(
                extra_prog.artifact,
                0,
                [0],
                char_cells={(0, tired_slot): 160 * 7400 + 1},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(
                extra_prog.artifact,
                0,
                [0],
                char_cells={(0, tired_slot): 160 * 7400},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )
        self.assertEqual(
            run_vm(
                extra_prog.artifact,
                1,
                [0],
                char_cells={(5, urine_slot): 240 * 4900},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(
                extra_prog.artifact,
                1,
                [0],
                char_cells={(5, urine_slot): 240 * 4900 + 1},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["tired_ge_10"],
                [0],
                char_cells={(0, tired_slot): 160 * 1000},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["tired_ge_10"],
                [0],
                char_cells={(0, tired_slot): 160 * 1000 - 1},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["tired_l_100"],
                [0],
                char_cells={(0, tired_slot): 160 * num.SCALE},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )

        asst_fn = prog.function("is_assistant")
        self.assertFalse(asst_fn.is_cold, asst_fn.blocker)
        self.assertIn(
            Opcode.LD_CID_OF_ROW, {i.op for i in asst_fn.instructions}
        )
        asst_slot = snap.char_slot(relations.assistant_character_id.key).slot_id
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["is_assistant"],
                [0],
                char_cells={(5, asst_slot): 7, (0, asst_slot): 99},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["is_assistant"],
                [5],
                char_cells={(5, asst_slot): 0},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )

        work_fn = prog.function("work_time")
        self.assertFalse(work_fn.is_cold, work_fn.blocker)
        self.assertIn(
            Opcode.LD_ROW_OF_CID, {i.op for i in work_fn.instructions}
        )
        st_slot = snap.char_slot(activity.BEHAVIOR, "start_time").slot_id
        workday_10 = game_time.minutes(game_time.GameTime(2019, 3, 1, 10, 0))
        sunday_10 = game_time.minutes(game_time.GameTime(2019, 3, 3, 10, 0))
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["work_time"],
                [0],
                char_cells={(0, st_slot): workday_10, (5, st_slot): sunday_10},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            0,
        )
        self.assertEqual(
            run_vm(
                art,
                prog.fn_index["work_time"],
                [0],
                char_cells={(0, st_slot): workday_10, (5, st_slot): workday_10},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            50,
        )

    def test_manifest_completeness_accessors_and_erar_roundtrip(self) -> None:
        """声明式清单动态覆盖全部目标、分层、门控前提、真实访问器与编码往返。"""
        m1 = rm.build_target_manifest()
        m2 = rm.build_target_manifest()
        self.assertEqual(m1.config_hash, m2.config_hash)
        self.assertEqual(m1.env.calendar.day_offset, game_time.CLOCK_DOW_OFFSET)
        self.assertIsNone(m1.env.room_col_slot)
        expected_target_prems = tuple(
            sorted(
                {
                    p
                    for ps in game_config.config_target_premise_data.values()
                    for p in ps
                }
            )
        )
        self.assertGreater(len(m1.target_premise_names), 0)
        self.assertEqual(m1.target_premise_names, expected_target_prems)
        self.assertTrue(
            {
                "work_time",
                "all_entertainment_time",
                "normal_all",
                "normal_all_except_special_hypnosis",
                "is_assistant",
            }.issubset(set(m1.gate_premise_names))
        )
        self.assertEqual(len(m1.targets), len(game_config.config_target))
        self.assertEqual(
            len(m1.tiers), len(game_config.config_target_type_index)
        )
        self.assertLessEqual(len(m1.premise_order), rm.MAX_MEMO_PREMISES)
        self.assertEqual(len(set(m1.premise_order)), len(m1.premise_order))
        self.assertEqual(
            set(m1.target_premise_names) | set(m1.gate_premise_names),
            set(m1.premise_order),
        )

        mod_ns: dict[str, object] = {
            "action_info": action_info,
            "activity": activity,
            "chara_life": chara_life,
            "core": core,
            "dirty": dirty,
            "entertainment": entertainment,
            "flags": flags,
            "game_time": game_time,
            "h_meters": h_meters,
            "h_state": h_state,
            "handle_premise": handle_premise,
            "hypnosis": hypnosis,
            "location": location,
            "modes": modes,
            "needs": needs,
            "official": official,
            "playthrough": playthrough,
            "relations": relations,
            "state_views": state_views,
            "work": work,
        }
        for bad in (
            "action_info.of",
            "h_state.of",
            "dirty.of",
            "pregnancy.of",
        ):
            self.assertNotIn(bad, m1.env.accessors)
        snap = m1.env.schema
        for path, pat in m1.env.accessors.items():
            if "." in path:
                mod_name, attr_name = path.split(".", 1)
                self.assertIn(mod_name, mod_ns, path)
                self.assertTrue(
                    callable(getattr(mod_ns[mod_name], attr_name, None)), path
                )
            if pat.kind in (AccessorKind.CHAR_COL, AccessorKind.REF_ROW):
                if pat.field_arg_index is None:
                    snap.char_slot(pat.table, pat.field)
                else:
                    self.assertTrue(
                        any(t == pat.table for t, _ in snap.char_columns), path
                    )
            elif pat.kind is AccessorKind.CHAR_STRUCT:
                self.assertTrue(
                    any(t == pat.table for t, _ in snap.char_columns), path
                )
            elif pat.kind is AccessorKind.GLOBAL_COL:
                snap.global_slot(pat.table, pat.field)

        ranks = [t.sort_rank for t in m1.targets]
        self.assertEqual(sorted(ranks), list(range(len(m1.targets))))
        for spec, tid in zip(m1.targets, m1.target_names, strict=True):
            cfg = game_config.config_target[tid]
            self.assertEqual(spec.outcome_id, int(cfg.state_machine_id))
            expected_prems = game_config.sorted_target_premises(tid)
            actual_prems = tuple(
                m1.premise_order[pid] for pid in spec.premise_ids
            )
            self.assertEqual(actual_prems, expected_prems)
            for pid in spec.premise_ids:
                word, bit = divmod(pid, 64)
                self.assertTrue((spec.req_mask[word] >> bit) & 1)

        for tier in m1.tiers:
            actual_tids = tuple(
                m1.target_names[idx] for idx in tier.target_indices
            )
            expected_tids = tuple(
                game_config.config_target_type_index[tier.tier_id]
            )
            self.assertEqual(actual_tids, expected_tids)
            self.assertEqual(
                tier.priority_threshold, rm.TIER_PRIORITY_THRESHOLD
            )

        prog = compile_bundle(
            m1.rules,
            m1.env,
            targets=m1.targets,
            tiers=m1.tiers,
            premise_order=m1.premise_order,
            strict=False,
        )
        for name in (
            "work_time",
            "to_work_time",
            "to_work_time_or_work_time",
            "all_entertainment_time",
            "not_all_entertainment_time",
            "sleep_time",
            "not_sleep_time",
            "shower_time",
            "not_shower_time",
            "eat_time",
            "launch_time",
            "time_morning",
        ):
            fir = prog.function(name)
            self.assertFalse(fir.is_cold, f"{name}: {fir.blocker}")
            self.assertNotEqual(fir.dep_class, DepClass.UNCACHEABLE, name)

        raw = prog.to_bytes()
        decoded = decode_program(raw)
        self.assertEqual(prog.artifact.config_hash, m1.config_hash)
        self.assertEqual(decoded.layout_hash, prog.artifact.layout_hash)
        self.assertEqual(len(decoded.targets), len(m1.targets))
        self.assertEqual(len(decoded.tiers), len(m1.tiers))
        self.assertEqual(len(decoded.premises), len(m1.premise_order))
        self.assertEqual(core.clock(), game_time.minutes(game_time.now()))
