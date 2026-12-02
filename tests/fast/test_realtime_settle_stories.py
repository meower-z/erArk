"""
实时结算纯提示剧情包测试
========================
RealtimeStoryTest 验证 realtime_settle 把酒店自动退房、性技实操课提醒与理智耗尽中断源石技艺
作为纯提示剧情包发出，提示片段保留原有样式与折行设置，且不发出数值包与旧提示。
"""

import datetime
from collections.abc import Callable
from unittest import mock

from Script.Core import get_text
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import action_info, entertainment, identity
from Script.Modules.gameplay_resolution import working
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.Settle import realtime_settle
from Script.System.Education_System import sex_class_handle
from tests.fast.base import FastTestCase


class RealtimeStoryTest(FastTestCase):
    """验证 realtime_settle 发出纯提示剧情包的单元测试。"""

    def setUp(self) -> None:
        """创建玩家与测试干员并打开工作集上下文。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "测试干员")
        self.enterContext(working.based_on(core.state()))

    def expect(self, run: Callable[[], object], notices: list[Text]) -> None:
        """
        执行 run，断言每个片段各成一个纯提示剧情包按序发出，且没有数值包与旧提示。
        Keyword arguments:
        run -- Callable[[], object]，触发提示的无参可调用对象
        notices -- list[Text]，预期按序发出的提示片段
        Return arguments:
        None -- 无返回值
        """
        run()
        self.assertEqual(
            self.world.stories, [StoryPayload(notice=(n,)) for n in notices]
        )
        self.assertEqual(self.world.summaries, [])
        self.assertEqual(self.world.notice_texts, [])

    def test_hotel_checkout_notice(self) -> None:
        """验证标间退房时间已过 1 小时时 judge_pl_real_time_data 发出不折行的自动退房提示并退房。"""
        entertainment.set_hotel_room(1)
        action_info.set(
            0, "check_out_time", game_time.now() - datetime.timedelta(hours=1)
        )
        text = get_text._("\n您入住的{0}到退房时间了，已自动退房\n").format(
            get_text._("标间")
        )
        self.expect(realtime_settle.judge_pl_real_time_data, [Text(text)])
        self.assertEqual(entertainment.hotel_room(), 0)

    def test_sex_class_reminders(self) -> None:
        """验证两条课程提醒各成一个按文本宽度折行的纯提示剧情包按序发出。"""
        texts = ["提醒一\n", "提醒二\n"]
        self.enterContext(
            mock.patch.object(
                sex_class_handle, "check_and_send_notify", return_value=texts
            )
        )
        now = game_time.now()
        self.expect(
            lambda: realtime_settle.settle_sex_class_notify(
                identity.of(0), "", now, now - datetime.timedelta(minutes=5)
            ),
            [Text(text, use_text_width=True) for text in texts],
        )

    def test_sanity_out_breaks_arts(self) -> None:
        """验证 break_arts 发出一个 red 样式、按文本宽度折行的源石技艺中断提示。"""
        text = get_text._("\n理智值不足，开启的源石技艺已全部中断\n")
        self.expect(
            realtime_settle.break_arts,
            [Text(text, style="red", use_text_width=True)],
        )
