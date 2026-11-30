# -*- coding: UTF-8 -*-
"""
真实 Tk 窗口下剧情自动分页端到端行为的慢速测试模块。
驱动核心分页与像素步进场景，在无可用显示环境时跳过用例。
"""

import signal
import tkinter

from tests import tk_paging, tk_paging_pixels
from tests.slow import remove_parent_guard
from tests.slow.base import SlowTestCase
from tests.tk_session import Key
from tests.world import FullWorld


class TkAutoPagingTest(SlowTestCase):
    """验证真实 Tk 窗口与会话端口下剧情自动分页各项行为的测试类。"""

    def setUp(self) -> None:
        """设置用例超时并载入游戏环境，再用临时 Tk 窗口确认存在可用显示，否则跳过测试。"""
        signal.signal(signal.SIGALRM, self._time_up)
        signal.alarm(self.time_limit)
        remove_parent_guard()
        self.world = FullWorld.load()
        try:
            tkinter.Tk().destroy()
        except tkinter.TclError as error:
            self.skipTest(f"没有可用的显示，无法创建 Tk 窗口：{error}")

    def assert_scenario(self, name: str, keys: list[Key]) -> None:
        """运行指定名称的分页场景，断言返回的检查键集合与预期一致且无失败项。"""
        scenarios = {**tk_paging.SCENARIOS, **tk_paging_pixels.SCENARIOS}
        results = tk_paging.run(name, scenarios)
        failed = [
            f"{state} / {label}: {detail}"
            for (state, label), checks in results.items()
            for ok, detail in checks
            if not ok
        ]
        self.assertEqual(sorted(results), sorted(keys))
        self.assertEqual(failed, [])

    def test_stale_inputs_before_a_page_hold_settles(self) -> None:
        """
        验证分页停顿尚未完成绘制时到达的左键点击与回车均被忽略，
        停顿就绪后点击才会继续翻页并展示后续文本。
        """
        self.assert_scenario(
            "fence-page",
            [
                ("settling/page", "stale click and enter"),
                ("settling/page", "held text"),
                ("hold_page", "click"),
            ],
        )

    def test_stale_inputs_before_a_wait_settles(self) -> None:
        """
        验证游戏暂停请求尚未完成绘制时到达的左键点击与回车均被忽略，
        请求就绪后点击才会提交继续应答。
        """
        self.assert_scenario(
            "fence-wait",
            [
                ("settling/wait", "stale click and enter"),
                ("awaiting/wait", "click"),
            ],
        )

    def test_menu_after_story_holds_before_first_button(self) -> None:
        """
        验证未读剧情后紧接百个选项按钮时先在首个按钮前停住一次，
        翻页后百个按钮连续绘出且可点击末项作答。
        """
        self.assert_scenario(
            "menu-turn",
            [
                ("hold_page", "menu after story"),
                ("awaiting/choose", "menu after turn"),
                ("awaiting/choose", "click last button"),
            ],
        )

    def test_tall_menu_after_short_story_holds_first(self) -> None:
        """
        验证仅有三行未读剧情后紧接百个选项按钮时先在首个按钮前停住一次。
        翻页后百个按钮连续绘出且可点击末项提交选择。
        """
        self.assert_scenario(
            "menu-short",
            [
                ("hold_page", "menu after short story"),
                ("awaiting/choose", "menu after turn"),
                ("awaiting/choose", "click last button"),
            ],
        )

    def test_menu_after_clear_is_never_paged(self) -> None:
        """
        验证清屏后直接输出百个选项按钮时不触发分页停顿，
        百个按钮连续绘出且可点击末项提交选择。
        """
        self.assert_scenario(
            "menu-clear",
            [
                ("awaiting/choose", "menu after clear"),
                ("awaiting/choose", "click last button"),
            ],
        )

    def test_clear_waits_once_for_unread_story(self) -> None:
        """
        验证清屏覆盖未读剧情前先停住一次并在点击后清屏，
        应答暂停或选项后的清屏则立即执行且不触发二次停顿。
        """
        self.assert_scenario(
            "pre-clear",
            [
                ("hold_page", "clear waits"),
                ("hold_page", "click clears"),
                ("awaiting/pause", "answer then clear"),
                ("awaiting/choose", "answer then clear"),
            ],
        )

    def test_hidden_window_holds_once_mapped(self) -> None:
        """
        验证窗口隐藏期间写入超屏文本时保持流式输出而不触发停顿。
        窗口重新显示后再输出一行文本时即刻停住，且视口顶端停在隐藏期间写入的首行。
        """
        self.assert_scenario(
            "hidden", [("fallback", "output"), ("fallback", "mapped again")]
        )

    def test_draft_survives_click_and_enter(self) -> None:
        """
        验证分页停顿与后端暂停期间输入框中已有草稿文本时，按回车保持停顿且保留草稿。
        左键点击阅读区放行分页停顿或应答暂停后，输入框中的草稿文本依然保留。
        """
        self.assert_scenario(
            "draft",
            [
                ("hold_page", "enter with draft"),
                ("hold_page", "click with draft"),
                ("awaiting/wait", "enter with draft"),
                ("awaiting/wait", "click with draft"),
            ],
        )

    def test_finish_on_full_queue_closes(self) -> None:
        """
        验证分页停顿且队列已满时后端调用 `finish` 会立即关闭窗口、
        取消阻塞中的输出线程并使 `finish` 返回。
        """
        self.assert_scenario(
            "exit-finish", [("hold_page", "finish on full queue")]
        )

    def test_window_close_on_full_queue_cancels(self) -> None:
        """
        验证分页停顿且队列已满时关闭窗口会立即销毁窗口，
        并向阻塞中的输出线程返回会话取消异常。
        """
        self.assert_scenario(
            "exit-window", [("hold_page", "window on full queue")]
        )

    def test_takeover_closes_the_old_window(self) -> None:
        """验证分页停顿期间由新控制器接管端口时旧窗口立即关闭，且新控制器保持控制权。"""
        self.assert_scenario("takeover", [("hold_page", "takeover")])

    def test_takeover_seen_by_input_closes_the_window(self) -> None:
        """验证后端暂停就绪后会话被新控制器接管，在旧窗口按回车应答被拒时旧窗口立即关闭并递增注意力版本。"""
        self.assert_scenario(
            "takeover-input", [("awaiting/wait", "takeover then enter")]
        )

    def test_window_close_is_immediate_while_flowing(self) -> None:
        """验证流式输出状态下触发窗口关闭按钮后主窗口立即销毁，且注意力投影递增版本并进入关闭状态。"""
        self.assert_scenario("close-flowing", [("flowing", "window close")])

    def test_window_close_is_immediate_while_awaiting(self) -> None:
        """
        验证等待后端选项请求期间触发窗口关闭按钮后主窗口立即销毁，并向后端返回会话取消异常。
        同时断言注意力投影递增版本并进入关闭状态。
        """
        self.assert_scenario(
            "close-awaiting", [("awaiting/choose", "window close")]
        )

    def test_lone_button_draws_at_once(self) -> None:
        """验证三行未读剧情后紧接单个按钮时立即绘出剧情与按钮并保持流式状态，不触发分页停顿。"""
        self.assert_scenario("lone-button", [("flowing", "lone button")])

    def test_replay_trims_the_history(self) -> None:
        """
        验证附着带有两百行历史记录的会话端口后立即裁剪旧行，删去最早记录并保留末尾历史内容。
        同时断言裁剪后总行数不超过 `text_hight` 的十倍上限。
        """
        self.assert_scenario("replay", [("flowing", "replay trims history")])

    def test_blank_lines_never_hold(self) -> None:
        """
        验证清屏后先输出多条空行再接整屏按钮时不触发分页停顿，按钮全部绘出且确认序号不变。
        同时验证空行后紧接超屏长文本时直接从长文本首行开始停顿，空行本身不引发停顿。
        """
        self.assert_scenario(
            "blank",
            [
                ("awaiting/choose", "blank lines before menu"),
                ("hold_page", "blank lines before long line"),
            ],
        )

    def test_scroll_to_bottom_keeps_an_oversized_hold(self) -> None:
        """
        验证超屏长文本停顿期间向下滚至文档底端时仍保持浏览模式并显示回底标签。
        点击回底标签后视口回到原固定位置且切回跟随模式，同时不触发翻页步进。
        """
        self.assert_scenario(
            "scroll-bottom",
            [
                ("hold_page", "scroll to bottom"),
                ("hold_page", "badge returns"),
            ],
        )

    def test_shrunk_window_turns_by_its_new_height(self) -> None:
        """验证超屏长文本停顿期间将窗口缩小至 640x480 后，下一次翻页按当前新窗口内区高度步进。"""
        self.assert_scenario("shrink", [("hold_page", "shrunk window turn")])

    def test_long_line_steps_a_page_at_a_time(self) -> None:
        """验证超出单屏的无换行长文本每次翻页按整屏像素步进，并在末页将底部对齐到文本末尾。"""
        self.assert_scenario("long-line", [("hold_page", "long line")])

    def test_lines_after_a_long_line_keep_paging(self) -> None:
        """
        验证逐屏读完超屏长文本后继续输出两百行普通文本仍正常触发分页，
        且视口顶部与未读标记停留在长文本末屏边界之内。
        """
        self.assert_scenario(
            "long-line-then-lines",
            [
                ("hold_page", "long line"),
                ("hold_page", "lines after long line"),
            ],
        )

    def test_tall_image_steps_a_page_at_a_time(self) -> None:
        """验证高度超过两屏的图片每次翻页按整屏像素步进，并在末页将底部对齐到内容末尾。"""
        self.assert_scenario("tall-image", [("hold_page", "tall image")])

    def test_text_beside_a_tall_image_is_shown(self) -> None:
        """验证与超屏高图同行排版的文字在逐屏翻页完成后完整展示于窗口末尾。"""
        self.assert_scenario(
            "beside-image", [("hold_page", "text beside image")]
        )

    def test_style_growth_holds_at_the_page_top(self) -> None:
        """
        验证放大已绘未读文本的样式导致总高度超屏时立即触发分页停顿，
        并将视口顶部固定在未读起点。
        """
        self.assert_scenario("style-growth", [("hold_page", "style growth")])

    def test_trim_stops_at_the_unread_mark(self) -> None:
        """验证分页停顿期间执行旧行裁剪时最多删至未读标记之前，保留未读首行及其后内容。"""
        self.assert_scenario(
            "trim-unread", [("hold_page", "trim stops at unread")]
        )

    def test_trim_keeps_the_step_offset(self) -> None:
        """
        验证超屏高图翻过一屏后执行旧行裁剪会删去更早的已读旧行，
        同时保留未读高图与当前屏内像素偏移。
        """
        self.assert_scenario(
            "trim-offset", [("hold_page", "trim keeps offset")]
        )

    def test_cue_in_chinese(self) -> None:
        """验证中文配置下分页停顿时输入行右侧完整显示「▼继续」，右键跳过后清空提示文本。"""
        self.assert_cue("zh_CN")

    def test_cue_in_english(self) -> None:
        """验证英文配置下分页停顿时输入行右侧完整显示「▼Continue」，右键跳过后清空提示文本。"""
        self.assert_cue("en_US")

    def test_cue_in_korean(self) -> None:
        """验证韩文配置下分页停顿时输入行右侧完整显示「▼계속」，右键跳过后清空提示文本。"""
        self.assert_cue("ko_KR")

    def assert_cue(self, language: str) -> None:
        """运行指定语言的续页提示场景，断言停顿显示与跳过隐藏两项检查均通过。"""
        self.assert_scenario(
            f"cue-{language}",
            [
                ("hold_page", f"cue {language}"),
                ("flowing", f"cue {language} hidden"),
            ],
        )
