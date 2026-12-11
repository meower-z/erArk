"""
后端阅读停顿的协议测试
======================
在协议端口运行无界面短局，验证行动结算与跨日结算不发出协议层 Pause 请求。
源码里的停顿写法由静态层的 tests/static/test_backend_pause_guard.py 检查。
"""

import importlib.util
from functools import partial
from unittest import mock

from Script.Core import constant, io_init
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.gameplay_resolution import new_game_service, time_hooks
from Script.Protocol import (
    Pause,
    RenderChunk,
    ScriptedUiPort,
    StoryPacket,
    SummaryPacket,
    TextOp,
    UiRequest,
    UiResponse,
    default_first_option,
)
from Script.Settle import all_effects, past_day_settle
from Script.System.Instruct_System import handle_instruct
from Script.UI.Moudle import draw, view
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.world import act, set_clock

EFFECTS = all_effects
""" 保留 Script.Settle.all_effects 模块引用，使导入时注册行动结算所需的效果处理函数 """
TURNS = (
    constant.Instruct.CHAT,
    constant.Instruct.STROKE,
    constant.Instruct.WAIT,
)
""" 跨日结算前依次执行的指令常量序列 """


class SettlementPauseContractTest(FastTestCase):
    """在协议端口运行无界面短局，验证行动与跨日结算不发出 Pause 请求且测试能捕获停顿。"""

    def setUp(self) -> None:
        """
        以 draw 模块真实实现的 draw 方法替换测试世界桩方法，并安装记录请求与事件的 ScriptedUiPort。
        随后固定当前面板为 constant.Panel.IN_SCENE，创建 0 号玩家角色与 1 号干员并初始化新局状态，
        再将交互目标指向 1 号角色。
        """
        super().setUp()
        spec = importlib.util.find_spec(draw.__name__)
        assert spec is not None and spec.loader is not None
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        for name, cls in vars(draw).items():
            real = getattr(getattr(live, name, None), "draw", None)
            if isinstance(cls, type) and real is not None:
                self.enterContext(mock.patch.object(cls, "draw", real))
        self.requests: list[UiRequest] = []
        self.events: list[object] = []
        answer = default_first_option()

        def respond(request: UiRequest) -> UiResponse:
            """记录协议端口收到的请求对象，并交给默认首选项应答器返回响应。"""
            self.requests.append(request)
            return answer(request)

        io_init.configure(ScriptedUiPort(respond, listener=self.events.append))
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.IN_SCENE)
        )
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.writing():
            new_game_service.first_bonus_and_setting_updata()
            new_game_service.game_start()
        aim(0, 1)

    def play(self) -> int:
        """
        依次执行 TURNS 中的指令，将时钟调至当日 23:30 后执行 constant.Instruct.WAIT_1_HOUR 触发跨日结算，
        再在新一天执行一次 constant.Instruct.CHAT。
        Return arguments:
        int -- 跨日结算前的游戏日序号
        """
        for instruct_id in TURNS:
            act(partial(handle_instruct.handle_instruct, instruct_id))
        today = game_time.day(core.world().clock)
        set_clock(game_time.at((today + 1) * game_time.MINUTES_PER_DAY - 30))
        act(
            partial(
                handle_instruct.handle_instruct, constant.Instruct.WAIT_1_HOUR
            )
        )
        act(partial(handle_instruct.handle_instruct, constant.Instruct.CHAT))
        return today

    def pauses(self) -> list[UiRequest]:
        """从已记录的协议请求中筛出全部 Pause 实例。"""
        return [
            request for request in self.requests if isinstance(request, Pause)
        ]

    def texts(self) -> list[str]:
        """从已记录的 RenderChunk、StoryPacket 与 SummaryPacket 事件中提取全部非空白 TextOp 文本。"""
        return [
            op.text
            for event in self.events
            if isinstance(event, (RenderChunk, StoryPacket, SummaryPacket))
            for op in event.ops
            if isinstance(op, TextOp) and op.text.strip()
        ]

    def test_settlement_asks_for_no_pause(self) -> None:
        """断言五回合含跨日结算的短局结束后，已结算日加一、面板仍在场景页、输出非空且无 Pause 请求。"""
        today = self.play()
        self.assertEqual(
            core.world().global_data()[time_hooks.SETTLED_DAY], today + 1
        )
        self.assertEqual(view.now_panel_id, constant.Panel.IN_SCENE)
        self.assertTrue(self.texts())
        self.assertEqual(self.pauses(), [])

    def test_contract_sees_a_settlement_pause(self) -> None:
        """验证跨日结算中注入一次 draw.WaitDraw 后，协议端口恰好记录到一条 Pause 请求与对应文本。"""
        real = past_day_settle.update_new_day

        def pausing() -> None:
            """先执行真实的每日结算，再绘制一条文本为 "new day" 的 draw.WaitDraw。"""
            real()
            hold = draw.WaitDraw()
            hold.text = "new day"
            hold.draw()

        with mock.patch.object(past_day_settle, "update_new_day", pausing):
            self.play()
        self.assertEqual(len(self.pauses()), 1)
        self.assertIn("new day", self.texts())
