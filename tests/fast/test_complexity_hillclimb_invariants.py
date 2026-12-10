"""
复杂度修复波次核心不变量与回归测试
==================================
验证以下算法级优化的语义等价性与边界安全：
- BecomeTired 稀疏谓词桶（PRED_BECOME_TIRED_DUE）与 TargetLeft 读追踪订阅收窄；
- PRED_SLEEP_PILLS、PRED_NONZERO_STATUS 与 PRED_SPECIAL_TALENT_DUE 增量维护与短路回退；
- TargetTierFilter 稀疏必要门控分桶对高优先级与动态回退规则的等价性；
- plugins/expr 纯 Python 求值器的子表达式记忆化、全局子句懒共享及短路除零安全。
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

from Script.Config import game_config
from Script.Core import constant
from Script.Design import (
    character_behavior,
    clothing,
    game_time,
    handle_talent,
    npc_ai_target_filter,
)
from Script.Design.handle_premise import (
    handle_premise_first,
    state_views,
)
from Script.Kernel import core, state as kernel_state
from Script.Modules import load_order
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    activity_record,
    first_record,
    flags,
    h_state,
    identity,
    modes,
    needs,
    status,
)
from Script.Modules.gameplay_resolution import (
    actions,
    events,
    talent_index,
    view_cache,
)
from plugins import character_predicate_index as cpi, working_buffer as working
from plugins.expr import (
    BoolExpr,
    ChangeRule,
    FormulaExpr,
    compile_time_elapse_hook,
)
from plugins.expr._native_callbacks_py import eval_time_elapse_py
from tests import kernel_data
from tests.chara_activity import aim, place, stand
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy
from tests.world import DEFAULT_SCENE

OTHER_SCENE = ["0", "1"]


class ComplexityHillclimbInvariantsTest(FastTestCase):
    """验证各稀疏索引、触发器读订阅、AI 目标分桶与纯 Python 表达式 CSE 的核心不变量。"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        for cid in (0, 1, 2):
            place(cid, DEFAULT_SCENE)
            stand(cid, constant.Behavior.SHARE_BLANKLY)
            kernel_data.set_needs(
                cid,
                hit=100,
                hit_max=100,
                mana=100,
                mana_max=100,
                tired=10,
                hunger=20,
                urine=10,
                milk=0,
                desire=0,
                drunk=0,
            )
            aim(cid, cid)

    def test_become_tired_sparse_bucket_and_trigger_parity(self) -> None:
        """PRED_BECOME_TIRED_DUE 仅在体力 <= 1 且未疲劳且未死亡时入桶，并与 BecomeTired 触发一致。"""
        self.assertEqual(
            cpi.members(core.state(), events.PRED_BECOME_TIRED_DUE), ()
        )
        self.assertIsNone(core._trigger(events.become_tired.name, core.state()))

        kernel_data.set_needs(2, hit=1)
        kernel_data.set_needs(1, hit=1)
        self.assertEqual(
            cpi.members(core.state(), events.PRED_BECOME_TIRED_DUE),
            ("1", "2"),
        )
        self.assertEqual(
            core._trigger(events.become_tired.name, core.state()), "1"
        )

        kernel_data.put(flags.set, 1, tired=True)
        self.assertEqual(
            cpi.members(core.state(), events.PRED_BECOME_TIRED_DUE),
            ("2",),
        )
        self.assertEqual(
            core._trigger(events.become_tired.name, core.state()), "2"
        )

        kernel_data.set_world(modes.set_time_stop, True)
        self.assertIsNone(core._trigger(events.become_tired.name, core.state()))
        kernel_data.set_world(modes.set_time_stop, False)

        kernel_data.set_needs(2, hit=50)
        self.assertEqual(
            cpi.members(core.state(), events.PRED_BECOME_TIRED_DUE), ()
        )

    def test_target_left_does_not_read_action_or_flags_for_self_target(
        self,
    ) -> None:
        """交互对象为自身时 TargetLeft 不应订阅 action 或 flags 槽，外部对象离场时照常触发。"""
        game = core.state()
        spec = core._event_specs[actions.target_left.name]
        data, reads = core._eval_trigger_check(spec, "1", game)
        self.assertIsNone(data)
        self.assertNotIn(("a", "1"), reads)
        self.assertNotIn(("c", "1", flags.KEY), reads)
        self.assertIn(("c", "1", activity.TARGET), reads)

        aim(1, 2)
        place(2, OTHER_SCENE)
        self.assertTrue(character_behavior.target_left(1, core.state()))

    def test_sleep_pills_and_nonzero_status_sparse_buckets(self) -> None:
        """PRED_SLEEP_PILLS 与 PRED_NONZERO_STATUS 随写入增量入桶/退桶，空桶时 O(1) 短路。"""
        with working.based_on(core.state()):
            self.assertFalse(state_views.has_any_sleep_pills())
            self.assertEqual(
                cpi.members(core.state(), status.PRED_NONZERO_STATUS), ()
            )

        with working.based_on(core.state()) as buf:
            with h_state.editing(1) as hs:
                hs.body_item[9] = [9, 1, game_time.now()]
            status.add(1, 16, 25)
            core.reset_state(core.preview(core.state(), buf.effects()))

        self.assertEqual(
            cpi.members(core.state(), h_state.PRED_SLEEP_PILLS), ("1",)
        )
        self.assertEqual(
            cpi.members(core.state(), status.PRED_NONZERO_STATUS), ("1",)
        )
        with working.based_on(core.state()):
            self.assertTrue(state_views.has_any_sleep_pills())
            self.assertTrue(status.has_any_nonzero(1))
            self.assertFalse(status.has_any_nonzero(2))
            snap = npc_ai_target_filter.TargetSnapshot(1, {})
            self.assertTrue(snap.has_sleep_pills)
            matched = npc_ai_target_filter.get_target_filter(0).match(snap)
            self.assertIn("default210", {tid for _, tid in matched})

    def test_special_talent_due_bucket_gates_gain_talent_zero(self) -> None:
        """未满足特殊素质门槛时 PRED_SPECIAL_TALENT_DUE 为空；跨过门槛后 gain_talent(0) 正常授素。"""
        with working.based_on(core.state()) as buf:
            abilities.experience(1)[111] = 60
            core.reset_state(core.preview(core.state(), buf.effects()))

        self.assertEqual(
            cpi.members(core.state(), talent_index.PRED_SPECIAL_TALENT_DUE),
            ("1",),
        )
        with working.based_on(core.state()) as buf:
            handle_talent.gain_talent(1, 0)
            core.reset_state(core.preview(core.state(), buf.effects()))

        self.assertEqual(abilities.talent(1, core.state())[31], 1)
        self.assertEqual(
            cpi.members(core.state(), talent_index.PRED_SPECIAL_TALENT_DUE), ()
        )

    def test_expr_py_shared_global_clause_short_circuit_div_zero_safe(
        self,
    ) -> None:
        """纯 Python 表达式引擎的全局子句懒共享不得提前求值短路分支中的除零表达式。"""
        shared_cond = BoolExpr.and_(
            BoolExpr.attr_eq("global.guard_on", True),
            BoolExpr.cmp(
                "gt",
                FormulaExpr.div(
                    FormulaExpr.attr("global.num"),
                    FormulaExpr.attr("global.den"),
                ),
                FormulaExpr.const(0),
            ),
        )
        shared_step = FormulaExpr.add(
            FormulaExpr.attr("delta"),
            FormulaExpr.const(1),
        )
        r1 = ChangeRule(
            key="score_a",
            formula=shared_step,
            condition=BoolExpr.and_(
                BoolExpr.not_(BoolExpr.attr_eq("who", "0")),
                BoolExpr.or_(shared_cond, BoolExpr.attr_eq("global.alt", True)),
            ),
            mode="add",
        )
        r2 = ChangeRule(
            key="score_b",
            formula=FormulaExpr.mul(shared_step, FormulaExpr.const(2)),
            condition=BoolExpr.and_(
                BoolExpr.not_(BoolExpr.attr_eq("who", "0")),
                BoolExpr.or_(shared_cond, BoolExpr.attr_eq("global.alt", True)),
            ),
            mode="add",
        )
        with compile_time_elapse_hook(
            (r1, r2), name="test.cse_div_zero_safe"
        ) as hook:
            st = core.with_data(
                core.state(),
                {
                    "guard_on": False,
                    "num": 10,
                    "den": 0,
                    "alt": True,
                },
            )
            start = st.clock
            end = start + 5
            st_end = replace(st, clock=end)
            compiled_effects = hook.evaluate(st_end, start, end)
            interp_effects = eval_time_elapse_py(
                st_end,
                start,
                end,
                hook._char_rules,
                hook._global_rules,
                hook._has_dup_char_targets,
                hook._has_dup_global_targets,
                hook._py_global_ids,
            )
            self.assertEqual(compiled_effects, interp_effects)
            after_py = core.preview(st_end, compiled_effects)
            self.assertEqual(after_py.characters["1"].data["score_a"], 6)
            self.assertEqual(after_py.characters["1"].data["score_b"], 12)
            self.assertEqual(after_py.characters["2"].data["score_a"], 6)
            self.assertEqual(after_py.characters["2"].data["score_b"], 12)

            if hook.native_id is not None:
                toy = Toy()
                core.output_hook(core.time_elapse, native_id=hook.native_id)(
                    toy.own(hook)
                )
                try:
                    core.load((toy.module,))
                    chars_mut = st.characters.mutate()
                    for who, ch in st.characters.items():
                        chars_mut[who] = replace(
                            ch,
                            action=core.Action(
                                who, core.idle.name, None, start, 5
                            ),
                        )
                    st_run = replace(st, characters=chars_mut.finish())
                    core.reset_state(st_run)
                    eng = getattr(core, "_engine", None)
                    if eng is not None and hasattr(eng, "reset_stats"):
                        eng.reset_stats()
                    while core.state().clock < end:
                        core.step()
                    if eng is not None and hasattr(eng, "stats"):
                        self.assertGreater(
                            eng.stats().get("native_output_hits", 0), 0
                        )
                    after_rust = core.state()
                    for cid_key in ("1", "2"):
                        self.assertEqual(
                            after_py.characters[cid_key].data["score_a"],
                            after_rust.characters[cid_key].data["score_a"],
                        )
                        self.assertEqual(
                            after_py.characters[cid_key].data["score_b"],
                            after_rust.characters[cid_key].data["score_b"],
                        )
                finally:
                    core.load(load_order.LOAD_ORDER)

    def test_target_tier_filter_tracks_all_tier_0_entries(self) -> None:
        """Tier 0 稀疏分桶筛选器包含全部配置条目且长度与 config_target_type_index[0] 一致。"""
        tf = npc_ai_target_filter.get_target_filter(0)
        self.assertEqual(len(tf), len(game_config.config_target_type_index[0]))
        with working.based_on(core.state()):
            needs.set(1, tired=160)
            snap = npc_ai_target_filter.TargetSnapshot(1, {})
            matched = {tid for _, tid in tf.match(snap)}
            self.assertIn("default200", matched)

    def test_special_talent_predicates_owned_by_talent_index_and_off_needs(
        self,
    ) -> None:
        """特殊素质与泌乳谓词归属独立 gameplay_resolution.talent_index 模块且不再订阅 body.needs。"""
        special_entry = cpi._entries[talent_index.PRED_SPECIAL_TALENT_DUE]
        lact_entry = cpi._entries[talent_index.PRED_LACTATING_CANDIDATE]
        self.assertEqual(special_entry.owner, talent_index.__name__)
        self.assertEqual(lact_entry.owner, talent_index.__name__)
        self.assertNotIn(needs.KEY, special_entry.char_keys)
        self.assertNotIn(needs.KEY, lact_entry.char_keys)

    def test_expr_py_codegen_edge_cases_match_interpreter(self) -> None:
        """字节码编译器在 patch、exact 舍入、clamp、if_else 与 jitter 下与解释器完全等价。"""
        rules = (
            ChangeRule(
                key="bag",
                field="ratio",
                formula=FormulaExpr.clamp(
                    FormulaExpr.if_else(
                        BoolExpr.cmp(
                            "gt",
                            FormulaExpr.attr("bag.ratio"),
                            FormulaExpr.const(0),
                        ),
                        FormulaExpr.add(
                            FormulaExpr.attr("bag.ratio"),
                            FormulaExpr.div(
                                FormulaExpr.attr("delta"),
                                FormulaExpr.const(4),
                            ),
                        ),
                        FormulaExpr.const(1),
                    ),
                    FormulaExpr.const(0),
                    FormulaExpr.const(5),
                ),
                condition=BoolExpr.not_(BoolExpr.attr_eq("who", "0")),
                mode="value",
                round_mode="exact",
            ),
            ChangeRule(
                key="bag",
                field="bonus",
                formula=FormulaExpr.jitter(
                    FormulaExpr.mul(
                        FormulaExpr.attr("delta"), FormulaExpr.const(2)
                    ),
                    80,
                    120,
                    "test_salt",
                ),
                condition=BoolExpr.not_(BoolExpr.attr_eq("who", "0")),
                mode="add",
                round_mode="trunc",
            ),
        )
        with compile_time_elapse_hook(
            rules, name="test.codegen_edge_cases"
        ) as hook:
            st = core.with_value(
                core.state(),
                "1",
                "bag",
                {"ratio": Fraction(1, 2), "bonus": 3},
            )
            st = core.with_value(st, "2", "bag", {"ratio": 0, "bonus": 0})
            start = st.clock
            end = start + 3
            st_end = replace(st, clock=end)
            compiled = hook.evaluate(st_end, start, end)
            interp = eval_time_elapse_py(
                st_end,
                start,
                end,
                hook._char_rules,
                hook._global_rules,
                hook._has_dup_char_targets,
                hook._has_dup_global_targets,
                hook._py_global_ids,
            )
            self.assertEqual(compiled, interp)
            self.assertTrue(any(isinstance(e, core.Change) for e in compiled))

    def test_identity_cache_invalidates_on_mutation(self) -> None:
        """identity 表级缓存读取一致且在修改角色身份后立即反映新值。"""
        before = identity.of(1)
        self.assertEqual(before.name, "干员甲")
        self.assertIs(identity.of(1), before)
        with working.based_on(core.state()) as buf:
            identity.update(1, name="干员甲改")
            core.reset_state(core.preview(core.state(), buf.effects()))
        after = identity.of(1)
        self.assertEqual(after.name, "干员甲改")
        self.assertIsNot(after, before)

    def test_first_sex_in_today_integer_day_boundary(self) -> None:
        """整数分钟差判断与 game_time.count_day_for_datetime == 0 跨午夜及未来时间戳严格一致。"""
        base_clock = core.state().clock
        day_start = (base_clock // 1440) * 1440
        event_minute = day_start + 1400
        event_dt = game_time.at(event_minute)
        with working.based_on(core.state()) as buf:
            with first_record.editing(1) as fr:
                fr.first_part_sex_dict[6] = {
                    "time": event_dt,
                    "target_id": 0,
                    "target_name": "博士",
                    "place": "宿舍",
                    "behavior": "sex",
                }
            core.reset_state(core.preview(core.state(), buf.effects()))
        self.assertEqual(first_record.part_sex_minutes(1, 6), event_minute)
        for offset, expected in (
            (-1, 0),
            (0, 1),
            (100, 1),
            (1439, 1),
            (1440, 0),
        ):
            now_min = event_minute + offset
            core.reset_state(replace(core.state(), clock=now_min))
            ref = (
                1
                if game_time.count_day_for_datetime(
                    event_dt, game_time.at(now_min)
                )
                == 0
                else 0
            )
            self.assertEqual(expected, ref)
            self.assertEqual(
                handle_premise_first.handle_first_sex_in_today(1), expected
            )

    def test_clothing_index_matches_full_table_scan_order(self) -> None:
        """内衣与袜子索引与全表遍历结果及顺序逐项一致。"""
        adv = identity.of(1).adv
        expected_bra_nor = []
        expected_bra_loli = []
        expected_bra_h = []
        expected_pan_nor = []
        expected_pan_loli = []
        expected_pan_h = []
        expected_socks = []
        for cid, cloth in game_config.config_clothing_tem.items():
            if cloth.npc != 0 and cloth.npc != adv:
                continue
            if cloth.clothing_type == 6:
                if cloth.tag == 0:
                    expected_bra_nor.append(cid)
                elif cloth.tag == 1:
                    expected_bra_loli.append(cid)
                elif cloth.tag == 2:
                    expected_bra_h.append(cid)
            elif cloth.clothing_type == 9:
                if cloth.tag == 0:
                    expected_pan_nor.append(cid)
                elif cloth.tag == 1:
                    expected_pan_loli.append(cid)
                elif cloth.tag == 2:
                    expected_pan_h.append(cid)
            elif cloth.clothing_type == 10:
                expected_socks.append(cid)
        buckets = clothing._underwear_buckets_for_adv(adv)
        self.assertEqual(list(buckets[0]), expected_bra_nor)
        self.assertEqual(list(buckets[1]), expected_bra_loli)
        self.assertEqual(list(buckets[2]), expected_bra_h)
        self.assertEqual(list(buckets[3]), expected_pan_nor)
        self.assertEqual(list(buckets[4]), expected_pan_loli)
        self.assertEqual(list(buckets[5]), expected_pan_h)
        self.assertEqual(list(clothing._socks_for_adv(adv)), expected_socks)

    def test_action_info_and_activity_record_structural_sharing(self) -> None:
        """activity_record 空基座快路径与无变更短路保持对象恒等。"""
        rec = activity_record.record(
            kernel_state.EMPTY_DATA,
            {"behavior_id": "move", "duration": 5},
            activity_record.Behavior,
        )
        same = activity_record.record(
            rec, {"duration": 5}, activity_record.Behavior
        )
        self.assertIs(same, rec)
        with working.based_on(core.state()) as buf:
            action_info.record_move(1, ["0", "0"])
            action_info.record_move(1, ["0", "1"])
            core.reset_state(core.preview(core.state(), buf.effects()))
        self.assertEqual(
            action_info.get(1, "past_move_position_list"),
            [["0", "0"], ["0", "1"]],
        )

    def test_view_cache_does_not_hold_strong_gamestate_reference(self) -> None:
        """view_cache 缓存键仅记录整数映射标识，不强引用旧 GameState。"""
        view_cache.clear_cache()
        with working.based_on(core.state()):
            state_views.room_conscious_awake_npcs("0/0")
        self.assertIsInstance(view_cache._cached_sig, tuple)
        self.assertTrue(all(type(x) is int for x in view_cache._cached_sig))
