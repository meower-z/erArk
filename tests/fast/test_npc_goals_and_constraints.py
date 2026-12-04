"""
干员私有目标（npc_ai.goal）与强制玩法约束（npc.constraint）测试
===============================================================
验证 npc_action_choice.goals 的生命周期、玩家 0 拒写、干员间隔离与开始门回退消费；
验证 npc_constraints 与 npc_reactions 的全部封闭变体，以及移除 npc_action_choice 后
强制玩法约束仍正常生效。
"""

from collections.abc import Mapping
from unittest import mock

from Script.Core import constant
from Script.Design import (
    character_behavior,
    handle_npc_ai,
    handle_state_machine,
)
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import activity, flags, npc_constraints
from Script.Modules.gameplay_resolution import (
    hidden_sex_service,
    npc_reactions,
    working,
)
from Script.Modules.npc_action_choice import choose, goals, npc_hook
from tests import kernel_data
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员1的角色id """
KALTSIT = 2
""" 测试干员2的角色id """
TARGET_SCENE = ["中枢", "博士办公室"]
""" 测试移动目标场景 """


class NpcPrivateGoalsTest(FastTestCase):
    """验证 npc_action_choice.goals 私有目标的读写、选择、消费与隔离。"""

    def setUp(self) -> None:
        """创建玩家与两名干员并准备目标场景。"""
        super().setUp()
        self.world.scene(TARGET_SCENE)
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.chara(KALTSIT, "凯尔希")

    def test_refuses_player_zero(self) -> None:
        """玩家 0 调用 goals 的读写与写入辅助均抛出 ValueError。"""
        with self.assertRaises(ValueError):
            goals.get(0)
        with self.assertRaises(ValueError):
            goals.action_for(0)
        with working.based_on(core.state()):
            with self.assertRaises(ValueError):
                goals.set_wait(0, 5)
            with self.assertRaises(ValueError):
                goals.set_move(0, 3, TARGET_SCENE, TARGET_SCENE)
            with self.assertRaises(ValueError):
                goals.drop(0)
            plan = handle_state_machine.new_plan(0)
            with self.assertRaises(ValueError):
                goals.set_plan(plan)

    def test_set_pick_consume_and_isolation(self) -> None:
        """私有目标按干员隔离，由 choose 读出，并在 StartAction 消费清空。"""
        with kernel_data.writing():
            goals.set_move(AMIYA, 4, TARGET_SCENE, TARGET_SCENE)
            interrupted = working.pending_interrupts()
        self.assertEqual(interrupted, (str(AMIYA),))
        self.assertIsNone(goals.get(KALTSIT))
        picked = choose.choose(AMIYA)
        self.assertEqual(picked.duration, 4)
        data = picked.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.MOVE)
        stored = goals.get(AMIYA)
        assert stored is not None
        self.assertEqual(stored[1]["behavior_id"], constant.Behavior.MOVE)
        with kernel_data.writing():
            npc_hook.consume_goal(picked)
        self.assertIsNone(goals.get(AMIYA))

    def test_gated_goal_still_consumed_before_start_gate(self) -> None:
        """私有目标未过开始门被换成发呆时，仍被 npc_hook.consume_goal 消费，不死循环。"""
        plan = handle_state_machine.new_plan(AMIYA)
        plan.set("behavior.behavior_id", constant.Behavior.KISS_H)
        plan.set("behavior.duration", 5)
        plan.set("target_character_id", KALTSIT)
        kernel_data.put(activity.set_dead, KALTSIT, True)
        kernel_data.written(goals.set_plan, plan, interrupt=False)
        self.assertIsNotNone(goals.get(AMIYA))
        picked = choose.choose(AMIYA)
        with (
            mock.patch.object(
                character_behavior, "judge_character_status", return_value=1
            ),
            kernel_data.writing(),
        ):
            core._loop_calls(core.start_action, picked)
        self.assertIsNone(goals.get(AMIYA))
        self.assertEqual(
            activity.behavior(AMIYA).behavior_id,
            constant.Behavior.SHARE_BLANKLY,
        )


class NpcConstraintsAndReactionsTest(FastTestCase):
    """验证 npc_constraints 与 npc_reactions 的全部封闭变体与可替换性。"""

    def setUp(self) -> None:
        """创建玩家与两名干员。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.chara(KALTSIT, "凯尔希")

    def test_refuses_player_zero_and_invalid_discovery_reaction(self) -> None:
        """玩家 0 不可使用 npc_constraints，非法目击H反应行为被拒绝。"""
        with self.assertRaises(ValueError):
            npc_constraints.get(0)
        with working.based_on(core.state()):
            with self.assertRaises(ValueError):
                npc_constraints.hold_wait(0, 5)
            with self.assertRaises(ValueError):
                npc_constraints.request_discovery_reaction(
                    AMIYA, constant.Behavior.SLEEP, 5
                )

    def test_all_closed_variants_produce_expected_actions(self) -> None:
        """九种封闭约束变体各自产出精确的内核行动与字段。"""
        cases = (
            (
                lambda: npc_constraints.hold_wait(AMIYA, 10, target=KALTSIT),
                "gameplay_resolution.Behavior",
                constant.Behavior.WAIT,
                10,
                KALTSIT,
                constant.CharacterStatus.STATUS_WAIT,
            ),
            (
                lambda: npc_constraints.request_h_exit(AMIYA),
                "gameplay_resolution.Behavior",
                constant.Behavior.END_H,
                1,
                None,
                constant.CharacterStatus.STATUS_END_H,
            ),
            (
                lambda: npc_constraints.request_group_sex_tired_exit(AMIYA, 2),
                "gameplay_resolution.Behavior",
                constant.Behavior.GROUP_SEX_NPC_HP_0_END,
                2,
                AMIYA,
                None,
            ),
            (
                lambda: npc_constraints.request_wake_by_noise(AMIYA, 0),
                "gameplay_resolution.Behavior",
                constant.Behavior.WAKE_UP_BY_NOISE,
                1,
                0,
                constant.CharacterStatus.STATUS_WAKE_UP_BY_NOISE,
            ),
            (
                lambda: npc_constraints.request_discovery_check(AMIYA),
                "gameplay_resolution." + hidden_sex_service.DISCOVERY,
                constant.Behavior.WAIT,
                1,
                None,
                constant.CharacterStatus.STATUS_WAIT,
            ),
            (
                lambda: npc_constraints.request_discovery_reaction(
                    AMIYA, constant.Behavior.SEE_H_AND_INTERRUPT, 3
                ),
                "gameplay_resolution.Behavior",
                constant.Behavior.SEE_H_AND_INTERRUPT,
                3,
                None,
                None,
            ),
            (
                lambda: npc_constraints.request_class_pull(AMIYA, 45),
                "gameplay_resolution.Behavior",
                constant.Behavior.ATTENT_CLASS,
                45,
                None,
                constant.CharacterStatus.STATUS_ATTENT_CLASS,
            ),
            (
                lambda: npc_constraints.request_group_sex_join(AMIYA, 5),
                "gameplay_resolution.Behavior",
                constant.Behavior.JOIN_GROUP_SEX,
                5,
                None,
                None,
            ),
            (
                lambda: npc_constraints.request_warden_assist(
                    AMIYA, constant.Behavior.KISS_H, 6, KALTSIT
                ),
                "gameplay_resolution.Behavior",
                constant.Behavior.KISS_H,
                6,
                KALTSIT,
                constant.Behavior.KISS_H,
            ),
        )
        for setup_fn, action_id, behavior_id, mins, target, state in cases:
            with self.subTest(behavior_id=behavior_id):
                with kernel_data.writing():
                    setup_fn()
                act = npc_reactions.action_for(AMIYA)
                assert act is not None
                data = act.action_data
                assert isinstance(data, Mapping)
                self.assertEqual(
                    (
                        act.action_id,
                        data["behavior_id"],
                        act.duration,
                        data.get("target"),
                        data.get("state"),
                    ),
                    (action_id, behavior_id, mins, target, state),
                )
                with kernel_data.writing():
                    npc_reactions.consume_constraint(act)
                self.assertIsNone(npc_constraints.get(AMIYA))

    def test_mandatory_constraints_survive_without_npc_action_choice(
        self,
    ) -> None:
        """移除 npc_action_choice 插件后，强制玩法约束仍由 npc_reactions 截下并正常开始与消费。"""
        stripped = tuple(
            mod
            for mod in backend_load_order.BACKEND_LOAD_ORDER
            if mod not in (choose, npc_hook)
        )
        core.load(stripped)
        self.addCleanup(core.load, backend_load_order.BACKEND_LOAD_ORDER)
        with kernel_data.writing():
            npc_constraints.request_h_exit(AMIYA)
        picked = core._loop_calls(core.pick_next_action, str(AMIYA))
        self.assertIsInstance(picked, core.Action)
        data = picked.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.END_H)
        self.assertEqual(picked.duration, 1)
        with (
            mock.patch.object(
                character_behavior, "judge_character_status", return_value=1
            ),
            kernel_data.writing(),
        ):
            core._loop_calls(core.start_action, picked)
        self.assertIsNone(npc_constraints.get(AMIYA))
        self.assertEqual(
            activity.behavior(AMIYA).behavior_id, constant.Behavior.END_H
        )

    def test_constraint_overrides_private_goal_without_consuming_goal(
        self,
    ) -> None:
        """强制玩法约束优先于 npc_ai.goal，消费约束时不误清尚未执行的私有目标。"""
        with kernel_data.writing():
            goals.set_wait(AMIYA, 30, interrupt=False)
            npc_constraints.request_wake_by_noise(AMIYA, 0)
        picked = core._loop_calls(core.pick_next_action, str(AMIYA))
        data = picked.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(
            data["behavior_id"], constant.Behavior.WAKE_UP_BY_NOISE
        )
        with (
            mock.patch.object(
                character_behavior, "judge_character_status", return_value=1
            ),
            kernel_data.writing(),
        ):
            core._loop_calls(core.start_action, picked)
        self.assertIsNone(npc_constraints.get(AMIYA))
        remaining = goals.get(AMIYA)
        assert remaining is not None
        self.assertEqual(remaining[1]["minutes"], 30)

    def test_wait_hold_cannot_clobber_higher_constraints_or_interrupt(
        self,
    ) -> None:
        """低优先级 WAIT_HOLD 不得覆写任何更高优先级约束，被拒时也不暂存额外打断。"""
        higher_cases = (
            (
                npc_constraints.GROUP_SEX_TIRED_EXIT,
                lambda: npc_constraints.request_group_sex_tired_exit(
                    AMIYA, 2, interrupt=False
                ),
            ),
            (
                npc_constraints.H_EXIT,
                lambda: npc_constraints.request_h_exit(AMIYA, interrupt=False),
            ),
            (
                npc_constraints.WAKE_BY_NOISE,
                lambda: npc_constraints.request_wake_by_noise(
                    AMIYA, 0, interrupt=False
                ),
            ),
            (
                npc_constraints.DISCOVERY_REACTION,
                lambda: npc_constraints.request_discovery_reaction(
                    AMIYA,
                    constant.Behavior.SEE_H_AND_INTERRUPT,
                    3,
                    interrupt=False,
                ),
            ),
            (
                npc_constraints.DISCOVERY_CHECK,
                lambda: npc_constraints.request_discovery_check(
                    AMIYA, interrupt=False
                ),
            ),
            (
                npc_constraints.CLASS_PULL,
                lambda: npc_constraints.request_class_pull(
                    AMIYA, 45, interrupt=False
                ),
            ),
            (
                npc_constraints.GROUP_SEX_JOIN,
                lambda: npc_constraints.request_group_sex_join(
                    AMIYA, 5, interrupt=False
                ),
            ),
            (
                npc_constraints.WARDEN_ASSIST,
                lambda: npc_constraints.request_warden_assist(
                    AMIYA,
                    constant.Behavior.KISS_H,
                    6,
                    KALTSIT,
                    interrupt=False,
                ),
            ),
        )
        for expected_kind, setup_fn in higher_cases:
            with self.subTest(existing=expected_kind):
                with working.based_on(core.state()):
                    setup_fn()
                    npc_constraints.hold_wait(AMIYA, 10, interrupt=True)
                    self.assertEqual(
                        npc_constraints.kind_of(AMIYA), expected_kind
                    )
                    self.assertEqual(working.pending_interrupts(), ())

    def test_constraint_precedence_upgrades_and_same_kind_refreshes(
        self,
    ) -> None:
        """同级与高优先级约束允许覆写并刷新，低优先级被拒且清空后可重新写入。"""
        with working.based_on(core.state()):
            npc_constraints.hold_wait(AMIYA, 5, interrupt=False)
            npc_constraints.hold_wait(AMIYA, 10, interrupt=False)
            act = npc_reactions.action_for(AMIYA)
            assert act is not None
            self.assertEqual(act.duration, 10)

            npc_constraints.request_discovery_check(AMIYA, interrupt=False)
            self.assertEqual(
                npc_constraints.kind_of(AMIYA), npc_constraints.DISCOVERY_CHECK
            )
            npc_constraints.request_discovery_reaction(
                AMIYA,
                constant.Behavior.SEE_H_AND_INTERRUPT,
                3,
                interrupt=False,
            )
            self.assertEqual(
                npc_constraints.kind_of(AMIYA),
                npc_constraints.DISCOVERY_REACTION,
            )
            npc_constraints.request_discovery_check(AMIYA, interrupt=True)
            self.assertEqual(
                npc_constraints.kind_of(AMIYA),
                npc_constraints.DISCOVERY_REACTION,
            )
            self.assertEqual(working.pending_interrupts(), ())

            npc_constraints.request_h_exit(AMIYA, interrupt=False)
            self.assertEqual(
                npc_constraints.kind_of(AMIYA), npc_constraints.H_EXIT
            )
            npc_constraints.request_group_sex_tired_exit(
                AMIYA, 2, interrupt=False
            )
            self.assertEqual(
                npc_constraints.kind_of(AMIYA),
                npc_constraints.GROUP_SEX_TIRED_EXIT,
            )
            npc_constraints.request_h_exit(AMIYA, interrupt=True)
            self.assertEqual(
                npc_constraints.kind_of(AMIYA),
                npc_constraints.GROUP_SEX_TIRED_EXIT,
            )
            self.assertEqual(working.pending_interrupts(), ())

            npc_constraints.clear(AMIYA)
            npc_constraints.hold_wait(AMIYA, 7, interrupt=False)
            self.assertEqual(
                npc_constraints.kind_of(AMIYA), npc_constraints.WAIT_HOLD
            )

    def test_forced_follow_picked_by_choose_and_invite_uses_state_machine(
        self,
    ) -> None:
        """is_follow == 2 由 choose 只读选出，而 go_to_join_group_sex 不再绕过状态机。"""
        self.world.scene(TARGET_SCENE)
        self.world.move(AMIYA, TARGET_SCENE)
        kernel_data.put(flags.set, AMIYA, is_follow=2)
        with mock.patch.object(
            handle_npc_ai, "choose_state_machine", return_value=None
        ):
            moving = choose.choose(AMIYA)
        move_data = moving.action_data
        assert isinstance(move_data, Mapping)
        self.assertEqual(move_data["behavior_id"], constant.Behavior.MOVE)
        self.assertEqual(
            move_data["state"], constant.CharacterStatus.STATUS_FOLLOW
        )
        self.world.move(AMIYA, activity.position(0))
        following = choose.choose(AMIYA)
        follow_data = following.action_data
        assert isinstance(follow_data, Mapping)
        self.assertEqual(follow_data["behavior_id"], constant.Behavior.FOLLOW)
        kernel_data.put(
            flags.set, AMIYA, is_follow=0, go_to_join_group_sex=True
        )
        self.world.move(AMIYA, TARGET_SCENE)
        with mock.patch.object(
            handle_npc_ai, "choose_state_machine", return_value=None
        ):
            invited = choose.choose(AMIYA)
        invite_data = invited.action_data
        assert isinstance(invite_data, Mapping)
        self.assertEqual(
            invite_data["behavior_id"], constant.Behavior.SHARE_BLANKLY
        )
