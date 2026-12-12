from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, game


class EffectBatchTest(KernelTestCase):
    def test_rejected_idle_batch_leaves_no_writes_to_flush(self) -> None:
        """无参数，验证空闲时被拒的效果不会改变实时数据或下次读取的状态，无返回值。"""
        self.start(game(0, {"a": 5}, {"a": {"score": 8}}))
        world = core.world()
        world.set_table(None, "count", 1)
        before = core.state()

        with self.assertRaises(RuntimeError):
            core._apply_effects(
                (
                    core.RemoveCharacter("a"),
                    core.AddCharacter("b"),
                    core.StateChange(None, "count", 1, 2),
                    core.StateChange(None, "count", 1, 3),
                ),
                "direct",
            )

        self.assertEqual(core.state(), before)
        self.assertEqual(world.to_game_state(), before)
        core._apply_effects(
            (
                core.StateChange(None, "count", 1, 2),
                core.StateChange(None, "count", 2, 3),
            ),
            "direct",
        )
        self.assertEqual(world.get_table(None, "count"), 3)
