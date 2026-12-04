"""
已迁移干员流程端到端回归测试
============================
覆盖从 plan_queue 迁移后的全部干员自主目标与强制玩法约束路径：
跟随（智能/强制）、群交邀请/取消、助理晚安/同居睡觉、状态机移动与入场等待、
调香/结束H/群交失败等待、离场结束H、群交力竭退出与 events.tired_case、
被吵醒、授课拉听课、群交成员加入、监狱长性爱助手镜像，以及存档编解码往返。
"""

from collections.abc import Mapping
import datetime
from unittest import mock

from Script.Core import constant, game_type
from Script.Design import (
    character_move,
    handle_npc_ai,
    handle_npc_ai_in_h,
    handle_premise,
    handle_state_machine,
    settle_behavior,
)
from Script.Kernel import core
from Script.Modules.domains import (
    achievement,
    activity,
    chara_life,
    flags,
    modes,
    needs,
    npc_constraints,
    prison,
    tallies,
    warehouse,
    work,
)
from Script.Modules.gameplay_resolution import (
    events,
    npc_reactions,
    panel_starters,
    player_reactions,
    prison_service,
    working,
)
from Script.Modules.npc_action_choice import choose, goals
from Script.Modules.save_load import kernel_state
from Script.StateMachine import default as state_machines
from Script.System.Education_System import class_ai
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.chara_activity import aim, stand
from tests.fast.base import FastTestCase
from tests.world import start_time

AMIYA = 1
""" 测试干员1的角色id """
KALTSIT = 2
""" 测试干员2的角色id """
OFFICE = ["中枢", "博士办公室"]
""" 测试目标场景路径 """


