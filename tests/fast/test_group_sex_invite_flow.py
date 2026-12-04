"""
受邀前往群交途中经状态机与私有目标决策的回归测试
==============================================
验证受邀干员在途中遭遇木头人催眠、疲劳爆睡、监禁或空气催眠时交回正常状态机决策；
验证群交与性技实操课均结束时停止追赶并清空受邀标记与移动终目标；
验证寻路不可达时仅等待 5 分钟一次后回落正常状态机，以及取消邀请清空待开始私有目标。
"""

from collections.abc import Mapping
from unittest import mock

from Script.Core import constant
from Script.Design import (
    character_behavior,
    character_move,
    handle_npc_ai,
    instuct_judege,
)
from Script.Kernel import core
from Script.Modules.domains import activity, flags, hypnosis, modes
from Script.Modules.gameplay_resolution import group_sex_invite_service as inv
from Script.Modules.npc_action_choice import choice, choose, goals
from tests import kernel_data
from tests.fast.base import FastTestCase


class InviteEnRouteFlowTest(FastTestCase):
    """受邀前往群交途中经状态机与私有目标决策的回归测试。"""

    def setUp(self) -> None:
        """创建玩家与远端干员，并准备群交模式与远端场景。"""
        super().setUp()
        self.away = ["中枢", "博士办公室"]
        self.world.scene(self.away)
        self.world.chara(0, "博士")
        self.world.chara(1, "干员1")
        self.world.move(1, self.away)
        kernel_data.set_world(modes.set_group_sex, True)
        self.enterContext(
            mock.patch.object(
                instuct_judege,
                "calculation_instuct_judege",
                return_value=[True],
            )
        )

    def _set_en_route(self) -> None:
        """将干员1置为已走过首段、正带着移动终目标赶往玩家位置的途中状态。"""
        kernel_data.put(flags.set, 1, go_to_join_group_sex=True)
        kernel_data.put(
            activity.update_behavior,
            1,
            move_final_target=list(activity.position(0)),
        )

    def test_blockhead_en_route_does_not_bypass_state_machine(self) -> None:
        """受邀干员途中被体控催眠成木头人时应原地发呆，不得绕过状态机继续移动。"""
        self._set_en_route()
        kernel_data.put(hypnosis.set, 1, blockhead=True)
        act = choose.choose(1)
        data = act.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.SHARE_BLANKLY)

    def test_asleep_and_abnormal_en_route_use_survival_and_abnormal_ai(
        self,
    ) -> None:
        """受邀干员途中陷入疲劳爆睡、监禁或空气催眠时应走正常生存/异常状态机，不得继续移动。"""
        self._set_en_route()
        kernel_data.set_needs(1, tired=160)
        sleep_act = choose.choose(1)
        sleep_data = sleep_act.action_data
        assert isinstance(sleep_data, Mapping)
        self.assertEqual(sleep_data["behavior_id"], constant.Behavior.SLEEP)

        kernel_data.set_needs(1, tired=0)
        kernel_data.put(flags.set, 1, imprisonment=True)
        prison_act = choose.choose(1)
        prison_data = prison_act.action_data
        assert isinstance(prison_data, Mapping)
        self.assertEqual(
            (prison_data["behavior_id"], prison_data["minutes"]),
            (constant.Behavior.WAIT, 30),
        )

        kernel_data.put(flags.set, 1, imprisonment=False, unconscious_h=5)
        air_act = choose.choose(1)
        air_data = air_act.action_data
        assert isinstance(air_data, Mapping)
        self.assertEqual(
            (air_data["behavior_id"], air_data["minutes"]),
            (constant.Behavior.WAIT, 10),
        )

    def test_stops_chasing_after_group_sex_and_sex_class_end(self) -> None:
        """群交与性技实操课均已结束时，途中受邀干员应停止追赶并清除受邀标记与终目标。"""
        self._set_en_route()
        kernel_data.set_world(modes.set_group_sex, False)
        kernel_data.set_world(modes.set_sex_class, False)
        act = choose.choose(1)
        data = act.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.SHARE_BLANKLY)
        fields = data.get("fields", {})
        assert isinstance(fields, Mapping)
        self.assertIs(fields.get("sp_flag.go_to_join_group_sex"), False)
        self.assertEqual(fields.get("behavior.move_final_target"), ())

        kernel_data.put(activity.update_behavior, 1, move_final_target=[])
        with mock.patch.object(
            handle_npc_ai,
            "choose_state_machine",
            return_value=constant.StateMachine.WAIT_30_MIN,
        ):
            after = choose.choose(1)
        after_data = after.action_data
        assert isinstance(after_data, Mapping)
        self.assertEqual(
            (after_data["behavior_id"], after_data["minutes"]),
            (constant.Behavior.WAIT, 30),
        )

    def test_unreachable_invite_waits_once_then_falls_back_to_normal_ai(
        self,
    ) -> None:
        """寻路不可达时受邀干员仅等待 5 分钟一次，消费后回落正常状态机而不死循环等待。"""
        with (
            mock.patch.object(choice, "route_minutes", return_value=0),
            mock.patch.object(
                character_move,
                "character_move",
                return_value=("full", [], [], 0),
            ),
        ):
            with kernel_data.writing():
                inv.invite(1)
            first = choose.choose(1)
            first_data = first.action_data
            assert isinstance(first_data, Mapping)
            self.assertEqual(
                (first_data["behavior_id"], first_data["minutes"]),
                (constant.Behavior.WAIT, 5),
            )
            with (
                mock.patch.object(
                    character_behavior, "judge_character_status", return_value=1
                ),
                kernel_data.writing(),
            ):
                core._loop_calls(core.start_action, first)
            with kernel_data.writing():
                character_behavior.end_action(1)
            with mock.patch.object(
                handle_npc_ai,
                "choose_state_machine",
                return_value=constant.StateMachine.WAIT_30_MIN,
            ):
                second = choose.choose(1)
            second_data = second.action_data
            assert isinstance(second_data, Mapping)
            self.assertEqual(
                (second_data["behavior_id"], second_data["minutes"]),
                (constant.Behavior.WAIT, 30),
            )

    def test_cancel_invite_drops_pending_goal_and_returns_to_normal_ai(
        self,
    ) -> None:
        """在首段移动开始前取消邀请应同时清掉待开始私有目标并恢复正常状态机选择。"""
        with mock.patch.object(choice, "route_minutes", return_value=6):
            with kernel_data.writing():
                inv.invite(1)
            with kernel_data.writing():
                inv.invite(1)
        self.assertIsNone(goals.get(1))
        self.assertFalse(flags.get(1, "go_to_join_group_sex"))
        self.assertEqual(activity.behavior(1).move_final_target, [])
        with mock.patch.object(
            handle_npc_ai,
            "choose_state_machine",
            return_value=constant.StateMachine.WAIT_30_MIN,
        ):
            act = choose.choose(1)
        data = act.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(
            (data["behavior_id"], data["minutes"]),
            (constant.Behavior.WAIT, 30),
        )

    def test_healthy_invited_npc_continues_move_while_active(self) -> None:
        """群交或课堂进行中且健康可通行时，途中受邀干员经 CONTINUE_MOVE 继续前往玩家位置。"""
        self._set_en_route()
        act = choose.choose(1)
        data = act.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.MOVE)

        kernel_data.set_world(modes.set_group_sex, False)
        kernel_data.set_world(modes.set_sex_class, True)
        class_act = choose.choose(1)
        class_data = class_act.action_data
        assert isinstance(class_data, Mapping)
        self.assertEqual(class_data["behavior_id"], constant.Behavior.MOVE)
