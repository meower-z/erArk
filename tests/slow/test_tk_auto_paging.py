# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下前端自动分页行为测试
==================================
载入游戏后，复用 tests.tk_paging 在真实 Tk 窗口与 ThreadedUiPort 上驱动会话。
十六项用例覆盖超页停顿、超长单行与缩放多屏推进、清屏等待、末尾无换行超高图片继续后分页、
零尺寸回退、附着回放、满队退出与结束返回、关窗取消、接管关闭以及中英韩三语继续提示。
是否有可用显示由 setUp 中的临时 Tk 窗口判断。没有可用显示时跳过测试。
"""

import signal
import tkinter

from tests import tk_paging, tk_viewport
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_session import Key
from tests.world import FullWorld


class TkAutoPagingTest(SlowTestCase):
    """在真实 Tk 窗口与 ThreadedUiPort 上验证前端自动分页与停顿交互的测试类。"""

    def setUp(self) -> None:
        """
        设好时限并载入游戏，并用临时 Tk 窗口确认存在可用显示，否则跳过测试
        Keyword arguments:
        无
        Return arguments:
        无
        """
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        remove_parent_guard()
        self.world = FullWorld.load()
        try:
            tkinter.Tk().destroy()
        except tkinter.TclError as error:
            self.skipTest(f"没有可用的显示，无法创建 Tk 窗口：{error}")

    def assert_scenario(self, name: str, keys: list[Key]) -> None:
        """
        运行指定名称的自动分页场景，并断言返回的 (状态, 输入) 键集合与预期一致且无失败项
        Keyword arguments:
        name -- tests.tk_paging.SCENARIOS 或 tests.tk_paging_screens.SCREENS 中登记的场景名称
        keys -- 预期覆盖的 (状态, 输入) 检查键列表
        Return arguments:
        无
        """
        results = tk_paging.run(name)
        self.assertEqual(sorted(results), sorted(keys))
        self.assertEqual(tk_viewport.failures(results), [])

    def test_overflow_holds_a_page_and_continue_releases_it(self) -> None:
        """验证输出超页时停顿、排队后续请求与清屏，继续或跳过后按序推进，且测量期间不抖动滚动条。"""
        self.assert_scenario(
            "paging",
            [
                ("awaiting/follow", "answer"),
                ("flowing/browsing", "clear"),
                ("flowing/browsing", "overflow output"),
                ("flowing/follow", "overflow output"),
                ("hold/browsing", "continue"),
                ("hold/browsing", "output"),
                ("hold/browsing", "player skip"),
                ("hold/browsing", "scroll back"),
                ("hold/follow", "answer"),
                ("hold/follow", "clear"),
                ("hold/follow", "continue"),
                ("hold/follow", "request"),
                ("hold/follow", "scroll away"),
            ],
        )

    def test_oversized_output_holds_from_the_page_top(self) -> None:
        """验证超长单行先停在既有未读页，继续后按页首对齐停顿并逐屏翻完再恢复流式。"""
        self.assert_scenario(
            "oversized",
            [
                ("flowing/follow", "oversized output"),
                ("hold/follow", "continue"),
                ("hold/follow", "oversized output"),
            ],
        )

    def test_shrink_and_narrow_hold_and_growth_releases(self) -> None:
        """验证窗口变矮或变窄触发页首对齐停顿并收回待答选项，放大至可容纳后自动恢复流式或重新就绪。"""
        self.assert_scenario(
            "resize",
            [
                ("awaiting/follow", "answer"),
                ("awaiting/follow", "shrink"),
                ("flowing/follow", "narrow"),
                ("flowing/follow", "shrink"),
                ("hold/follow", "grow"),
            ],
        )

    def test_shrink_walks_a_multi_screen_page_one_screen_at_a_time(
        self,
    ) -> None:
        """验证窗口缩矮致未读页跨多屏时，每次继续推进一屏并完整展示各行，读完后就绪并应答选项。"""
        self.assert_scenario(
            "screens",
            [
                ("awaiting/follow", "answer"),
                ("awaiting/follow", "shrink"),
                ("hold/follow", "continue"),
            ],
        )

    def test_screen_clear_waits_for_the_last_page(self) -> None:
        """验证存在未读页时清屏先停顿以完整展示末页，继续后再换入新屏，开启跳过时则立即清屏。"""
        self.assert_scenario(
            "clear",
            [
                ("flowing/follow", "clear with skip"),
                ("hold/follow", "clear"),
                ("hold/follow", "continue"),
            ],
        )

    def test_continue_past_a_tall_final_image_keeps_paging(self) -> None:
        """验证末尾无换行超高图片触发分页停顿、继续后恢复流式，且未经清屏时后续长输出仍正常触发分页停顿。"""
        self.assert_scenario(
            "image",
            [
                ("flowing/follow", "output after image"),
                ("hold/follow", "image without newline"),
            ],
        )

    def test_zero_size_commits_and_valid_size_refits(self) -> None:
        """验证阅读区尺寸无效时直接提交输出并允许应答，恢复有效尺寸后重检超页并停顿在页首。"""
        self.assert_scenario(
            "fallback",
            [
                ("awaiting/follow", "answer"),
                ("awaiting/follow", "valid size"),
                ("awaiting/follow", "zero size"),
                ("flowing/follow", "output in fallback"),
                ("flowing/follow", "zero size"),
                ("hold/follow", "continue"),
            ],
        )

    def test_attach_replays_confirmed_history(self) -> None:
        """验证附着已有历史与挂起选项的会话时直接回放为已读并立即就绪选项，不触发分页停顿。"""
        self.assert_scenario(
            "attach",
            [
                ("awaiting/follow", "answer"),
                ("flowing/follow", "attach replay"),
            ],
        )

    def test_exit_with_a_full_queue_closes_at_once(self) -> None:
        """验证分页停顿且内部队列已满时端口关闭会话会立即销毁窗口、丢弃排队输出并进入 closed。"""
        self.assert_scenario("close-exit", [("hold/follow", "exit")])

    def test_finish_with_a_full_queue_returns_and_closes(self) -> None:
        """验证分页停顿且队列已满时后端调用 finish 会正常返回，同时窗口立即关闭并丢弃排队内容。"""
        self.assert_scenario("close-finish", [("hold/follow", "finish")])

    def test_window_close_while_holding_cancels(self) -> None:
        """验证分页停顿且队列已满时点击关闭窗口会提交取消应答、销毁窗口并使后端收到取消异常。"""
        self.assert_scenario("close-window", [("hold/follow", "exit")])

    def test_takeover_while_holding_closes(self) -> None:
        """验证分页停顿且队列已满时另一控制器接管会话会使旧窗口立即关闭并丢弃排队内容，不发取消应答。"""
        self.assert_scenario("close-takeover", [("hold/follow", "takeover")])

    def test_takeover_while_awaiting_closes(self) -> None:
        """验证等待选项就绪时另一控制器接管会话会使旧窗口立即关闭且不发取消应答。"""
        self.assert_scenario(
            "close-awaiting", [("awaiting/follow", "takeover")]
        )

    def test_cue_in_chinese(self) -> None:
        """验证中文配置下窄窗浏览态分页停顿时，继续提示显示 "▼继续"、完整可见且点击仅回跟随。"""
        self.assert_scenario(
            "cue-zh_CN",
            [("hold/browsing", "continue"), ("hold/browsing", "cue")],
        )

    def test_cue_in_english(self) -> None:
        """验证英文配置下窄窗浏览态分页停顿时，继续提示显示 "▼Continue"、完整可见且点击仅回跟随。"""
        self.assert_scenario(
            "cue-en_US",
            [("hold/browsing", "continue"), ("hold/browsing", "cue")],
        )

    def test_cue_in_korean(self) -> None:
        """验证韩文配置下窄窗浏览态分页停顿时，继续提示显示 "▼계속"、完整可见且点击仅回跟随。"""
        self.assert_scenario(
            "cue-ko_KR",
            [("hold/browsing", "continue"), ("hold/browsing", "cue")],
        )
