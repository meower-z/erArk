"""
玩家待续脚本 FIFO、脚本先于寻路与 has_h_end 统一语义回归测试
==============================================================
覆盖：
1. 多 CSE 事件连续挂起脚本按 FIFO 排队与消费，并兼容 v33 单字典 player.script 存档（#971）；
2. 脚本行为（如 CSE_A2_t_h_hp_0）先于寻路路段执行且执行后仍保留待走路线（#973）；
3. has_h_end 覆盖源石技艺解除与脚本中的 special_end_H_list，防止重复排 H 结束或误挂伴侣等待（#972）。
"""

import json
from collections.abc import Mapping
from typing import Any
from unittest import mock

from Script.Core import constant, num
from Script.Design import character_move, game_time, handle_premise
from Script.Kernel import core
from Script.Modules.domains import (
    flags,
    modes,
    npc_constraints,
    plan,
    player_pending,
)
from Script.Modules.gameplay_resolution import (
    events,
    instruct_plan_service,
    player_reactions,
    time_hooks,
)
from plugins import working_buffer as working
from Script.Modules.save_load import kernel_state
from Script.Settle import realtime_settle
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员 1 的角色编号 """
START = ["宿舍", "1区", "101"]
""" 测试出发地点 """
OFFICE = ["中枢", "博士办公室"]
""" 测试移动目标地点 """


def _action_data(act: core.Action | None) -> Mapping[str, Any]:
    """断言内核行动及其 action_data 映射非空并返回该映射。"""
    assert act is not None and isinstance(act.action_data, Mapping)
    return act.action_data


def _consume_one() -> core.Action:
    """经 PickNextAction 与 StartAction 钩子拾取并消费玩家 0 最高优先级待续行动。"""
    picked = player_reactions.pick_pending("0")
    assert isinstance(picked, core.Intercept)
    with kernel_data.writing():
        player_reactions.consume_pending(picked.value)
    return picked.value


def _settled_state() -> core.GameState:
    """构造时钟与新一天已结算的当前 GameState 视图，供事件触发函数读取。"""
    game = core.state()
    return core.with_data(
        game,
        {
            time_hooks.TICKED: game.clock,
            time_hooks.SETTLED_DAY: game_time.day(game.clock),
        },
    )


class PlayerPendingScriptAndHEndTest(FastTestCase):
    """验证多脚本 FIFO、脚本先于寻路与 has_h_end 覆盖技艺解除及结束H脚本。"""

    def setUp(self) -> None:
        """创建博士与阿米娅并将交互目标设为阿米娅。"""
        super().setUp()
        self.world.chara(0, "博士", position=START)
        self.world.chara(AMIYA, "阿米娅", position=START)
        aim(0, AMIYA)

    def test_multi_script_requests_preserve_fifo_order_and_round_trip(
        self,
    ) -> None:
        """验证连续挂起多条 CSE 脚本按 FIFO 排队、存档编解码往返无损并逐条消费。"""
        with kernel_data.writing():
            instruct_plan_service.plan_instruct_common_settle(
                constant.Behavior.H, 0, AMIYA, 5
            )
            instruct_plan_service.plan_instruct_common_settle(
                constant.Behavior.FINGER_INSERTION, 0, AMIYA, 5
            )
        expected = [
            constant.Behavior.H,
            constant.Behavior.FINGER_INSERTION,
        ]
        self.assertEqual(player_reactions.planned_behaviors(), expected)

        decoded = kernel_state.decode(
            kernel_state.encode(core.state()), tagged=True
        )
        self.assertEqual(player_reactions.planned_behaviors(decoded), expected)

        first = _consume_one()
        self.assertEqual(
            _action_data(first)["behavior_id"], constant.Behavior.H
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.FINGER_INSERTION],
        )
        second = _consume_one()
        self.assertEqual(
            _action_data(second)["behavior_id"],
            constant.Behavior.FINGER_INSERTION,
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_legacy_single_dict_player_script_save_normalizes_and_appends(
        self,
    ) -> None:
        """验证旧版 v33 单字典 player.script 存档可正常读取、追加第二条脚本并按 FIFO 消费。"""
        doc = json.loads(json.dumps(kernel_state.encode(core.state())))
        idle_status = core.Action(
            "0", "kernel.Idle", None, doc["clock"], 0
        ).status.value
        doc["characters"]["0"] = {
            "action": {
                "action_id": "kernel.Idle",
                "action_data": None,
                "start": doc["clock"],
                "duration": 0,
                "status": idle_status,
                "interrupted_at": None,
                "end_settled": False,
            },
            "data": {
                player_pending.SCRIPT: {
                    "behavior_id": constant.Behavior.H,
                    "minutes": 5,
                    "target": AMIYA,
                }
            },
        }
        decoded = kernel_state.decode(doc, tagged=True)
        self.assertEqual(
            player_reactions.planned_behaviors(decoded),
            [constant.Behavior.H],
        )
        with working.based_on(decoded):
            player_pending.request_script(
                constant.Behavior.FINGER_INSERTION, 5, AMIYA
            )
            self.assertEqual(
                player_reactions.planned_behaviors(),
                [
                    constant.Behavior.H,
                    constant.Behavior.FINGER_INSERTION,
                ],
            )
            first = player_reactions.pick_pending("0")
            assert isinstance(first, core.Intercept)
            player_reactions.consume_pending(first.value)
            self.assertEqual(
                _action_data(first.value)["behavior_id"],
                constant.Behavior.H,
            )
            second = player_reactions.pick_pending("0")
            assert isinstance(second, core.Intercept)
            player_reactions.consume_pending(second.value)
            self.assertEqual(
                _action_data(second.value)["behavior_id"],
                constant.Behavior.FINGER_INSERTION,
            )
            self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_script_runs_before_route_leg_and_preserves_route(self) -> None:
        """验证事件同挂结束H脚本与寻路路段时先执行脚本结束H，再保留路线并执行移动。"""
        with kernel_data.writing():
            instruct_plan_service.plan_instruct_common_settle(
                constant.Behavior.T_H_HP_0, 0, AMIYA, 5
            )
            plan.set_route([OFFICE, START])
            character_move.plan_settlement_move(OFFICE, 4, OFFICE)

        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.T_H_HP_0, constant.Behavior.MOVE],
        )
        first = _consume_one()
        self.assertEqual(
            _action_data(first)["behavior_id"], constant.Behavior.T_H_HP_0
        )
        self.assertTrue(player_pending.has_route_leg())
        with kernel_data.writing():
            character_move.continue_player_route()
        self.assertEqual(plan.route(), [OFFICE, START])

        second = _consume_one()
        self.assertEqual(
            _action_data(second)["behavior_id"], constant.Behavior.MOVE
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_has_h_end_covers_arts_break_and_suppresses_duplicate_h_end(
        self,
    ) -> None:
        """验证挂起解除催眠或解除时停时 has_h_end 为真，阻止 PlayerSpent、HEnd 与重复 plan_h_end。"""
        kernel_data.set_needs(0, sanity=num.from_int(0), hit=num.from_int(1))
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        with mock.patch.object(
            handle_premise, "handle_target_in_hypnosis", return_value=True
        ):
            kernel_data.written(realtime_settle.break_arts)
            settled = _settled_state()
            self.assertTrue(player_pending.has_h_end(settled))
            self.assertFalse(events._player_spent(settled))
            self.assertIsNone(events._h_end_for(settled, str(AMIYA)))
        kernel_data.written(
            handle_instruct.plan_h_end, constant.Behavior.H_HP_0
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.HYPNOSIS_CANCEL],
        )
        self.assertIsNone(npc_constraints.get(AMIYA))

        _consume_one()
        kernel_data.set_world(modes.set_time_stop, True)
        with mock.patch.object(
            handle_premise, "handle_target_in_hypnosis", return_value=False
        ):
            kernel_data.written(realtime_settle.break_arts)
            settled = _settled_state()
            self.assertTrue(player_pending.has_h_end(settled))
            self.assertFalse(events._player_spent(settled))
        kernel_data.written(
            handle_instruct.plan_group_sex_end,
            constant.Behavior.GROUP_SEX_PL_HP_0_END,
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.TIME_STOP_OFF],
        )
        self.assertIsNone(npc_constraints.get(AMIYA))

    def test_has_h_end_covers_scripted_special_end_h_and_ignores_normal_script(
        self,
    ) -> None:
        """验证普通脚本不触发 has_h_end，脚本队列含 special_end_H_list 时 has_h_end 生效。"""
        kernel_data.put(flags.set, AMIYA, is_h=True, tired=True)
        kernel_data.written(
            player_pending.request_script, constant.Behavior.H, 5, AMIYA
        )
        settled = _settled_state()
        self.assertFalse(player_pending.has_h_end(settled))
        self.assertEqual(events._h_end_for(settled, str(AMIYA)), str(AMIYA))

        kernel_data.set_needs(0, hit=num.from_int(1))
        settled_spent = _settled_state()
        self.assertTrue(events._player_spent(settled_spent))

        kernel_data.written(
            player_pending.request_script, constant.Behavior.T_H_HP_0, 5, AMIYA
        )
        settled_with_end = _settled_state()
        self.assertTrue(player_pending.has_h_end(settled_with_end))
        self.assertFalse(events._player_spent(settled_with_end))
        self.assertIsNone(events._h_end_for(settled_with_end, str(AMIYA)))
        kernel_data.written(
            handle_instruct.plan_h_end, constant.Behavior.H_HP_0
        )
        self.assertIsNone(player_pending.slot_record(player_pending.H_END))
        self.assertIsNone(npc_constraints.get(AMIYA))
