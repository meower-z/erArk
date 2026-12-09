"""
常规日常行为拆分与全局钩子治理守卫测试
======================================
锁定两项重构不变量，防止回退：
1. 常规日常行为（MOVE、SHARE_BLANKLY、REST、WAIT 及 ROUTINE_BEHAVIOR_KINDS 全集）
   经 intent.behavior_action 解析为各自独立的 gameplay_resolution.<kind> 行动，
   不再落回通用 gameplay_resolution.Behavior，且各自登记独立的 <action_id>.end 结束钩子；
   显式覆盖非通用 kind（如 move_leg、sleep、Instruct）时仍按显式种类分派，
   未拆分行为与历史存档中的 gameplay_resolution.Behavior 保持兼容。
2. cloth_see 不再直接挂接 core.apply_effects，改为经 @core.on_commit 仅监听相关键；
   与 H / 服装 / 交互对象 / 透视无关的常规提交不触发 cloth_see 维护钩子。
"""

from types import MappingProxyType

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import (
    actions,
    cloth_see,
    intent,
    panel_starters,
    player_starters,
    start_gate,
    starts,
)
from Script.Modules.npc_action_choice import choice, choose, goals
from tests import kernel_data
from tests.fast.base import FastTestCase

NPC = 1
""" 测试干员角色 id """
CORE_ROUTINE_BEHAVIORS: tuple[tuple[str, str], ...] = (
    (constant.Behavior.MOVE, "move"),
    (constant.Behavior.SHARE_BLANKLY, "share_blankly"),
    (constant.Behavior.REST, "rest"),
    (constant.Behavior.WAIT, "wait"),
)
""" 必须拆分出通用 Behavior 的核心常规行为 (behavior_id, kind) """


class RoutineBehaviorSplitRatchetTest(FastTestCase):
    """锁定常规行为独立 action_id 分派与 cloth_see 脱离 apply_effects 的守卫测试。"""

    def setUp(self) -> None:
        """初始化博士与测试干员，确保后端插件与常规行动种类已载入。"""
        super().setUp()
        self.assertIsNotNone(starts.general)
        self.assertIsNotNone(panel_starters.start_sleep)
        self.world.chara(0, "博士")
        self.world.chara(NPC, "阿米娅")

    def test_routine_behaviors_resolve_to_dedicated_action_ids_and_end_hooks(
        self,
    ) -> None:
        """MOVE、SHARE_BLANKLY、REST、WAIT 及全部常规行为均拥有独立 action_id 与 .end 钩子。"""
        for behavior_id, expected_kind in CORE_ROUTINE_BEHAVIORS:
            with self.subTest(behavior_id=behavior_id):
                self.assertEqual(
                    intent.ROUTINE_BEHAVIOR_KINDS.get(behavior_id),
                    expected_kind,
                )
        for behavior_id, expected_kind in intent.ROUTINE_BEHAVIOR_KINDS.items():
            expected_id = intent.KIND_PREFIX + expected_kind
            with self.subTest(behavior_id=behavior_id, kind=expected_kind):
                act_default = intent.behavior_action(
                    NPC, {"behavior_id": behavior_id, "minutes": 5}
                )
                act_generic = intent.behavior_action(
                    NPC,
                    {"behavior_id": behavior_id, "minutes": 5},
                    kind=intent.GENERIC_KIND,
                )
                self.assertEqual(act_default.action_id, expected_id)
                self.assertEqual(act_generic.action_id, expected_id)
                self.assertNotEqual(act_default.action_id, actions.behave.name)
                self.assertIn(expected_id, core._actions)
                self.assertTrue(core.has_end(act_default))
                self.assertIs(
                    core._bodies[f"{expected_id}.end"], actions.wrap_up
                )

    def test_explicit_non_generic_kind_overrides_and_legacy_behavior_kept(
        self,
    ) -> None:
        """显式专用 kind 不被常规映射覆盖，非日常行为与历史通用 Behavior 仍正常登记。"""
        move_leg = intent.behavior_action(
            NPC,
            {"behavior_id": constant.Behavior.MOVE, "minutes": 5},
            kind="move_leg",
        )
        self.assertEqual(move_leg.action_id, intent.KIND_PREFIX + "move_leg")

        player_sleep = intent.behavior_action(
            0,
            {"behavior_id": constant.Behavior.SLEEP, "minutes": 480},
            kind="sleep",
        )
        self.assertEqual(player_sleep.action_id, intent.KIND_PREFIX + "sleep")

        npc_sleep = intent.behavior_action(
            NPC,
            {"behavior_id": constant.Behavior.SLEEP, "minutes": 480},
        )
        self.assertEqual(npc_sleep.action_id, intent.KIND_PREFIX + "npc_sleep")

        instruct_rest = intent.behavior_action(
            0,
            {"behavior_id": constant.Behavior.REST, "minutes": 30},
            kind=player_starters.KIND,
        )
        self.assertEqual(
            instruct_rest.action_id,
            intent.KIND_PREFIX + player_starters.KIND,
        )

        kiss_h = intent.behavior_action(
            NPC, {"behavior_id": constant.Behavior.KISS_H, "minutes": 5}
        )
        self.assertEqual(kiss_h.action_id, actions.behave.name)
        self.assertIn(actions.behave.name, core._actions)
        self.assertIn(actions.behave.name, core._ends)

    def test_npc_choice_goals_and_start_gate_use_dedicated_routine_kinds(
        self,
    ) -> None:
        """Plan、choose.blank、goals 与 start_gate._idle 均产出对应常规行为的独立 action_id。"""
        plan = choice.Plan(NPC)
        plan.set("behavior.behavior_id", constant.Behavior.REST)
        plan.set("behavior.duration", 10)
        self.assertEqual(plan.action().action_id, intent.KIND_PREFIX + "rest")

        blank_act = choose.blank(NPC)
        self.assertEqual(
            blank_act.action_id, intent.KIND_PREFIX + "share_blankly"
        )

        gated_idle = start_gate._idle(blank_act, NPC, "target")
        self.assertEqual(
            gated_idle.action_id, intent.KIND_PREFIX + "share_blankly"
        )

        with kernel_data.writing():
            goals.set_wait(NPC, 5, interrupt=False)
        wait_goal = goals.action_for(NPC)
        assert wait_goal is not None
        self.assertEqual(wait_goal.action_id, intent.KIND_PREFIX + "wait")

        with kernel_data.writing():
            goals.set_move(NPC, 3, ["中枢"], ["中枢"], interrupt=False)
        move_goal = goals.action_for(NPC)
        assert move_goal is not None
        self.assertEqual(move_goal.action_id, intent.KIND_PREFIX + "move")

    def test_cloth_see_does_not_hook_apply_effects_and_skips_unrelated_commits(
        self,
    ) -> None:
        """cloth_see 不挂接 core.apply_effects，且无关提交不命中 cloth_see 的 on_commit 维护器。"""
        self.assertNotIn(
            cloth_see.__name__,
            core._hooks.modules_for(core.apply_effects.name),
        )
        self.assertIn(cloth_see.__name__, core._commit_hooks._by_module)
        unrelated = core.CommitDelta(
            char_keys=MappingProxyType(
                {activity.BEHAVIOR: frozenset({str(NPC)})}
            ),
            global_keys=frozenset(),
            roster_touched=frozenset(),
            cause="action_start",
        )
        matched = core._commit_hooks.match(unrelated)
        self.assertNotIn(cloth_see._maintain_cloth_see, matched)
