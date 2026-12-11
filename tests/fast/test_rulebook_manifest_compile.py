"""声明式目标前提清单完整性、访问器解析与 ERAR 编译往返测试。"""

from Script.Config import game_config
from Script.Core import num
from Script.Design import game_time, handle_premise
from Script.Design.handle_premise import state_views
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    body_manage,
    chara_life,
    dirty,
    entertainment,
    flags,
    h_meters,
    h_state,
    hypnosis,
    identity,
    location,
    modes,
    needs,
    official,
    physical_exam,
    playthrough,
    pregnancy,
    relations,
    work,
)
from Script.Modules.gameplay_resolution import rulebook_manifest as rm
from plugins.rulec import (
    AccessorKind,
    DepClass,
    compile_bundle,
    decode_program,
)
from tests.fast.base import FastTestCase


class RulebookManifestCompileTest(FastTestCase):
    """验证声明式清单完整性、真实模块访问器、全量打包与 ERAR 往返。"""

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
            "abilities": abilities,
            "action_info": action_info,
            "activity": activity,
            "body_manage": body_manage,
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
            "identity": identity,
            "location": location,
            "modes": modes,
            "needs": needs,
            "num": num,
            "official": official,
            "physical_exam": physical_exam,
            "playthrough": playthrough,
            "pregnancy": pregnancy,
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
