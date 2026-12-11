"""
群交力竭退出与 _h_members_wait 约束保留回归测试
==============================================
验证群交结束等待（_h_members_wait）不会把已挂起的 GROUP_SEX_TIRED_EXIT 覆盖成 WAIT_HOLD，
从而保证最后一名力竭干员在 commit_group_sex_tired_exit 与真实 core.step() 触发 GroupExit 时
保留退出约束且不再触发 EventStillTrue，同时其他在场 H 成员仍按原逻辑被覆盖为 WAIT_HOLD。
"""

from collections.abc import Mapping

from immutables import Map

from Script.Core import constant, num
from Script.Design import game_time, handle_npc_ai
from Script.Kernel import core
from Script.Modules.domains import (
    flags,
    modes,
    npc_constraints,
)
from Script.Modules.gameplay_resolution import (
    actions,
    events,
    npc_reactions,
    player_reactions,
    time_hooks,
)
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员1的角色id """
KALTSIT = 2
""" 测试干员2的角色id """
TEXAS = 3
""" 测试干员3的角色id """
EXUSIAI = 4
""" 测试干员4的角色id """


class HMembersWaitTiredExitTest(FastTestCase):
    """验证 _h_members_wait 保留 GROUP_SEX_TIRED_EXIT 并覆盖其余 H 成员约束。"""

    def setUp(self) -> None:
        """创建玩家与同场景测试干员。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.chara(KALTSIT, "凯尔希")

    def test_last_exhausted_group_sex_member_passes_group_exit_step(
        self,
    ) -> None:
        """群交最后一名力竭干员经 core.step() 触发 GroupExit 时不报 EventStillTrue 且保留退出约束。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.set_needs(0, hit=num.from_int(100))
        kernel_data.set_needs(AMIYA, hit=num.from_int(1))
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        base = kernel_data.reprojected(core.world())
        clock = base.clock
        act_player = core.Action("0", core.idle.name, None, clock, 30)
        act_amiya = core.Action(
            str(AMIYA),
            actions.behave.name,
            {"behavior_id": constant.Behavior.WAIT, "minutes": 30},
            clock,
            30,
        )
        act_kaltsit = core.Action(str(KALTSIT), core.idle.name, None, clock, 30)
        chars = Map(
            {
                "0": core.Character(act_player, base.characters["0"].data),
                str(AMIYA): core.Character(
                    act_amiya, base.characters[str(AMIYA)].data
                ),
                str(KALTSIT): core.Character(
                    act_kaltsit, base.characters[str(KALTSIT)].data
                ),
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(clock, chars, base.data),
                {
                    time_hooks.TICKED: clock,
                    time_hooks.SETTLED_DAY: game_time.day(clock),
                },
            )
        )
        self.assertEqual(
            events._group_exit_for(core.world(), str(AMIYA)), str(AMIYA)
        )

        core.step()

        after = core.world().snapshot_with_index()
        self.assertEqual(
            npc_constraints.kind_of(AMIYA, after),
            npc_constraints.GROUP_SEX_TIRED_EXIT,
        )
        self.assertTrue(npc_constraints.is_exiting_group_sex(AMIYA, after))
        self.assertIsNone(events._group_exit_for(after, str(AMIYA)))
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.GROUP_SEX_END],
        )
        act = npc_reactions.action_for(AMIYA, after)
        assert act is not None and isinstance(act.action_data, Mapping)
        self.assertEqual(
            act.action_data["behavior_id"],
            constant.Behavior.GROUP_SEX_NPC_HP_0_END,
        )

    def test_commit_group_sex_tired_exit_last_member_keeps_all_exiting(
        self,
    ) -> None:
        """最后一名力竭干员退出触发结束群交时，所有已挂起退出约束的干员均保持 GROUP_SEX_TIRED_EXIT。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.set_needs(0, hit=num.from_int(100))
        kernel_data.set_needs(AMIYA, hit=num.from_int(1))
        kernel_data.set_needs(KALTSIT, hit=num.from_int(1))
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        kernel_data.put(flags.set, KALTSIT, is_h=True, tired=True)
        kernel_data.written(
            npc_constraints.request_group_sex_tired_exit,
            KALTSIT,
            5,
            interrupt=False,
        )
        before = core.world().snapshot_with_index()
        self.assertEqual(events.tired_case(AMIYA, before), "group")
        self.assertIsNone(events.tired_case(KALTSIT, before))

        with kernel_data.scratch(before) as w:
            handle_npc_ai.commit_group_sex_tired_exit(AMIYA)
            after = w.snapshot_with_index()

        self.assertTrue(npc_constraints.is_exiting_group_sex(AMIYA, after))
        self.assertTrue(npc_constraints.is_exiting_group_sex(KALTSIT, after))
        self.assertIsNone(events.tired_case(AMIYA, after))
        self.assertIsNone(events.tired_case(KALTSIT, after))
        self.assertIsNone(events._group_exit_for(after, str(AMIYA)))
        self.assertIsNone(events._group_exit_for(after, str(KALTSIT)))

    def test_h_members_wait_preserves_tired_exit_and_overwrites_others(
        self,
    ) -> None:
        """_h_members_wait 保留 GROUP_SEX_TIRED_EXIT，并将其余 H 成员（含 GROUP_SEX_JOIN 与 WARDEN_ASSIST）覆写为 WAIT_HOLD。"""
        self.world.chara(TEXAS, "德克萨斯")
        self.world.chara(EXUSIAI, "能天使")
        for cid in (AMIYA, KALTSIT, TEXAS, EXUSIAI):
            kernel_data.put(flags.set, cid, is_h=True)
        with kernel_data.writing():
            npc_constraints.request_group_sex_tired_exit(
                AMIYA, 5, interrupt=False
            )
            npc_constraints.request_group_sex_join(KALTSIT, 5, interrupt=False)
            npc_constraints.request_warden_assist(
                TEXAS, constant.Behavior.KISS_H, 6, AMIYA, interrupt=False
            )

        with (
            kernel_data.scratch() as w,
            kernel_data.capture_interrupts() as interrupted_list,
        ):
            handle_instruct._h_members_wait()
            interrupted = tuple(interrupted_list)
            after = w.snapshot_with_index()

        self.assertEqual(
            dict(npc_constraints.get(AMIYA, after) or {}),
            {
                "kind": npc_constraints.GROUP_SEX_TIRED_EXIT,
                "minutes": 5,
                "target": AMIYA,
            },
        )
        for cid in (KALTSIT, TEXAS, EXUSIAI):
            with self.subTest(cid=cid):
                self.assertEqual(
                    dict(npc_constraints.get(cid, after) or {}),
                    {"kind": npc_constraints.WAIT_HOLD, "minutes": 10},
                )
        self.assertNotIn(str(AMIYA), interrupted)
        for cid in (KALTSIT, TEXAS, EXUSIAI):
            self.assertIn(str(cid), interrupted)
