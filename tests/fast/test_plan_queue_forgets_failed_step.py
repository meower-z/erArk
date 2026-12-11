"""
单步失败后 World 回滚打断与 current_action 的测试
===============================================
本测试在极简内核环境中加载玩具动作插件。正常步骤发出的 core.interrupt 会在该步生效。
单步抛出异常时，Journal 回滚会撤销该打断且 current_action 归零。后续正常步骤不会套用该打断。
"""

from immutables import Map

from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy


class ForgetOnFailureTest(KernelTestCase):
    """验证正常步骤提交打断，以及失败步骤回滚打断与 current_action 状态。"""

    def setUp(self) -> None:
        """
        搭建含博士（"0"）与干员（"1"）的内核状态，加载玩具动作插件。
        toy 为角色 "0" 提供 2 分钟的 Fragile 行动，按标志位决定是否发出打断或抛出 ValueError。
        """
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        self.broken = False
        self.interrupting = False
        toy = Toy()

        @toy.action("Fragile")
        def fragile(act: core.Action) -> core.Effects:
            if self.interrupting:
                core.interrupt("1")
            if self.broken:
                raise ValueError("broken start")
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(fragile, who, 2))

        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, 0, end)
                )
                for who, end in (("0", 0), ("1", 100))
            }
        )
        core.load((toy.module,))
        core.reset_state(core.GameState(0, characters))

    def test_good_step_applies_its_interrupt(self) -> None:
        """对照用例：正常步骤发出对干员 1 的打断时，该步结束后角色 "1" 处于 INTERRUPTED 状态。"""
        self.interrupting = True
        core.step()
        self.assertEqual(
            core.world().action("1").status, core.ActionStatus.INTERRUPTED
        )

    def test_failed_step_drops_its_interrupt(self) -> None:
        """
        失败步骤发出打断并抛出 ValueError 后，断言角色 "1" 行动仍为 IN_PROGRESS 且 current_action 为 None。
        随后运行不打断的正常步骤，断言不会套用任何打断。
        """
        self.broken = self.interrupting = True
        with self.assertRaises(ValueError):
            core.step()
        self.assertEqual(
            core.world().action("1").status, core.ActionStatus.IN_PROGRESS
        )
        self.assertIsNone(core.current_action())
        self.broken = self.interrupting = False
        core.step()
        self.assertEqual(
            core.world().action("1").status, core.ActionStatus.IN_PROGRESS
        )