class MigratedNpcFlowsTest(FastTestCase):
    """验证每一条已迁移的干员自主目标与强制玩法约束路径。"""

    def setUp(self) -> None:
        """创建玩家与两名同场景干员，并准备目标场景。"""
        super().setUp()
        self.world.scene(OFFICE)
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.chara(KALTSIT, "凯尔希")
        self.assertFalse(hasattr(handle_state_machine, "queue_plan"))

    def test_smart_follow_move_and_wait_use_private_goals(self) -> None:
        """智能跟随在可移动与门外等待分支均写入 npc_ai.goal 并打断，不写 plan_queue。"""
        kernel_data.put(flags.set, AMIYA, is_follow=1)
        with (
            working.based_on(core.state()),
            mock.patch.object(
                handle_premise, "handle_normal_267", return_value=True
            ),
            mock.patch.object(
                character_move,
                "character_move",
                return_value=("move", [OFFICE], OFFICE, 3),
            ),
            mock.patch.object(
                character_move,
                "judge_character_move_to_private",
                return_value=(True, False),
            ),
        ):
            activity.update_behavior(0, move_final_target=OFFICE)
            handle_npc_ai.judge_same_position_npc_follow()
            self.assertEqual(working.pending_interrupts(), (str(AMIYA),))
            act = goals.action_for(AMIYA)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (act.action_data["behavior_id"], act.duration),
                (constant.Behavior.MOVE, 3),
            )

        with (
            working.based_on(core.state()),
            mock.patch.object(
                handle_premise, "handle_normal_267", return_value=True
            ),
            mock.patch.object(
                character_move,
                "character_move",
                return_value=("move", [OFFICE], OFFICE, 3),
            ),
            mock.patch.object(
                character_move,
                "judge_character_move_to_private",
                return_value=(False, True),
            ),
        ):
            handle_npc_ai.judge_same_position_npc_follow()
            act = goals.action_for(AMIYA)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (act.action_data["behavior_id"], act.duration),
                (constant.Behavior.WAIT, 5),
            )

    def test_assistant_sleep_sets_flags_and_interrupts_without_plan_queue(
        self,
    ) -> None:
        """玩家入睡时助理直接置晚安问候或睡觉标记并打断，不写 plan_queue。"""
        with (
            working.based_on(core.state()),
            mock.patch.object(
                handle_premise, "handle_action_sleep", return_value=False
            ),
            mock.patch.object(
                handle_premise, "handle_normal_6", return_value=True
            ),
            mock.patch.object(
                handle_premise,
                "handle_assistant_night_salutation_on",
                return_value=True,
            ),
            mock.patch.object(
                handle_premise,
                "handle_night_salutation_flag_0",
                return_value=True,
            ),
        ):
            panel_starters._assistant_goes_to_sleep(AMIYA)
            self.assertEqual(flags.get(AMIYA, "night_salutation"), 1)
            self.assertEqual(flags.get(AMIYA, "morning_salutation"), 0)
            self.assertEqual(working.pending_interrupts(), (str(AMIYA),))

        with (
            working.based_on(core.state()),
            mock.patch.object(
                handle_premise, "handle_action_sleep", return_value=False
            ),
            mock.patch.object(
                handle_premise, "handle_normal_6", return_value=True
            ),
            mock.patch.object(
                handle_premise,
                "handle_assistant_night_salutation_on",
                return_value=False,
            ),
            mock.patch.object(
                handle_premise,
                "handle_assistant_live_together_on",
                return_value=True,
            ),
            mock.patch.object(
                handle_premise,
                "handle_assistant_night_salutation_0",
                return_value=True,
            ),
        ):
            panel_starters._assistant_goes_to_sleep(KALTSIT)
            self.assertTrue(flags.get(KALTSIT, "sleep"))
            self.assertEqual(working.pending_interrupts(), (str(KALTSIT),))

    def test_state_machine_movement_and_registry_use_private_goals(
        self,
    ) -> None:
        """plan_movement 与 handle_state_machine_data 均写入 npc_ai.goal 并打断。"""
        with working.based_on(core.state()):
            state_machines.plan_movement(AMIYA, OFFICE)
            act = goals.action_for(AMIYA)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                act.action_data["behavior_id"], constant.Behavior.MOVE
            )

        with working.based_on(core.state()):
            constant.handle_state_machine_data[
                constant.StateMachine.WAIT_10_MIN
            ](KALTSIT)
            act = goals.action_for(KALTSIT)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (act.action_data["behavior_id"], act.duration),
                (constant.Behavior.WAIT, 10),
            )

    def test_aromatherapy_and_group_sex_and_class_pull_use_constraints(
        self,
    ) -> None:
        """调香、群交邀请/失败、结束H与拉听课均经 npc_constraints 生效且不写 plan_queue。"""
        aim(0, AMIYA)
        with (
            working.based_on(core.state()),
            mock.patch.object(warehouse, "add"),
            mock.patch.object(tallies, "add"),
            mock.patch.object(
                panel_starters.achievement_service, "settle_and_notify"
            ),
        ):
            panel_starters.start_aromatherapy(
                0,
                {
                    "behavior_id": constant.Behavior.WAIT,
                    "minutes": 15,
                    "args": {"recipe_id": 1},
                },
            )
            act = npc_reactions.action_for(AMIYA)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (
                    act.action_data["behavior_id"],
                    act.duration,
                    act.action_data["target"],
                ),
                (constant.Behavior.WAIT, 15, AMIYA),
            )

        with working.based_on(core.state()):
            handle_instruct._start_ask_group_sex(
                0,
                {"behavior_id": constant.Behavior.ASK_GROUP_SEX, "minutes": 5},
            )
            self.assertEqual(
                npc_constraints.kind_of(AMIYA), npc_constraints.GROUP_SEX_JOIN
            )
            self.assertEqual(
                npc_constraints.kind_of(KALTSIT), npc_constraints.GROUP_SEX_JOIN
            )

        with (
            working.based_on(core.state()),
            mock.patch.object(
                class_ai, "judge_student_join_class", return_value=True
            ),
        ):
            activity.update_behavior(AMIYA, duration=45)
            state_machines.pull_students(AMIYA)
            self.assertTrue(npc_constraints.is_class_pull_pending(KALTSIT))
            act = npc_reactions.action_for(KALTSIT)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (act.action_data["behavior_id"], act.duration),
                (constant.Behavior.ATTENT_CLASS, 45),
            )

    def test_group_sex_tired_exit_suppresses_tired_case(self) -> None:
        """群交力竭退出经 npc_constraints 标记后，events.tired_case 立即不再重复触发。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        kernel_data.put(flags.set, KALTSIT, is_h=True)
        kernel_data.set_needs(AMIYA, hit=1)
        before = core.state()
        self.assertEqual(events.tired_case(AMIYA, before), "group")
        with working.based_on(before) as buf:
            handle_npc_ai.commit_group_sex_tired_exit(AMIYA)
            after = core.preview(before, buf.effects())
        self.assertIsNone(events.tired_case(AMIYA, after))
        self.assertTrue(npc_constraints.is_exiting_group_sex(AMIYA, after))

    def test_group_sex_tired_exit_survives_h_members_wait(self) -> None:
        """群交力竭退出触发结束群交与 _h_members_wait 后，力竭退出约束不被等待覆写且不重触发。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, 0, is_h=True)
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        kernel_data.put(flags.set, KALTSIT, is_h=True, tired=True)
        kernel_data.set_needs(AMIYA, hit=1)
        kernel_data.set_needs(KALTSIT, hit=1)
        before = core.state()
        with working.based_on(before) as buf:
            handle_npc_ai.commit_group_sex_tired_exit(KALTSIT)
            handle_npc_ai.commit_group_sex_tired_exit(AMIYA)
            after = core.preview(before, buf.effects())
        for cid in (AMIYA, KALTSIT):
            self.assertTrue(npc_constraints.is_exiting_group_sex(cid, after))
            self.assertIsNone(events.tired_case(cid, after))
            act = npc_reactions.action_for(cid, after)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                act.action_data["behavior_id"],
                constant.Behavior.GROUP_SEX_NPC_HP_0_END,
            )
        self.assertIn(
            constant.Behavior.GROUP_SEX_END,
            player_reactions.planned_behaviors(after),
        )

    def test_h_members_wait_keeps_tired_exit_while_waiting_other_h_members(
        self,
    ) -> None:
        """_h_members_wait 对普通 H 成员挂等待，同时保留已在力竭退出的成员约束。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, 0, is_h=True)
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        kernel_data.put(flags.set, KALTSIT, is_h=True)
        kernel_data.set_needs(AMIYA, hit=1)
        before = core.state()
        with working.based_on(before) as buf:
            npc_constraints.request_group_sex_tired_exit(AMIYA, 2)
            handle_instruct._h_members_wait()
            after = core.preview(before, buf.effects())
        self.assertEqual(
            npc_constraints.kind_of(AMIYA, after),
            npc_constraints.GROUP_SEX_TIRED_EXIT,
        )
        self.assertIsNone(events.tired_case(AMIYA, after))
        self.assertEqual(
            npc_constraints.kind_of(KALTSIT, after),
            npc_constraints.WAIT_HOLD,
        )

    def test_wake_by_noise_routes_npc_to_constraint_and_player_to_pending(
        self,
    ) -> None:
        """被吵醒对干员写 npc_constraints.WAKE_BY_NOISE，对玩家 0 写 player_pending.WAKE_BY_NOISE。"""
        with working.based_on(core.state()):
            handle_npc_ai_in_h.wake_by_noise(0, AMIYA)
            act = npc_reactions.action_for(AMIYA)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (act.action_data["behavior_id"], act.action_data["target"]),
                (constant.Behavior.WAKE_UP_BY_NOISE, 0),
            )

        with working.based_on(core.state()):
            handle_npc_ai_in_h.wake_by_noise(AMIYA, 0)
            self.assertEqual(
                player_reactions.planned_behaviors(),
                [constant.Behavior.WAKE_UP_BY_NOISE],
            )

    def test_save_codec_round_trips_goals_and_constraints(self) -> None:
        """Character.data 中的 npc_ai.goal 与 npc.constraint 可无损经存档 JSON 编解码往返。"""
        with kernel_data.writing():
            goals.set_move(AMIYA, 6, OFFICE, OFFICE, interrupt=False)
            npc_constraints.request_warden_assist(
                KALTSIT, constant.Behavior.KISS_H, 5, AMIYA, interrupt=False
            )
        encoded = kernel_state.encode(core.state())
        decoded = kernel_state.decode(encoded, True)
        goal_act = goals.action_for(AMIYA, decoded)
        assert goal_act is not None and isinstance(
            goal_act.action_data, Mapping
        )
        self.assertEqual(
            (goal_act.action_data["behavior_id"], goal_act.duration),
            (constant.Behavior.MOVE, 6),
        )
        const_act = npc_reactions.action_for(KALTSIT, decoded)
        assert const_act is not None and isinstance(
            const_act.action_data, Mapping
        )
        self.assertEqual(
            (
                const_act.action_data["behavior_id"],
                const_act.duration,
                const_act.action_data["target"],
            ),
            (constant.Behavior.KISS_H, 5, AMIYA),
        )
        self.assertIsNotNone(choose.choose(AMIYA))
        self.assertEqual(
            needs.of(AMIYA, decoded)["hit"], needs.of(AMIYA)["hit"]
        )

    def test_plan_movement_player_zero_uses_player_pending_without_ui_pick(
        self,
    ) -> None:
        """结算中玩家 0 调用 plan_movement 不得抛 player_pick.Chosen，写入 player_pending。"""
        with working.based_on(core.state()):
            with mock.patch.object(
                state_machines, "_movement_leg", return_value=([], 0)
            ):
                state_machines.plan_movement(0, list(OFFICE))
            self.assertEqual(
                player_reactions.planned_behaviors(), [constant.Behavior.WAIT]
            )
            self.assertEqual(working.pending_interrupts(), ("0",))

    def test_aromatherapy_self_target_skips_npc_wait_constraint(self) -> None:
        """玩家对自己调香（target_id == 0）时正常生效且不写入干员等待约束或打断玩家。"""
        aim(0, 0)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 2)
        with (
            working.based_on(core.state()),
            mock.patch.object(warehouse, "add"),
            mock.patch.object(
                panel_starters.achievement_service, "settle_and_notify"
            ),
        ):
            panel_starters.start_aromatherapy(
                0,
                {
                    "behavior_id": constant.Behavior.AROMATHERAPY_7,
                    "minutes": 60,
                    "args": {"recipe_id": 7},
                },
            )
            self.assertEqual(flags.get(0, "aromatherapy"), 7)
            self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)
            self.assertEqual(achievement.get("aromatherapy_count"), 1)
            self.assertEqual(working.pending_interrupts(), ())
            self.assertIsNone(npc_constraints.get(AMIYA))

    def test_sex_assistant_requires_warden_in_group_sex_settlement(
        self,
    ) -> None:
        """群交结算在监狱长空缺时跳过调教助手约束，任命监狱长后正常挂起助手镜像约束。"""
        aim(0, AMIYA)
        stand(0, constant.Behavior.KISS_H, start_time=start_time(), duration=5)
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, AMIYA, imprisonment=True)
        with kernel_data.writing():
            prison.set_setting(12, 3)
            prison.toggle_assistant_behavior(constant.Behavior.KISS_H)
            work.set_warden(0)
        now_time = start_time() + datetime.timedelta(minutes=5)

        def keep_change(
            *_args: object, **_kwargs: object
        ) -> game_type.CharacterStatusChange:
            """占位结算钩子，原样返回空的变更对象。"""
            return game_type.CharacterStatusChange()

        with (
            working.based_on(core.state()),
            mock.patch.object(
                settle_behavior, "handle_instruct_data", side_effect=keep_change
            ),
            mock.patch.object(
                settle_behavior, "handle_event_data", side_effect=keep_change
            ),
        ):
            settle_behavior.handle_settle_behavior(0, now_time)
            self.assertFalse(handle_premise.handle_sex_assistant_on(0))
            self.assertEqual(
                prison_service.get_behavior_id_of_sex_assistant(), "0"
            )
            self.assertEqual(working.pending_interrupts(), ())
            self.assertIsNone(npc_constraints.get(KALTSIT))

        with kernel_data.writing():
            chara_life.work_type.set(KALTSIT, 191)
            work.set_warden(KALTSIT)

        with (
            working.based_on(core.state()),
            mock.patch.object(
                settle_behavior, "handle_instruct_data", side_effect=keep_change
            ),
            mock.patch.object(
                settle_behavior, "handle_event_data", side_effect=keep_change
            ),
        ):
            self.assertTrue(handle_premise.handle_sex_assistant_on(0))
            self.assertEqual(
                prison_service.get_behavior_id_of_sex_assistant(),
                constant.Behavior.KISS_H,
            )
            settle_behavior.handle_settle_behavior(0, now_time)
            act = npc_reactions.action_for(KALTSIT)
            assert act is not None and isinstance(act.action_data, Mapping)
            self.assertEqual(
                (
                    act.action_data["behavior_id"],
                    act.duration,
                    act.action_data["target"],
                ),
                (constant.Behavior.KISS_H, 5, AMIYA),
            )
            self.assertEqual(working.pending_interrupts(), (str(KALTSIT),))
