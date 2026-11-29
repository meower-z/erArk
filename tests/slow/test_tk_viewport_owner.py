# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下前端视口模式行为测试
==================================
载入游戏后，复用 tests.tk_viewport 在真实 Tk 窗口与 ThreadedUiPort 上驱动会话。
十项用例覆盖流式输出、等待请求、浏览态退出、旧行裁剪、窄窗布局、回底聚焦及三语回底标签。
是否有可用显示由 setUp 中的临时 Tk 窗口判断。没有可用显示时跳过测试。
"""

import signal
import tkinter

from tests import tk_viewport
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_session import Key
from tests.world import FullWorld


class TkViewportOwnerTest(SlowTestCase):
    """在真实 Tk 窗口与 ThreadedUiPort 上验证前端视口模式与浏览态交互的测试类。"""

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
        运行指定名称的视口场景，并断言返回的 (状态, 输入) 键集合与预期一致且无失败项
        Keyword arguments:
        name -- tests.tk_viewport.SCENARIOS 中登记的场景名称
        keys -- 预期覆盖的 (状态, 输入) 检查键列表
        Return arguments:
        无
        """
        results = tk_viewport.run(name)
        self.assertEqual(sorted(results), sorted(keys))
        self.assertEqual(tk_viewport.failures(results), [])

    def test_flowing_view_follows_until_player_scrolls(self) -> None:
        """验证流式输出默认跟随底部，玩家滚动后保持浏览位置并在回底、应答、右键跳过或清屏后恢复跟随。"""
        browsing = ["output", "scroll away", "scroll back", "continue", "clear"]
        browsing += ["request", "answer", "player skip", "skip on", "skip off"]
        follow = ["output", "measure", "scroll away", "scroll back"]
        self.assert_scenario(
            "flowing",
            [("flowing/follow", name) for name in follow]
            + [("flowing/browsing", name) for name in browsing]
            + [("awaiting/browsing", "answer")],
        )

    def test_awaiting_view_and_confirmations(self) -> None:
        """验证等待请求期间的滚动、翻页与浏览态拦截，以及确认应答和右键跳过后的回底行为。"""
        browsing = [
            "scroll away",
            "scroll back",
            "continue",
            "answer",
            "player skip",
        ]
        self.assert_scenario(
            "awaiting",
            [
                ("awaiting/follow", name)
                for name in ("scroll away", "scroll back", "continue", "answer")
            ]
            + [("awaiting/browsing", name) for name in browsing],
        )

    def test_exit_while_browsing_flowing(self) -> None:
        """验证流式输出浏览期间由端口结束会话时，窗口关闭且注意力投影按版本加一进入 closed。"""
        self.assert_scenario(
            "exit-flowing-port", [("flowing/browsing", "exit")]
        )

    def test_window_close_while_browsing_awaiting(self) -> None:
        """验证等待选项浏览期间点击窗口关闭时，取消挂起请求且注意力投影按版本加一进入 closed。"""
        self.assert_scenario(
            "exit-awaiting-window", [("awaiting/browsing", "exit")]
        )

    def test_scrollback_kept_while_browsing(self) -> None:
        """验证中键拖动浏览时先保留旧行、回底立即裁剪，及超限后先删视口上方旧行再按硬上限收拢。"""
        self.assert_scenario(
            "scrollback",
            [
                ("flowing/follow", "scroll away"),
                ("flowing/browsing", "output"),
                ("flowing/browsing", "scroll back"),
            ],
        )

    def test_badge_fits_narrow_window(self) -> None:
        """验证窄窗与宽输入框下进入浏览态时，回底标签保持完整尺寸、位于窗内下方且可点击回底。"""
        self.assert_scenario(
            "narrow",
            [
                ("flowing/follow", "scroll away"),
                ("flowing/browsing", "continue"),
            ],
        )

    def test_click_back_focuses_entry(self) -> None:
        """验证待答浏览态点击提示符或输入行容器后仅回底并聚焦输入框，随后回车可正常提交选项。"""
        self.assert_scenario(
            "focus",
            [("awaiting/browsing", "continue"), ("awaiting/follow", "answer")],
        )

    def test_badge_in_chinese(self) -> None:
        """验证中文配置下进入浏览态时，回底标签位于文本框下方、显示 "↓最新" 且不改变文本框高度。"""
        self.assert_scenario("badge-zh_CN", [("flowing/follow", "scroll away")])

    def test_badge_in_english(self) -> None:
        """验证英文配置下进入浏览态时，回底标签位于文本框下方、显示 "↓Latest" 且不改变文本框高度。"""
        self.assert_scenario("badge-en_US", [("flowing/follow", "scroll away")])

    def test_badge_in_korean(self) -> None:
        """验证韩文配置下进入浏览态时，回底标签位于文本框下方、显示 "↓최신" 且不改变文本框高度。"""
        self.assert_scenario("badge-ko_KR", [("flowing/follow", "scroll away")])
