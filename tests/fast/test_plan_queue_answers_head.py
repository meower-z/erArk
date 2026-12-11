# -*- coding: UTF-8 -*-
"""
待续与约束钩子：角色下一次选行动时先执行已挂起行动，给别人挂起约束时打断他
======================================================================
博士与一名干员在同一场景。开始前给干员写一个 60 分钟的睡觉目标，给博士挂一个 7 分钟的休息脚本；
博士再点下「等待」（5 分钟）。等待开始时（结算途中）给干员施加 5 分钟的等待约束并打断她。
每个角色的结算与状态结算换成只记录的替身，只看内核与 player_reactions/npc_reactions：
- 博士先做挂起的休息，再做界面定下的等待；
- 干员先开始睡觉；等待约束挂上后她被打断，在博士的等待开始的同一分钟就开始等待，
  开始时缓存里换上了这个行为，行为的开始时间是内核里行动开始的那一分钟；
- 挂起的行动与约束都已消费清空。
"""

from unittest import mock

from Script.Core import constant
from Script.Design import character_behavior, handle_npc_ai
from Script.Kernel import core
from Script.Modules.domains import activity, npc_constraints, player_pending
from Script.Modules.gameplay_resolution import actions, player_reactions
from Script.Modules.npc_action_choice import choice, goals
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.world import play

NPC = 1
""" 被打断的干员 """


class PlanQueueAnswersHeadTest(FastTestCase):
    """挂起行动在角色下一次选行动时开始；给别人施加约束经 Interrupt 马上开始"""

    def test_head_starts_at_next_pick(self) -> None:
        """博士先做挂起的休息；干员被打断后马上开始等待约束"""
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        sleep_plan = choice.Plan(NPC)
        sleep_plan.intent = {
            "behavior_id": constant.Behavior.SLEEP,
            "minutes": 60,
        }
        kernel_data.written(goals.set_plan, sleep_plan, interrupt=False)
        kernel_data.written(
            player_pending.request_script, constant.Behavior.REST, 7, 0
        )
        player_starts: list[tuple[str, int, int]] = []
        npc_starts: list[tuple[str, int, int]] = []

        def loop() -> None:
            """博士行动开始时结算的替身：记下博士开始的行为，等待开始时给干员施加等待约束"""
            behavior = activity.behavior(0)
            player_starts.append(
                (behavior.behavior_id, core.world().clock, behavior.duration)
            )
            if behavior.behavior_id == constant.Behavior.WAIT:
                npc_constraints.hold_wait(NPC, 5)

        def settle(character_id: int) -> int:
            """状态结算的替身：记下干员开始的行为、内核时钟与缓存里行为开始的分钟"""
            if character_id == 0:
                loop()
                return 1
            behavior = activity.behavior(character_id)
            if behavior.behavior_id == constant.Behavior.SHARE_BLANKLY:
                return 1
            npc_starts.append(
                (
                    behavior.behavior_id,
                    core.world().clock,
                    actions.minutes(behavior.start_time),
                )
            )
            return 1

        with (
            mock.patch.object(
                character_behavior, "judge_character_status", settle
            ),
            mock.patch.object(
                handle_npc_ai, "choose_state_machine", return_value=None
            ),
        ):
            play(
                lambda: handle_instruct.handle_instruct(constant.Instruct.WAIT)
            )
        start = player_starts[0][1]
        self.assertEqual(
            player_starts,
            [
                (constant.Behavior.REST, start, 7),
                (constant.Behavior.WAIT, start + 7, 5),
            ],
            "博士先做挂起的休息，再做界面定下的等待",
        )
        self.assertEqual(
            npc_starts,
            [
                (constant.Behavior.SLEEP, start, start),
                (constant.Behavior.WAIT, start + 7, start + 7),
            ],
            "干员被打断，在博士的等待开始的同一分钟开始等待约束",
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])
        self.assertIsNone(npc_constraints.get(NPC))
        self.assertIsNone(goals.get(NPC))
