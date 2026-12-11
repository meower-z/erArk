"""
玩家 0 强制待续状态与钩子全路径测试
===================================
覆盖：
1. player_pending 严格拒绝非玩家 0（who != 0）与非法封闭值；
2. ArtsBreak 单解除、双解除顺序（HYPNOSIS_CANCEL -> TIME_STOP_OFF）及高于 H_END/PlayerSpent 的优先级；
3. H_END / GROUP_SEX_END / GROUP_SEX_TO_H 优先级与 H_END 清空失效转普通H；
4. 无意识H两步退出（带反应两步与愤怒一步直达 NO_CONSCIOUS_H_END）及被吵醒；
5. 寻路路段、plan_settlement_move、等待至对象行动结束、CONTINUE_H 等待与 _plan_then；
6. StartAction 钩子消费（含开始门回退发呆不死循环）；
7. player_pending 存档编解码往返及 v0/v31/v32 遗留 plan.queue 存档无错剥离。
"""

import json
import os
import tempfile
from collections.abc import Mapping
from typing import Any
from unittest import mock

from Script.Core import constant, game_type, num
from Script.Design import (
    character_move,
    game_time,
    handle_npc_ai,
    handle_npc_ai_in_h,
    handle_premise,
)
from Script.Kernel import core
from Script.Modules.domains import (
    flags,
    modes,
    plan,
    player_pending,
    roster,
)
from Script.Modules.gameplay_resolution import (
    events,
    instruct_plan_service,
    player_reactions,
    player_starters,
    start_gate,
)
from Script.Modules.save_load import index, kernel_state, upgrade
from Script.Settle import default as settle_default, realtime_settle
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data, legacy_save
from tests.chara_activity import aim, behave
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员 1 的角色编号 """
KALTSIT = 2
""" 测试干员 2 的角色编号 """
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


class PlayerPendingBoundaryTest(FastTestCase):
    """验证 player_pending 严格限定玩家 0 并拒绝非法封闭变体。"""

    def setUp(self) -> None:
        """创建玩家 0 与干员 1 并打开工作集缓冲区。"""
        super().setUp()
        self.world.chara(0, "博士", position=START)
        self.world.chara(AMIYA, "阿米娅", position=START)
        self.enterContext(kernel_data.scratch())

    def test_refuses_non_player_on_all_apis(self) -> None:
        """验证全部读写与清空入口传入 who=1 均抛出 ValueError。"""
        calls = (
            lambda: player_pending.slot_record(player_pending.H_END, who=1),
            lambda: player_pending.clear_slot(player_pending.H_END, who=1),
            lambda: player_pending.clear_all(who=1),
            lambda: player_pending.request_arts_break(
                constant.Behavior.TIME_STOP_OFF, 1, 0, who=1
            ),
            lambda: player_pending.has_arts_break(
                constant.Behavior.TIME_STOP_OFF, who=1
            ),
            lambda: player_pending.request_h_end(
                constant.Behavior.END_H, 0, who=1
            ),
            lambda: player_pending.has_h_end(who=1),
            lambda: player_pending.request_group_sex_to_h(1, who=1),
            lambda: player_pending.request_unconscious_h_exit(1, who=1),
            lambda: player_pending.advance_unconscious_h_exit(who=1),
            lambda: player_pending.request_wake_by_noise(1, who=1),
            lambda: player_pending.request_wait_hold(5, who=1),
            lambda: player_pending.request_route_leg(
                constant.Behavior.MOVE, 2, 1, OFFICE, OFFICE, who=1
            ),
            lambda: player_pending.has_route_leg(who=1),
            lambda: player_pending.script_records(who=1),
            lambda: player_pending.request_script(
                constant.Behavior.WAIT, 5, 0, who=1
            ),
            lambda: player_pending.advance_script(who=1),
            lambda: player_pending.request_then_instruct(
                constant.Behavior.WAIT, 5, 0, who=1
            ),
        )
        for idx, fn in enumerate(calls):
            with self.subTest(idx=idx):
                with self.assertRaises(ValueError):
                    fn()

    def test_refuses_unknown_slot_and_behavior_variants(self) -> None:
        """验证非法槽位名、非法源石技艺解除、非法H结束、非法无意识反应与非法移动行为均报 ValueError。"""
        for bad in (
            lambda: player_pending.slot_record("player.unknown"),
            lambda: player_pending.clear_slot("player.unknown"),
            lambda: player_pending.request_arts_break(
                constant.Behavior.WAIT, 1, 0
            ),
            lambda: player_pending.has_arts_break(constant.Behavior.WAIT),
            lambda: player_pending.request_h_end(constant.Behavior.WAIT, 0),
            lambda: player_pending.request_unconscious_h_exit(
                1, constant.Behavior.WAIT
            ),
            lambda: player_pending.request_route_leg(
                constant.Behavior.WAIT, 1, 0, OFFICE, OFFICE
            ),
        ):
            with self.assertRaises(ValueError):
                bad()


class PlayerReactionsFlowsTest(FastTestCase):
    """覆盖全部已迁移的玩家 0 待续流程、优先级与开始门消费。"""

    def setUp(self) -> None:
        """创建博士、阿米娅与凯尔希并将交互目标设为阿米娅。"""
        super().setUp()
        self.world.chara(0, "博士", position=START)
        self.world.chara(AMIYA, "阿米娅", position=START)
        self.world.chara(KALTSIT, "凯尔希", position=START)
        aim(0, AMIYA)

    def test_arts_break_single_double_and_priority_over_h_end(self) -> None:
        """验证单解除、双解除按催眠->时停顺序执行，已挂起技艺解除时抑制重复排H结束且优先于已有H_END。"""
        kernel_data.set_needs(0, sanity=num.Num(0), hit=num.from_int(1))
        kernel_data.set_world(modes.set_time_stop, True)
        kernel_data.put(flags.set, AMIYA, is_h=True)
        with mock.patch.object(
            handle_premise, "handle_target_in_hypnosis", return_value=True
        ):
            self.assertTrue(realtime_settle.arts_break_due(core.state()))
            kernel_data.written(realtime_settle.break_arts)
            self.assertFalse(realtime_settle.arts_break_due(core.state()))
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [
                constant.Behavior.HYPNOSIS_CANCEL,
                constant.Behavior.TIME_STOP_OFF,
            ],
        )
        self.assertFalse(events._player_spent(core.state()))
        kernel_data.written(
            handle_instruct.plan_h_end, constant.Behavior.H_HP_0
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [
                constant.Behavior.HYPNOSIS_CANCEL,
                constant.Behavior.TIME_STOP_OFF,
            ],
        )
        kernel_data.written(
            player_pending.request_h_end,
            constant.Behavior.H_HP_0,
            constant.CharacterStatus.STATUS_END_H,
        )
        order = [_action_data(_consume_one())["behavior_id"] for _ in range(3)]
        self.assertEqual(
            order,
            [
                constant.Behavior.HYPNOSIS_CANCEL,
                constant.Behavior.TIME_STOP_OFF,
                constant.Behavior.H_HP_0,
            ],
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_h_end_clears_group_sex_to_h_and_deduplicates(self) -> None:
        """验证群交转普通H在随后触发群交结束时被清理，且重复结束不重入。"""
        kernel_data.set_world(modes.set_group_sex, True)
        kernel_data.put(flags.set, AMIYA, is_h=True)
        kernel_data.put(flags.set, KALTSIT, is_h=True)
        kernel_data.written(handle_npc_ai.commit_group_sex_tired_exit, AMIYA)
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.GROUP_SEX_TO_H],
        )
        kernel_data.written(handle_npc_ai.commit_group_sex_tired_exit, KALTSIT)
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.GROUP_SEX_END],
        )
        self.assertIsNone(
            player_pending.slot_record(player_pending.GROUP_SEX_TO_H)
        )
        self.assertEqual(
            _action_data(_consume_one())["behavior_id"],
            constant.Behavior.GROUP_SEX_END,
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_unconscious_h_exit_two_step_and_angry_one_step(self) -> None:
        """验证无意识H退出带反应时先执行反应再执行结束无意识H，愤怒分支一步直达结束。"""
        with kernel_data.writing():
            player_pending.request_unconscious_h_exit(
                AMIYA, constant.Behavior.HIGH_OBSCENITY_ANUS, interrupt=False
            )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [
                constant.Behavior.HIGH_OBSCENITY_ANUS,
                constant.Behavior.NO_CONSCIOUS_H_END,
            ],
        )
        step1 = _consume_one()
        self.assertEqual(
            (_action_data(step1)["behavior_id"], step1.duration),
            (constant.Behavior.HIGH_OBSCENITY_ANUS, 5),
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.NO_CONSCIOUS_H_END],
        )
        step2 = _consume_one()
        self.assertEqual(
            (_action_data(step2)["behavior_id"], step2.duration),
            (constant.Behavior.NO_CONSCIOUS_H_END, 0),
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

        with kernel_data.writing():
            player_pending.request_unconscious_h_exit(
                AMIYA, None, interrupt=False
            )
        only = _consume_one()
        self.assertEqual(
            (_action_data(only)["behavior_id"], _action_data(only)["target"]),
            (constant.Behavior.NO_CONSCIOUS_H_END, AMIYA),
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])

    def test_wait_until_target_end_continue_h_and_settlement_move(self) -> None:
        """验证等待至对象行动结束、无意识继续H等待与结算移动/回退等待写入 player_pending。"""
        now = game_time.now()
        behave(AMIYA, constant.Behavior.REST, start_time=now, duration=20)
        kernel_data.written(
            settle_default.handle_wait_unitl_traget_action_end,
            0,
            1,
            game_type.CharacterStatusChange(),
            game_time.get_sub_date(5, old_date=now),
        )
        wait_act = _consume_one()
        self.assertEqual(
            (_action_data(wait_act)["behavior_id"], wait_act.duration),
            (constant.Behavior.WAIT, 15),
        )

        with (
            kernel_data.scratch(),
            kernel_data.capture_interrupts() as interrupted,
        ):
            flags.set(AMIYA, unconscious_h=1)
            with mock.patch.object(
                handle_npc_ai_in_h,
                "handle_unconscious_h_response",
                return_value=handle_npc_ai_in_h.UnconsciousHResponse.CONTINUE_H,
            ):
                handle_npc_ai_in_h.recover_from_unconscious_h(0)
            self.assertEqual(
                player_reactions.planned_behaviors(), [constant.Behavior.WAIT]
            )
            self.assertEqual(
                _action_data(player_reactions.action_for())["minutes"], 5
            )
            self.assertIn("0", interrupted)

        with (
            kernel_data.scratch(),
            kernel_data.capture_interrupts() as interrupted,
        ):
            character_move.plan_settlement_move(OFFICE, 4, OFFICE)
            move_act = player_reactions.action_for()
            data = _action_data(move_act)
            self.assertEqual(
                (data["behavior_id"], data["minutes"], data["target"]),
                (constant.Behavior.MOVE, 4, 0),
            )
            self.assertTrue(player_pending.has_route_leg())
            self.assertIn("0", interrupted)

    def test_plan_then_script_ordering_and_start_gate_consumption(self) -> None:
        """验证 _plan_then 写入 player_starters 后续、script 先于 then，以及离线目标过门后槽位已消费。"""
        with kernel_data.writing():
            instruct_plan_service.plan_instruct_common_settle(
                constant.Behavior.H, 0, AMIYA, 5
            )
            handle_instruct._plan_then(
                0,
                {
                    "behavior_id": constant.Behavior.ASK_HIDDEN_SEX,
                    "minutes": 5,
                    "target": AMIYA,
                    "args": {handle_instruct.THEN: constant.Behavior.REST},
                },
            )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [constant.Behavior.H, constant.Behavior.REST],
        )
        first = _consume_one()
        self.assertEqual(
            _action_data(first)["behavior_id"], constant.Behavior.H
        )
        second = _consume_one()
        second_data = _action_data(second)
        self.assertEqual(
            (
                second.action_id,
                second_data["behavior_id"],
                second_data["args"],
            ),
            (
                "gameplay_resolution." + player_starters.KIND,
                constant.Behavior.REST,
                {player_reactions.TARGET_WAIT: True},
            ),
        )

        kernel_data.put(roster.discard, KALTSIT)
        kernel_data.written(
            player_pending.request_wake_by_noise, KALTSIT, interrupt=False
        )
        picked = player_reactions.pick_pending("0")
        assert isinstance(picked, core.Intercept)
        with kernel_data.writing():
            after_consume = player_reactions.consume_pending(picked.value)
            assert isinstance(after_consume, tuple)
            gated = start_gate.gate(after_consume[0])
            assert isinstance(gated, tuple)
        self.assertEqual(
            _action_data(gated[0])["behavior_id"],
            constant.Behavior.SHARE_BLANKLY,
        )
        self.assertEqual(player_reactions.planned_behaviors(), [])


class LegacyPlanQueueSaveCompatTest(FastTestCase):
    """验证 player_pending 编解码往返及 v0/v31/v32 遗留 plan.queue 存档无损升级。"""

    def setUp(self) -> None:
        """准备测试角色并重定向存档目录至临时目录。"""
        super().setUp()
        self.world.chara(0, "博士", position=START)
        self.world.chara(AMIYA, "阿米娅", position=START)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))

    def _write_json_slot(self, slot: str, doc: dict[str, Any]) -> None:
        when = "2026-06-01T08:00:00"
        payload = {**doc, "head": {"game_time": when, "save_time": when}}
        os.makedirs(index.path(slot), exist_ok=True)
        with open(
            index.file(slot, index.SAVE_FILE), "w", encoding="utf-8"
        ) as f:
            json.dump(payload, f, ensure_ascii=False)

    def test_player_pending_round_trips_and_legacy_saves_drop_plan_queue(
        self,
    ) -> None:
        """验证 player_pending 随存档编解码往返，且 v0/v31/v32 含 plan.queue 的存档升级至 v33 后剥离该键。"""
        with kernel_data.writing():
            player_pending.request_arts_break(
                constant.Behavior.HYPNOSIS_CANCEL, 1, AMIYA
            )
            player_pending.request_unconscious_h_exit(
                AMIYA, constant.Behavior.DO_H_FAIL, interrupt=False
            )
        encoded = kernel_state.encode(core.state())
        self.assertEqual(encoded["version"], upgrade.CURRENT)
        self.assertNotIn("plan.queue", encoded["data"])
        decoded = kernel_state.decode(encoded, tagged=True)
        self.assertEqual(
            player_reactions.planned_behaviors(decoded),
            [
                constant.Behavior.HYPNOSIS_CANCEL,
                constant.Behavior.DO_H_FAIL,
                constant.Behavior.NO_CONSCIOUS_H_END,
            ],
        )

        for ver in (31, 32):
            with self.subTest(version=ver):
                doc = json.loads(json.dumps(encoded))
                doc["version"] = ver
                if ver == 31:
                    for entry in doc["characters"].values():
                        for k in ("status", "interrupted_at", "end_settled"):
                            entry["action"].pop(k, None)
                doc["data"]["plan.queue"] = {
                    "0": [["Behavior", {"behavior_id": "wait", "minutes": 5}]]
                }
                slot = f"legacy_v{ver}"
                self._write_json_slot(slot, doc)
                loaded, final_ver = kernel_state.read(slot)
                self.assertEqual(final_ver, upgrade.CURRENT)
                assert loaded is not None
                self.assertNotIn("plan.queue", loaded.data)

        v0_slot = "legacy_v0_plan_queue"
        legacy_save.write_head(v0_slot, {})
        legacy_save.write_state(
            v0_slot,
            {
                "clock": 80,
                "characters": {
                    "0": {
                        "action": {
                            "action_id": "kernel.Idle",
                            "action_data": None,
                            "start": 80,
                            "duration": 0,
                        },
                        "data": {},
                    }
                },
                "data": {"plan.queue": {"0": []}, plan.ROUTE: None},
            },
        )
        v0_loaded, v0_ver = kernel_state.read(v0_slot)
        self.assertEqual(v0_ver, 0)
        assert v0_loaded is not None
        self.assertNotIn("plan.queue", v0_loaded.data)
