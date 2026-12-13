"""
plugins.npc_decision_registry 决策登记表与 NPC AI 接入快速测试
==============================================================
验证 NpcDecisionRegistry 参数校验、重复拒绝、确定性分层排序、SyntheticView 纯求值、
infra 导入边界、contract.on_activate 会话联动与 handle_npc_ai/choose 集成消费。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import types
from typing import cast
from unittest import mock

from plugins import npc_decision_registry as decision_plugin
from plugins.npc_decision_registry import _models, _registry
from Script.Core import constant
from Script.Design import handle_npc_ai
from Script.Kernel import contract
from Script.Modules.domains import flags, modes
from Script.Modules.npc_action_choice import choose
from tests import kernel_data
from tests.fast.base import FastTestCase


class NpcDecisionRegistryUnitTest(FastTestCase):
    """纯单元校验：入参边界、冲突拒绝、排序、SyntheticView 求值与 infra 导入边界"""

    def test_validation_and_plan_invariants(self) -> None:
        """非法参数与非法返回值均按预期抛 ValueError 或 TypeError。"""
        with self.assertRaises(ValueError):
            decision_plugin.DecisionPlan(action_id="", duration=1)
        with self.assertRaises(ValueError):
            decision_plugin.DecisionPlan(action_id="a.act", duration=0)
        with self.assertRaises(ValueError):
            decision_plugin.DecisionPlan(
                action_id="a.act", duration=cast(int, True)
            )

        reg = decision_plugin.NpcDecisionRegistry()
        with self.assertRaises(ValueError):
            reg.register_rule("", 11, "a.d", owner="a")
        with self.assertRaises(TypeError):
            reg.register_rule("a.r", cast(int, True), "a.d", owner="a")
        with self.assertRaises(ValueError):
            reg.register_rule("a.r", 11, "", owner="a")
        with self.assertRaises(ValueError):
            reg.register_rule("a.r", 11, cast(int, False), owner="a")
        with self.assertRaises(TypeError):
            reg.register_rule("a.r", 11, "a.d", premises="bad", owner="a")
        with self.assertRaises(ValueError):
            reg.register_rule("a.r", 11, "a.d")
        with self.assertRaises(TypeError):
            reg.register_rule(
                "a.r",
                11,
                "a.d",
                evaluator=cast(decision_plugin.CandidateEvaluator, 123),
                owner="a",
            )
        with self.assertRaises(TypeError):
            reg.register_rule("a.r", 11, "a.d", owner="a", order=cast(int, 1.5))
        with self.assertRaises(TypeError):
            reg.register_rule(
                "a.r", 11, "a.d", owner="a", always_on=cast(bool, 1)
            )
        with self.assertRaises(TypeError):
            reg.register_builder(
                "a.d",
                cast(decision_plugin.DecisionBuilder, 123),
                owner="a",
            )
        with self.assertRaises(TypeError):
            reg.on_rebuild(cast(Callable[[], None], 123))

        reg.register_rule(
            "a.bad_eval",
            11,
            "a.d",
            evaluator=cast(
                decision_plugin.CandidateEvaluator, lambda _v, _w: "bad"
            ),
            owner="a",
        )
        reg.register_rule(
            "a.needs_prem", 11, "a.d", premises=("p1",), owner="a"
        )
        reg.register_builder(
            "a.bad_plan",
            cast(decision_plugin.DecisionBuilder, lambda _v, _w: "not_plan"),
            owner="a",
        )
        reg.rebuild(("a",))
        view = contract.SyntheticView(clock=10, characters={"1": {}})
        bad_rule = reg.get_rule("a.bad_eval")
        prem_rule = reg.get_rule("a.needs_prem")
        assert bad_rule is not None and prem_rule is not None

        with self.assertRaises(TypeError):
            reg.evaluate_rule(bad_rule, view, "1")
        with self.assertRaises(ValueError):
            reg.evaluate_rule(prem_rule, view, "1")
        with self.assertRaises(TypeError):
            reg.collect_decision("a.bad_plan", view, "1")
        with self.assertRaises(KeyError):
            reg.collect_decision("a.missing", view, "1")

    def test_lifecycle_ordering_override_and_synthetic_eval(self) -> None:
        """规则按 (order, owner_rank, seq) 确定排序，构建器支持活跃覆盖与卸载还原。"""
        reg = decision_plugin.NpcDecisionRegistry()
        plugin = contract.Plugin("alpha")
        meter = plugin.character_field(
            "alpha.meter", contract.ValueKind.INT, default=0
        )
        rebuilds = 0

        def on_change() -> None:
            nonlocal rebuilds
            rebuilds += 1

        reg.on_rebuild(on_change)
        reg.on_rebuild(on_change)
        self.assertEqual(rebuilds, 2)

        reg.register_rule(
            "base.r", 11, "base.d", owner="base", order=0, always_on=True
        )
        reg.register_rule(
            "alpha.hi",
            11,
            "alpha.d",
            premises=("p.a", "p.a"),
            evaluator=lambda v, w: (
                5.0 if cast(int, v.get(meter, w)) >= 50 else 0
            ),
            owner="alpha",
            order=-10,
        )
        reg.register_rule("beta.mid", 11, "beta.d", owner="beta", order=0)
        with self.assertRaises(ValueError):
            reg.register_rule("alpha.hi", 11, "other.d", owner="beta")

        reg.register_builder(
            "shared.d",
            lambda _v, _w: decision_plugin.DecisionPlan("legacy.act", 5),
            owner="base",
            always_on=True,
        )
        reg.register_builder(
            "shared.d",
            lambda _v, _w: decision_plugin.DecisionPlan(
                "alpha.act", 15, {"k": 1}
            ),
            owner="alpha",
        )
        with self.assertRaises(ValueError):
            reg.register_builder(
                "shared.d",
                lambda _v, _w: None,
                owner="beta",
            )

        self.assertEqual(reg.rule_ids(), ("base.r",))
        self.assertEqual(reg.builder_ids(), ("shared.d",))
        view = contract.SyntheticView(
            clock=20, characters={"1": {meter: 80}, "2": {meter: 10}}
        )
        base_plan = reg.collect_decision("shared.d", view, "1")
        assert base_plan is not None
        self.assertEqual(base_plan.action_id, "legacy.act")

        reg.rebuild(("beta", "alpha", "beta"))
        self.assertEqual(reg.active_owners(), ("beta", "alpha"))
        self.assertTrue(reg.is_owner_active("alpha"))
        self.assertEqual(reg.active_tiers(), (11,))
        self.assertEqual(
            tuple(r.rule_id for r in reg.rules_for_tier(11)),
            ("alpha.hi", "base.r", "beta.mid"),
        )
        alpha_rule = reg.get_rule("alpha.hi")
        assert alpha_rule is not None
        self.assertEqual(alpha_rule.premises, ("p.a",))

        hits_1 = reg.collect_tier_candidates(
            11, view, "1", premise_eval=lambda _n: 2.0
        )
        self.assertEqual(
            [(r.rule_id, w) for r, w in hits_1],
            [("alpha.hi", 7.0), ("base.r", 1.0), ("beta.mid", 1.0)],
        )
        hits_2 = reg.collect_tier_candidates(
            11, view, "2", premise_eval=lambda _n: 2.0
        )
        self.assertEqual(
            [(r.rule_id, w) for r, w in hits_2],
            [("base.r", 1.0), ("beta.mid", 1.0)],
        )
        overridden = reg.collect_decision("shared.d", view, "1")
        assert overridden is not None
        self.assertEqual(overridden.action_id, "alpha.act")
        self.assertEqual(overridden.duration, 15)
        self.assertEqual(overridden.action_data, {"k": 1})

        reg.rebuild(())
        restored = reg.collect_decision("shared.d", view, "1")
        assert restored is not None
        self.assertEqual(restored.action_id, "legacy.act")
        reg.unregister_rule("alpha.hi", owner="wrong")
        reg.rebuild(("alpha",))
        self.assertTrue(reg.has_rule("alpha.hi"))
        reg.unregister_rule("alpha.hi", owner="alpha")
        self.assertFalse(reg.has_rule("alpha.hi"))
        reg.unregister_builder("shared.d", owner="alpha")
        self.assertEqual(
            reg.get_builder("shared.d"),
            decision_plugin.DecisionBuilderEntry(
                "shared.d", "base", reg.active_builders()[0].builder, True
            ),
        )

    def test_npc_decision_registry_stays_within_infra_boundary(self) -> None:
        """plugins.npc_decision_registry 各模块仅绑定 Script.Kernel.contract 与标准库。"""
        for mod in (decision_plugin, _models, _registry):
            imported_scripts = [
                val.__name__
                for val in vars(mod).values()
                if isinstance(val, types.ModuleType)
                and val.__name__.startswith("Script.")
            ]
            self.assertEqual(imported_scripts, ["Script.Kernel.contract"])


class NpcDecisionIntegrationTest(FastTestCase):
    """集成校验：契约插件规则与构建器通过 handle_npc_ai/choose 生效与卸载还原"""

    RULE_ID = "test_dec_plug.pick_custom"
    BUILDER_ID = "test_dec_plug.do_custom"
    NONE_RULE_ID = "test_dec_plug.pick_none"
    NONE_BUILDER_ID = "test_dec_plug.do_none"

    def tearDown(self) -> None:
        for rid in (self.RULE_ID, self.NONE_RULE_ID):
            decision_plugin.unregister_rule(rid)
        for bid in (self.BUILDER_ID, self.NONE_BUILDER_ID):
            decision_plugin.unregister_builder(bid)
        contract.unmount_plugins()
        super().tearDown()

    def test_mounted_plugin_rule_and_builder_drive_choose_and_clean_on_unmount(
        self,
    ) -> None:
        """挂载插件后 choose 命中插件规则与构建器产出行动，卸载后自动恢复旧版选择。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")

        plugin = contract.Plugin("test_dec_plug")
        urge = plugin.character_field(
            "test_dec_plug.urge", contract.ValueKind.INT, default=0
        )
        plugin.action("custom_act", start=lambda _v, _a: ())

        decision_plugin.register_rule(
            self.RULE_ID,
            tier=0,
            decision_id=self.BUILDER_ID,
            evaluator=lambda v, w: (
                200.0 if cast(int, v.get(urge, w)) >= 50 else 0.0
            ),
            owner="test_dec_plug",
            order=-10,
        )
        decision_plugin.register_builder(
            self.BUILDER_ID,
            lambda v, w: decision_plugin.DecisionPlan(
                action_id="test_dec_plug.custom_act",
                duration=12,
                action_data={"urge": v.get(urge, w)},
            ),
            owner="test_dec_plug",
        )

        self.assertFalse(decision_plugin.has_rule(self.RULE_ID))
        self.assertFalse(decision_plugin.has_builder(self.BUILDER_ID))

        contract.mount_plugins((plugin,))
        self.assertTrue(decision_plugin.has_rule(self.RULE_ID))
        self.assertTrue(decision_plugin.has_builder(self.BUILDER_ID))

        with kernel_data.scratch():
            contract.submit((urge.set("1", 75),))
            self.assertEqual(handle_npc_ai.choose_decision(1), self.BUILDER_ID)
            picked = choose.choose(1)
            self.assertEqual(picked.action_id, "test_dec_plug.custom_act")
            self.assertEqual(picked.duration, 12)
            self.assertEqual(picked.action_data, {"urge": 75})

            seen: list[decision_plugin.DecisionId | None] = []
            orig_choose = handle_npc_ai.choose_decision

            def wrapped_choose(
                character_id: int,
            ) -> decision_plugin.DecisionId | None:
                res = orig_choose(character_id)
                seen.append(res)
                return res

            with mock.patch.object(
                handle_npc_ai, "choose_decision", wrapped_choose
            ):
                wrapped_pick = choose.choose(1)
            self.assertEqual(seen, [self.BUILDER_ID])
            self.assertEqual(wrapped_pick.action_id, "test_dec_plug.custom_act")

            with mock.patch.object(
                handle_npc_ai, "choose_state_machine", return_value=None
            ):
                unpatched_pick = choose.choose(1)
            self.assertEqual(
                unpatched_pick.action_id, "test_dec_plug.custom_act"
            )

            with mock.patch.object(
                handle_npc_ai, "choose_decision", return_value=None
            ):
                fallback = choose.choose(1)
            data = fallback.action_data
            assert isinstance(data, Mapping)
            self.assertEqual(
                data["behavior_id"], constant.Behavior.SHARE_BLANKLY
            )

        contract.unmount_plugins()
        self.assertFalse(decision_plugin.has_rule(self.RULE_ID))
        self.assertFalse(decision_plugin.has_builder(self.BUILDER_ID))
        self.assertNotEqual(handle_npc_ai.choose_decision(1), self.BUILDER_ID)

    def test_choose_state_machine_keeps_legacy_tiers_under_plugin_rule(
        self,
    ) -> None:
        """高层插件字符串规则命中时，choose_state_machine 仍按旧版状态机分层返回整型 id。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        self.world.scene(["中枢", "休息室"])
        self.world.move(1, ["中枢", "休息室"])
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, 1, go_to_join_group_sex=True)

        expected_sm = handle_npc_ai.choose_state_machine(1)
        self.assertIsInstance(expected_sm, int)

        plugin = contract.Plugin("test_dec_plug")
        decision_plugin.register_rule(
            self.RULE_ID,
            tier=0,
            decision_id=self.BUILDER_ID,
            evaluator=lambda _v, _w: 200.0,
            owner="test_dec_plug",
            order=-10,
        )
        contract.mount_plugins((plugin,))
        self.assertEqual(handle_npc_ai.choose_decision(1), self.BUILDER_ID)
        self.assertEqual(handle_npc_ai.choose_state_machine(1), expected_sm)

    def test_premise_only_rule_evaluates_without_contract_view(self) -> None:
        """纯前提规则经 handle_npc_ai 求值时复享 premise 路径且不额外申请 contract.view。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")

        plugin = contract.Plugin("test_dec_plug")
        decision_plugin.register_rule(
            self.RULE_ID,
            tier=0,
            decision_id=self.BUILDER_ID,
            premises=("high_1",),
            owner="test_dec_plug",
            order=-10,
        )
        contract.mount_plugins((plugin,))
        with mock.patch.object(
            contract, "view", side_effect=AssertionError("unexpected view")
        ):
            rule = decision_plugin.get_rule(self.RULE_ID)
            assert rule is not None
            self.assertEqual(
                decision_plugin.eval_rule_live(
                    rule, "1", premise_eval=lambda _name: 150.0
                ),
                150.0,
            )

    def test_builder_returning_none_falls_back_to_blank(self) -> None:
        """构建器返回 None 时 choose 干净回落到发呆行动。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")

        plugin = contract.Plugin("test_dec_plug")
        decision_plugin.register_rule(
            self.NONE_RULE_ID,
            tier=0,
            decision_id=self.NONE_BUILDER_ID,
            evaluator=lambda _v, _w: 150.0,
            owner="test_dec_plug",
            order=-10,
        )
        decision_plugin.register_builder(
            self.NONE_BUILDER_ID,
            lambda _v, _w: None,
            owner="test_dec_plug",
        )
        contract.mount_plugins((plugin,))
        picked = choose.choose(1)
        data = picked.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.SHARE_BLANKLY)
