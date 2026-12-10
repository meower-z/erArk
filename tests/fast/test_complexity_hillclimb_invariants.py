"""
复杂度修复保留项核心不变量与回归测试
======================================
验证保留的算法级优化的语义等价性与边界安全：
- TargetLeft 读追踪订阅收窄；
- plugins/expr 纯 Python 求值器的 DAG 记忆化、全局子句懒共享、短路除零安全与真实 Rust 路径一致性；
- clothing.py 对 config_clothing_tem 的索引结果顺序一致性与重载失效安全。
"""

from __future__ import annotations

import copy
from dataclasses import replace

from Script.Config import game_config
from Script.Core import constant
from Script.Design import character_behavior, clothing
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import activity, flags, identity
from Script.Modules.gameplay_resolution import actions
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
    """验证触发器读订阅收窄、纯 Python 表达式记忆化/Rust 一致性与服装索引不变量。"""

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

    def test_expr_py_shared_global_clause_short_circuit_div_zero_safe(
        self,
    ) -> None:
        """纯 Python 表达式引擎的全局子句懒共享不得提前求值短路分支中的除零表达式，且与真实 Rust 一致。"""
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
            py_effects = eval_time_elapse_py(
                st_end,
                start,
                end,
                hook._char_rules,
                hook._global_rules,
                hook._has_dup_char_targets,
                hook._has_dup_global_targets,
                hook._py_global_ids,
            )
            self.assertEqual(hook.evaluate(st_end, start, end), py_effects)
            after_py = core.preview(st_end, py_effects)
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

    def test_clothing_index_matches_full_table_scan_order(self) -> None:
        """内衣与袜子索引与全表遍历结果及顺序逐项一致，且表重载后自动失效重建。"""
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

        first_key = next(iter(game_config.config_clothing_tem))
        orig_item = game_config.config_clothing_tem[first_key]
        before_idx = clothing._get_clothing_index()
        try:
            game_config.config_clothing_tem[first_key] = copy.copy(orig_item)
            after_idx = clothing._get_clothing_index()
            self.assertIsNot(after_idx, before_idx)
        finally:
            game_config.config_clothing_tem[first_key] = orig_item
            clothing.clear_clothing_index()
