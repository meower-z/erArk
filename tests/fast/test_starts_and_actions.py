"""
行动起止登记（starts.starter）与附加收尾钩子测试
================================================
验证 starts.starter 的 after_end 附加收尾机制及 move_leg 的结束钩子行为：
1. 未传入 after_end 时，直接将 actions.wrap_up 登记为结束函数，无额外包装。
2. 传入 after_end 时，结束函数严格先执行 actions.wrap_up，再调用 after_end(who, act)，
   且 actions.wrap_up 抛异常时不会执行 after_end。
3. move_leg 经 starts.starter 登记附加收尾，在 actions.wrap_up 完成前保持 move_final_target，
   收尾完成后将其清空以便下次重新寻路。
"""

import importlib
from unittest import mock

from Script.Core import constant
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import (
    actions,
    intent,
    npc_starters,
    starts,
)
from tests import kernel_data
from tests.fast.base import FastTestCase

AMIYA = 1
""" 测试干员的角色 id。 """
ROOM_A = ["中枢", "博士房间"]
""" 最终目的地房间路径。 """
ROOM_B = ["中枢", "博士办公室"]
""" 干员初始房间路径。 """
CORRIDOR = ["中枢", "走廊"]
""" 中转走廊路径。 """


class StartsAfterEndTest(FastTestCase):
    """验证 starts.starter 的 after_end 钩子与 move_leg 结束收尾。"""

    def setUp(self) -> None:
        """创建玩家与一名干员，并初始化中枢房间与走廊场景。"""
        super().setUp()
        for path in (ROOM_A, ROOM_B, CORRIDOR):
            self.world.scene(path)
        self.world.chara(0, "博士")
        self.world.chara(AMIYA, "阿米娅")
        self.world.move(0, ROOM_A)
        self.world.move(AMIYA, ROOM_B)

    def _register_temp_starter(
        self, kind: str, *, after_end: starts.EndHook | None = None
    ) -> str:
        """
        在测试期间临时登记一个行动种类，并在清理阶段从内核注册表移除。
        Keyword arguments:
        kind -- 临时行动种类后缀名
        after_end -- 可选的附加收尾钩子
        Return arguments:
        str -- 完整 action_id
        """
        action_id = intent.KIND_PREFIX + kind
        end_name = f"{action_id}.end"

        @starts.starter(kind, after_end=after_end)
        def _temp_start(who: int, chosen: intent.Intent) -> None:
            """临时行动开始函数，无额外逻辑。"""

        def _cleanup() -> None:
            """移除测试期间写入内核注册表的临时行动及结束函数。"""
            core._bodies.pop(action_id, None)
            core._bodies.pop(end_name, None)
            core._hook_only.discard(action_id)
            core._hook_only.discard(end_name)
            core._actions.discard(action_id)
            core._ends.discard(action_id)
            core._context.scheduler.invalidate()
            core._context.triggers.invalidate()

        self.addCleanup(_cleanup)
        return action_id

    def test_starter_without_after_end_registers_wrap_up_directly(self) -> None:
        """未传入 after_end 时直接将 actions.wrap_up 登记为结束函数。"""
        action_id = self._register_temp_starter("test_plain_end")
        self.assertIs(core._bodies[f"{action_id}.end"], actions.wrap_up)

    def test_starter_after_end_runs_strictly_after_wrap_up(self) -> None:
        """传入 after_end 时先跑 actions.wrap_up 再跑 after_end，wrap_up 失败时不触发。"""
        events: list[object] = []

        def record_after_end(who: int, act: core.Action) -> None:
            """记录附加收尾钩子的入参。"""
            events.append(("after_end", who, act))

        kind = "test_custom_after_end"
        self._register_temp_starter(kind, after_end=record_after_end)
        act = intent.behavior_action(
            AMIYA,
            intent.Intent(behavior_id=constant.Behavior.WAIT, minutes=5),
            kind=kind,
        )

        real_wrap_up = actions.wrap_up

        def tracked_wrap_up(ending: core.Action) -> core.Effects:
            """先执行真实 wrap_up 再记录，确保可验证严格先后顺序。"""
            result = real_wrap_up(ending)
            events.append(("wrap_up", int(ending.who), ending))
            return result

        with mock.patch.object(actions, "wrap_up", side_effect=tracked_wrap_up):
            with kernel_data.writing():
                core._loop_calls(core.start_action, act)
                core._loop_calls(core.end_action, act)

        self.assertEqual(
            events,
            [("wrap_up", AMIYA, act), ("after_end", AMIYA, act)],
        )

        events.clear()
        with mock.patch.object(
            actions, "wrap_up", side_effect=RuntimeError("boom")
        ):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with kernel_data.writing():
                    core._loop_calls(core.end_action, act)
        self.assertEqual(events, [])

    def test_move_leg_clears_move_final_target_via_starter_after_end(
        self,
    ) -> None:
        """move_leg 经 starts.starter 附加收尾，在 wrap_up 之后清空 move_final_target。"""
        importlib.import_module("Script.Settle.default")
        self.assertTrue(callable(npc_starters.move_leg))
        end_handler = core._bodies[f"{intent.KIND_PREFIX}move_leg.end"]
        self.assertIsNot(end_handler, actions.wrap_up)

        act = intent.behavior_action(
            AMIYA,
            intent.Intent(
                behavior_id=constant.Behavior.MOVE,
                minutes=5,
                state=constant.CharacterStatus.STATUS_MOVE,
                move={"to": list(ROOM_A), "show": False},
            ),
            kind="move_leg",
        )
        self.assertTrue(core.has_end(act))

        with kernel_data.writing():
            core._loop_calls(core.start_action, act)
        self.assertEqual(activity.position(AMIYA), CORRIDOR)
        self.assertEqual(activity.behavior(AMIYA).move_final_target, ROOM_A)

        observed_in_wrap_up: list[list[str]] = []
        real_wrap_up = actions.wrap_up

        def spy_wrap_up(ending: core.Action) -> core.Effects:
            """运行真实 wrap_up 并记录其返回时刻的 move_final_target。"""
            result = real_wrap_up(ending)
            observed_in_wrap_up.append(
                list(activity.behavior(int(ending.who)).move_final_target)
            )
            return result

        with mock.patch.object(actions, "wrap_up", side_effect=spy_wrap_up):
            with kernel_data.writing():
                core._loop_calls(core.end_action, act)

        self.assertEqual(observed_in_wrap_up, [ROOM_A])
        self.assertEqual(activity.behavior(AMIYA).move_final_target, [])
