# -*- coding: UTF-8 -*-
"""
换态失败时内核状态保持不变
==========================
新周目后端 build 运行（计数并把玩家改名）后，后续步骤或输出钩子抛错：
异常向外传播，core.state() 仍是换态前的状态。
"""

from unittest import mock

from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.gameplay_resolution import actions
from Script.Modules.gameplay_resolution import new_round_inherit_service
from Script.Modules.save_load import kernel_state, settings
from tests.fast.base import FastTestCase
from Script.Modules.domains import identity


class FailedResetTest(FastTestCase):
    """新周目换入中途出错"""

    def setUp(self) -> None:
        """建出玩家，用计数并可改名的替身替换新周目后端 build，加载内核模块"""
        super().setUp()
        self.world.chara(0, "博士")
        self.setups = 0

        def build(inherit: object) -> None:
            self.setups += 1
            identity.put(identity.Identity(0, name="新周目"))

        self.enterContext(
            mock.patch.object(new_round_inherit_service, "build", build)
        )
        core.load(load_order.LOAD_ORDER)

    def check_failed(self) -> None:
        """新周目在 build 运行后抛错，验证异常传播且内核状态与玩家姓名保持换态前的状态"""
        before = core.world().snapshot_with_index()
        with self.assertRaises(RuntimeError):
            kernel_state.new_round({})
        self.assertEqual(core.world().snapshot_with_index(), before)
        self.assertEqual(self.setups, 1)
        self.assertEqual(identity.of(0).name, "博士")

    def test_failed_step(self) -> None:
        """setup 之后的投影步骤抛错"""
        broken = mock.Mock(side_effect=RuntimeError("project"))
        with mock.patch.object(actions, "project_world", broken):
            self.check_failed()

    def test_failed_output_hook(self) -> None:
        """步骤都跑完之后，一个输出钩子出错"""
        broken = mock.Mock(side_effect=RuntimeError("reinstall"))
        with mock.patch.object(settings, "install", broken):
            self.check_failed()
