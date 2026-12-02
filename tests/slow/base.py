# -*- coding: UTF-8 -*-
"""
慢速层测试的基类
================
每个测试由 pytest --forked 放进自己的新进程。setUp 在其中完整启动游戏（FullWorld）并开新游戏，
测试再用玩家指令（instruct）与走路（walk）推进：每次都是 world.act 里玩家的一次选择，
游戏随之推进到玩家下一次要选行动；打开面板的指令只换面板，由 show_panel 显示。
不开新游戏、只是太慢放不进快速层的测试继承 ChildProcessTestCase 或 SmallWorldTestCase。
"""

import contextlib
import importlib
import io
import os
import signal
from typing import TYPE_CHECKING
import unittest

from tests import kernel_data
from tests.slow import remove_parent_guard
from tests.world import ROOT, FullWorld
from tests.kernel_project import identity

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType
    from typing import NoReturn

TIME_LIMIT = 300
""" 每个测试（含启动与开局）的默认时限，秒；测试类可用 time_limit 另设 """


class SlowTestTimeout(AssertionError):
    """测试超过时限仍未结束"""


class SlowTestCase(unittest.TestCase):
    """慢速层测试的基类：self.world 为刚开新游戏的 FullWorld"""

    time_limit = TIME_LIMIT
    """ 这个类的每个测试的时限，秒 """
    first_bonus: tuple[str, ...] = ()
    """ 开新游戏时选的初期奖励按钮，见 FullWorld.new_game """

    def setUp(self) -> None:
        """
        设好时限，启动游戏并开新游戏
        Keyword arguments:
        无
        Return arguments:
        无
        """
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        remove_parent_guard()
        self.world = FullWorld.load()
        self.world.new_game(self.first_bonus)

    def _time_up(self, signum: int, frame: "FrameType | None") -> "NoReturn":
        """
        SIGALRM 的处理函数：抛 SlowTestTimeout，测试以失败结束而不是卡住整批
        Keyword arguments:
        signum -- 信号编号
        frame -- 当前栈帧
        Return arguments:
        无
        """
        raise SlowTestTimeout(f"测试超过 {self.time_limit} 秒")

    def tearDown(self) -> None:
        """
        取消时限
        Keyword arguments:
        无
        Return arguments:
        无
        """
        signal.alarm(0)

    def subTest(self, msg: object = None, **params: object) -> "NoReturn":
        """
        慢速层不用子测试，调用即抛 TypeError：pytest-forked 只把测试本身的报告带回父进程，子测试的失败会丢失
        Keyword arguments:
        msg -- 不使用
        params -- 不使用
        Return arguments:
        无
        """
        raise TypeError(
            "慢速层不用 subTest（--forked 下子测试的失败不会报告）：在断言的 msg 里写明是哪一组"
        )

    def npc(self, name: str) -> int:
        """
        按名字找本局已有的干员
        Keyword arguments:
        name -- 干员名字
        Return arguments:
        int -- 角色id
        """
        from Script.Modules.domains import roster

        found = [
            cid for cid in roster.active() if identity.of(cid).name == name
        ]
        self.assertEqual(len(found), 1, f"本局应有一名「{name}」")
        return found[0]

    def instruct(self, instruct_id: str) -> None:
        """
        模拟玩家在主界面执行指令：先确认前提均成立（主界面才会列出），再交给 see_instruct_panel.dispatch_instruct。
        Keyword arguments:
        instruct_id -- 指令id（constant.Instruct 中的值）
        Return arguments:
        无
        """
        from Script.Core import constant
        from Script.Design import handle_premise
        from Script.UI.Panel import see_instruct_panel
        from tests import world

        def pick() -> None:
            """玩家这一次选行动：确认指令出现在主界面，再点下它"""
            failed = [
                premise
                for premise in constant.instruct_premise_data.get(
                    instruct_id, ()
                )
                if not handle_premise.handle_premise(premise, 0)
            ]
            self.assertEqual(
                failed, [], f"指令 {instruct_id} 此刻不会出现在主界面"
            )
            see_instruct_panel.dispatch_instruct(instruct_id)

        world.act(pick)

    def show_panel(self) -> None:
        """
        显示指令打开的面板（如「干员位置一览」），与游戏主流程 start_flow.start_frame 每一轮做的相同；
        面板里的选择由 self.world.player 安排
        Keyword arguments:
        无
        Return arguments:
        无
        """
        from Script.UI.Moudle import view
        from Script.Core import constant
        from tests import world

        def pick() -> None:
            """玩家这一次选行动：显示此刻的面板"""
            constant.panel_data[view.now_panel_id]()

        world.act(pick)

    def wait_until(self, done: "Callable[[], bool]", minutes: int) -> bool:
        """
        反复用「等待五分钟」指令推进时间，直到 done() 为真或已等满 minutes 分钟
        Keyword arguments:
        done -- 无参数、返回 bool 的函数
        minutes -- 最多等待的分钟数
        Return arguments:
        bool -- done() 最后的结果
        """
        from Script.Core import constant

        for _ in range(minutes // 5):
            if done():
                return True
            self.instruct(constant.Instruct.WAIT)
        return done()

    def walk(self, path: list) -> None:
        """
        像玩家在地图上点选目的地一样让博士走过去：一次选择，余下各段由计划队列接着走完
        Keyword arguments:
        path -- 目标场景路径列表
        Return arguments:
        无
        """
        from Script.UI.Panel import see_map_panel
        from tests import world

        self.world.scene(path)
        world.act(lambda: see_map_panel.pick_route(list(path)))


class ChildProcessTestCase(SlowTestCase):
    """在子进程里载入游戏的测试：本进程只设时限并增量构建 data/ 下的生成物，不开新游戏"""

    builds_config = True
    """ 是否增量构建 data/ 下的生成物；子进程不读游戏配置的测试设为 False """

    def setUp(self) -> None:
        """
        设好时限；builds_config 为真时增量构建 data/ 下的生成物：子进程载入游戏配置时读取它们，未构建的检出里还没有
        Keyword arguments:
        无
        Return arguments:
        无
        """
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        if not self.builds_config:
            return
        os.chdir(ROOT)
        with contextlib.redirect_stdout(io.StringIO()):
            importlib.import_module("auto_build_config")


class SmallWorldTestCase(ChildProcessTestCase):
    """
    在小世界（MinimalWorld）上运行的测试：世界与复原同快速层的 FastTestCase，只是用时太长
    self.small_world 为刚复原的小世界（慢速层的 self.world 是 FullWorld）
    """

    def setUp(self) -> None:
        """
        设好时限，载入小世界并复原
        Keyword arguments:
        无
        Return arguments:
        无
        """
        super().setUp()
        remove_parent_guard()
        from tests.world import MinimalWorld

        self.small_world = MinimalWorld.load()
        self.reset_world()

    def reset_world(self) -> None:
        """
        复原小世界并给每种配置资源记下库存 0，同 FastTestCase.setUp
        Keyword arguments:
        无
        Return arguments:
        无
        """
        from Script.Modules.domains import warehouse

        self.small_world.reset()
        kernel_data.written(warehouse.start, {})
