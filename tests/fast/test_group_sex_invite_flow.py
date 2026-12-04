"""
群交与性技实操课受邀前往流程回归测试
====================================
验证受邀干员经目标表与状态机前往玩家位置，并由 GroupInviteEnd 事件在双模式结束时清理受邀标记：
1. 处于木头人、疲劳 100%、安眠药、烂醉、监禁或空气催眠等异常态时，受邀干员不再抢占移动。
2. 助理与带需求标记的干员可完成多段移动，每段把 move_final_target 绑定到 move_target，
   途中玩家换房间后下一段动态追踪新位置，抵达后分别进入加入群交与加入性技实操课。
3. 群交与实操课均关闭后，GroupInviteEnd 经真实 core.step 清理木头人、睡眠与离场干员标记，
   不触碰 wait_flag，实操课仍开启时不触发，且事件幂等不触发 EventStillTrue。
4. 目标房间不可达时保持 5 分钟等待并保留受邀标记，双模式结束后由 GroupInviteEnd 终止等待循环。
"""

from collections.abc import Mapping
import datetime
from typing import cast
from unittest import mock

from immutables import Map

from Script.Core import constant
from Script.Design import (
    character_behavior,
    game_time,
    handle_npc_ai,
    map_handle,
)
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    flags,
    h_state,
    hypnosis,
    modes,
    relations,
)
from Script.Modules.gameplay_resolution import actions, time_hooks
from Script.Modules.npc_action_choice import choice, choose
from Script.System.Education_System import sex_class_handle
from tests import kernel_data
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员 1 的角色 id。 """
KALTSIT = 2
""" 测试干员 2 的角色 id。 """
TEXAS = 3
""" 测试干员 3 的角色 id。 """
ROOM_A = ["中枢", "博士房间"]
""" 玩家初始房间路径。 """
ROOM_B = ["中枢", "博士办公室"]
""" 受邀干员初始房间路径，距离 ROOM_A 需要经过走廊两段移动。 """
CORRIDOR = ["中枢", "走廊"]
""" ROOM_A 与 ROOM_B 之间的中转走廊路径。 """


class GroupSexInviteFlowTest(FastTestCase):
    """验证受邀前往群交/性技实操课的目标优先级、多段追踪、不可达等待与结束清理事件。"""

    def setUp(self) -> None:
        """创建玩家与三名已起床干员，并初始化中枢房间与走廊场景。"""
        super().setUp()
        for path in (ROOM_A, ROOM_B, CORRIDOR):
            self.world.scene(path)
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.chara(KALTSIT, "凯尔希")
        self.world.chara(TEXAS, "德克萨斯")
        self.world.move(0, ROOM_A)
        for cid in (AMIYA, KALTSIT, TEXAS):
            self.world.move(cid, ROOM_B)

    def _pick_behavior(self, cid: int) -> tuple[str, int]:
        """
        读取指定干员下一次选择的行动行为 id 与时长。
        Keyword arguments:
        cid -- 干员角色 id
        Return arguments:
        tuple[str, int] -- (behavior_id, duration)
        """
        act = choose.choose(cid)
        data = act.action_data
        assert isinstance(data, Mapping)
        return str(data["behavior_id"]), act.duration

    def _busy_state(self, npc_ids: tuple[int, ...]) -> core.GameState:
        """
        构造所有角色正执行长耗时行动、且当前分钟时钟已结算的 GameState。
        Keyword arguments:
        npc_ids -- 需要置入进行中行动的干员 id 集合
        Return arguments:
        core.GameState -- 可直接运行 core.step 检验事件触发的内核状态
        """
        game = kernel_data.reprojected(core.state())
        clock = game.clock
        chars = dict(game.characters)
        for cid in (0, *npc_ids):
            key = str(cid)
            old = chars[key]
            chars[key] = core.Character(
                core.Action(key, actions.behave.name, None, clock - 1, 600),
                old.data,
            )
        return core.with_data(
            core.GameState(clock, Map(chars), game.data),
            {
                time_hooks.TICKED: clock,
                time_hooks.SETTLED_DAY: game_time.day(clock),
            },
        )

    def test_invited_abnormal_or_hypnotized_npc_does_not_move(self) -> None:
        """受邀干员处于木头人、疲劳100%、安眠药、烂醉、监禁或空气催眠时不得移动。"""
        cases: list[tuple[str, object, str]] = [
            (
                "blockhead",
                lambda: kernel_data.put(hypnosis.set, AMIYA, blockhead=True),
                constant.Behavior.SHARE_BLANKLY,
            ),
            (
                "tired_100",
                lambda: kernel_data.set_needs(AMIYA, tired=160),
                constant.Behavior.SLEEP,
            ),
            (
                "sleep_pills",
                lambda: kernel_data.put(
                    h_state.set_body_item,
                    AMIYA,
                    9,
                    True,
                    game_time.now() + datetime.timedelta(hours=2),
                ),
                constant.Behavior.SLEEP,
            ),
            (
                "drunk_level_3",
                lambda: kernel_data.set_needs(AMIYA, drunk=1000),
                constant.Behavior.SLEEP,
            ),
            (
                "imprisonment",
                lambda: kernel_data.put(flags.set, AMIYA, imprisonment=True),
                constant.Behavior.WAIT,
            ),
            (
                "unconscious_h_5",
                lambda: kernel_data.put(flags.set, AMIYA, unconscious_h=5),
                constant.Behavior.WAIT,
            ),
        ]
        for label, apply_state, expected_behavior in cases:
            with self.subTest(case=label):
                self.setUp()
                kernel_data.set_world(modes.set_group_sex, True)
                kernel_data.put(flags.set, AMIYA, go_to_join_group_sex=True)
                assert callable(apply_state)
                apply_state()
                behavior_id, _minutes = self._pick_behavior(AMIYA)
                self.assertNotEqual(behavior_id, constant.Behavior.MOVE)
                self.assertEqual(behavior_id, expected_behavior)

    def test_multi_hop_assistant_and_active_need_track_player_and_join(
        self,
    ) -> None:
        """助理与带需求标记干员完成多段追踪移动，每段绑定 move_final_target 并在到场后加入。"""
        kernel_data.put(relations.assistant_character_id.set, 0, AMIYA)
        kernel_data.put(flags.set, AMIYA, go_to_join_group_sex=True)
        kernel_data.put(
            flags.set, KALTSIT, sleep=True, go_to_join_group_sex=True
        )

        with mock.patch.object(
            character_behavior, "judge_character_status", return_value=1
        ):
            kernel_data.set_world(modes.set_group_sex, True)
            kernel_data.set_world(modes.set_sex_class, False)
            leg1_amiya = choose.choose(AMIYA)
            self.assertEqual(
                leg1_amiya.action_id, "gameplay_resolution.move_leg"
            )
            with kernel_data.writing():
                core._loop_calls(core.start_action, leg1_amiya)
            beh_amiya = activity.behavior(AMIYA)
            self.assertEqual(beh_amiya.behavior_id, constant.Behavior.MOVE)
            self.assertEqual(beh_amiya.move_target, CORRIDOR)
            self.assertEqual(beh_amiya.move_final_target, CORRIDOR)

            kernel_data.set_world(modes.set_group_sex, False)
            kernel_data.set_world(modes.set_sex_class, True)
            leg1_kal = choose.choose(KALTSIT)
            self.assertEqual(leg1_kal.action_id, "gameplay_resolution.move_leg")
            with kernel_data.writing():
                core._loop_calls(core.start_action, leg1_kal)
            beh_kal = activity.behavior(KALTSIT)
            self.assertEqual(beh_kal.behavior_id, constant.Behavior.MOVE)
            self.assertEqual(beh_kal.move_target, CORRIDOR)
            self.assertEqual(beh_kal.move_final_target, CORRIDOR)

            with kernel_data.writing():
                map_handle.character_move_scene(ROOM_B, CORRIDOR, AMIYA)
                map_handle.character_move_scene(ROOM_B, CORRIDOR, KALTSIT)
            self.assertEqual(activity.behavior(AMIYA).move_final_target, [])
            self.assertEqual(activity.behavior(KALTSIT).move_final_target, [])

            self.world.move(0, ROOM_B)

            kernel_data.set_world(modes.set_group_sex, True)
            kernel_data.set_world(modes.set_sex_class, False)
            leg2_amiya = choose.choose(AMIYA)
            self.assertEqual(
                leg2_amiya.action_id, "gameplay_resolution.move_leg"
            )
            with kernel_data.writing():
                core._loop_calls(core.start_action, leg2_amiya)
            self.assertEqual(activity.behavior(AMIYA).move_target, ROOM_B)
            self.assertEqual(activity.behavior(AMIYA).move_final_target, ROOM_B)

            kernel_data.set_world(modes.set_group_sex, False)
            kernel_data.set_world(modes.set_sex_class, True)
            leg2_kal = choose.choose(KALTSIT)
            self.assertEqual(leg2_kal.action_id, "gameplay_resolution.move_leg")
            with kernel_data.writing():
                core._loop_calls(core.start_action, leg2_kal)
            self.assertEqual(activity.behavior(KALTSIT).move_target, ROOM_B)
            self.assertEqual(
                activity.behavior(KALTSIT).move_final_target, ROOM_B
            )

            with kernel_data.writing():
                map_handle.character_move_scene(CORRIDOR, ROOM_B, AMIYA)
                map_handle.character_move_scene(CORRIDOR, ROOM_B, KALTSIT)

        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.set_world(modes.set_sex_class, False)
        join_amiya = choose.choose(AMIYA)
        join_amiya_data = cast(Mapping[str, object], join_amiya.action_data)
        self.assertEqual(
            join_amiya_data["behavior_id"], constant.Behavior.JOIN_GROUP_SEX
        )

        kernel_data.set_world(modes.set_group_sex, False)
        kernel_data.set_world(modes.set_sex_class, True)
        with (
            mock.patch.object(
                sex_class_handle, "get_must_attend_set", return_value=set()
            ),
            mock.patch.object(
                sex_class_handle, "judge_can_join_sex_class", return_value=True
            ),
        ):
            join_kal = choose.choose(KALTSIT)
        self.assertEqual(
            join_kal.action_id, "gameplay_resolution.join_sex_class"
        )

    def test_group_invite_end_event_via_core_step(self) -> None:
        """双模式关闭后 GroupInviteEnd 经 core.step 清理各状态受邀标记且保持幂等。"""
        kernel_data.put(flags.set, 0, is_h=True)
        kernel_data.put(flags.set, AMIYA, go_to_join_group_sex=True)
        kernel_data.put(hypnosis.set, AMIYA, blockhead=True)
        kernel_data.put(
            flags.set, KALTSIT, go_to_join_group_sex=True, sleep=True
        )
        kernel_data.put(
            activity.update_behavior,
            KALTSIT,
            behavior_id=constant.Behavior.SLEEP,
        )
        kernel_data.put(
            activity.set_state, KALTSIT, constant.CharacterStatus.STATUS_SLEEP
        )
        kernel_data.put(
            flags.set, TEXAS, go_to_join_group_sex=True, wait_flag=True
        )

        kernel_data.set_world(modes.set_group_sex, False)
        kernel_data.set_world(modes.set_sex_class, True)
        core.reset_state(self._busy_state((AMIYA, KALTSIT, TEXAS)))
        before_clock = core.state().clock
        core.step()
        self.assertGreater(core.state().clock, before_clock)
        for cid in (AMIYA, KALTSIT, TEXAS):
            self.assertTrue(flags.get(cid, "go_to_join_group_sex"))

        kernel_data.set_world(modes.set_sex_class, False)
        core.reset_state(self._busy_state((AMIYA, KALTSIT, TEXAS)))
        for _ in range(3):
            core.step()
        for cid in (AMIYA, KALTSIT, TEXAS):
            self.assertFalse(flags.get(cid, "go_to_join_group_sex"))
        self.assertTrue(flags.get(TEXAS, "wait_flag"))

        settled_clock = core.state().clock
        core.step()
        self.assertGreater(core.state().clock, settled_clock)

    def test_unreachable_room_waits_5m_until_session_ends(self) -> None:
        """目标不可达时受邀干员等待 5 分钟并保留标记，双模式结束后由事件清标记停止等待。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.set_world(modes.set_sex_class, False)
        kernel_data.put(flags.set, AMIYA, go_to_join_group_sex=True)

        with mock.patch.object(choice, "route_minutes", return_value=0):
            self.assertEqual(handle_npc_ai.choose_state_machine(AMIYA), 99)
            self.assertEqual(
                self._pick_behavior(AMIYA), (constant.Behavior.WAIT, 5)
            )
            self.assertTrue(flags.get(AMIYA, "go_to_join_group_sex"))

            kernel_data.set_world(modes.set_group_sex, False)
            core.reset_state(self._busy_state((AMIYA,)))
            core.step()
            self.assertFalse(flags.get(AMIYA, "go_to_join_group_sex"))
            self.assertNotEqual(handle_npc_ai.choose_state_machine(AMIYA), 99)
