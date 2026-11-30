"""
`Pager` 在流式阶段、绘制等待阶段以及单元拆分与队列容量上的快速单元测试模块。
基于无 Tk 替身夹具运行。
"""

from Script.Frontend.Tk.page_model import Narrative, Settling, units
from Script.Frontend.Tk.pager import QUEUE_LIMIT
from Script.Protocol import (
    ButtonOp,
    Continue,
    Exit,
    ImageOp,
    SkipPauses,
    StyleDefOp,
    SyncPanel,
    TextOp,
)
from tests.fast.pager_rig import (
    CHOOSE,
    LOCKED,
    PAUSE,
    SCREEN,
    PagerCase,
    chunk,
    lines,
    tall,
)

BUTTON = chunk(ButtonOp("[1]", "1"))
"""包含单个命令按钮的渲染块测试样本。"""


class StreamingTest(PagerCase):
    """验证 `Pager` 在流式输出阶段处理各类后端事件与玩家输入的测试类。"""

    def test_narrative_fits_then_holds_before_overflow(self) -> None:
        """
        验证恰好填满单屏的剧情行直接绘出并保持流式状态，
        下一行将溢出时先入队并进入分页等待绘制阶段，注意力保持 `flowing` 且版本号不变。
        """
        self.feed(lines(10))
        self.assertEqual(len(self.sheet.shown()), 10)
        self.assertEqual(self.pager.phase, "streaming")
        self.feed(lines(1, "next"))
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertNotIn("next 0\n", self.sheet.shown())
        self.assertEqual(self.queued(), 1)
        self.assertEqual(self.pager.attention.version, 0)
        self.assertPhase("flowing")

    def test_oversized_unit_commits_then_holds_at_page_top(self) -> None:
        """
        验证单条高度超屏的剧情单元先绘出再进入分页等待绘制阶段，
        保留未读起点并将视口顶部固定在偏移 0。
        """
        self.feed(tall(250))
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.mark, 0)
        self.assertEqual(len(self.sheet.doc), 2)
        self.assertEqual(self.sheet.top, 0)

    def test_style_growth_past_the_page_holds(self) -> None:
        """
        验证样式定义放大既有未读文本并使其总高度超过单屏时触发分页等待绘制，
        且视口顶部停在偏移 0。
        """
        big = tuple(TextOp(f"big {n}\n", ("big",)) for n in range(5))
        self.feed(chunk(*big))
        self.assertEqual(self.pager.phase, "streaming")
        style = StyleDefOp("big", "#fff", "#000", "f", 30, False, False, False)
        self.feed(chunk(style))
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.top, 0)

    def test_menu_skip_and_fallback_never_hold_narrative(self) -> None:
        """
        验证菜单状态、开启跳过或画布高度为 `None` 时输出多行剧情均不触发分页停顿，
        恢复有效页高并清屏后恢复正常分页。
        """
        self.feed(BUTTON, lines(30))
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))
        self.feed(SCREEN, SkipPauses("s", 1, True), lines(30))
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))
        self.sheet.size = None
        self.feed(SkipPauses("s", 1, False), SCREEN, lines(30), SCREEN)
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.sheet.cleared, ["screen"] * 3)
        self.sheet.size = 100
        self.feed(SCREEN, lines(11))
        self.assertEqual(self.pager.phase, Settling(1, "page"))

    def test_first_button_holds_after_unread_page(self) -> None:
        """
        验证未读文本占满一屏后收到按钮与选择请求时先进入分页等待绘制阶段。
        断言首个按钮尚未绘出，且按钮与选择请求均留在待处理队列中。
        """
        self.feed(lines(10), BUTTON, CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.live, set())
        self.assertEqual(self.queued(), 2)

    def test_fitting_menu_opens_an_unpaged_menu(self) -> None:
        """
        验证三行未读文本与后续按钮和文本整体不超屏时直接绘出按钮并进入选择请求等待绘制阶段。
        断言所有已绘内容均标记为已读。
        """
        self.feed(lines(3), BUTTON, lines(2), BUTTON, CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, CHOOSE))
        self.assertEqual(self.sheet.live, {"1"})
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))

    def test_clear_holds_once_over_unread_text(self) -> None:
        """验证存在可见未读文本时收到清屏事件不立即清空画布，而是进入分页等待绘制阶段。"""
        self.feed(lines(3), SCREEN)
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.cleared, [])
        self.assertEqual(len(self.sheet.doc), 3)

    def test_clear_runs_at_once_without_visible_unread(self) -> None:
        """验证仅有空白文本或已进入菜单态时清屏立即执行，并将浏览态切回跟随模式。"""
        self.feed(chunk(TextOp("\n"), TextOp("  \n")))
        self.pager.scroll("browsing")
        self.feed(SCREEN)
        self.assertEqual(self.sheet.cleared, ["screen"])
        self.assertEqual(self.pager.view, "follow")
        self.feed(lines(3), BUTTON, SCREEN)
        self.assertEqual(self.sheet.cleared, ["screen", "screen"])
        self.assertEqual(self.pager.phase, "streaming")

    def test_request_settles_or_skips(self) -> None:
        """
        验证跳过开启时可跳过暂停自动提交继续应答并递增确认序号，
        不可跳过暂停则进入等待绘制阶段且保持跳过开启。
        """
        self.feed(SkipPauses("s", 1, True), lines(2), PAUSE)
        self.assertEqual(self.port.sent, [Continue(1, 7, True)])
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.pager.attention.seq, 1)
        self.assertEqual(self.pager.attention.version, 1)
        self.feed(LOCKED)
        self.assertEqual(self.pager.phase, Settling(1, LOCKED))
        self.assertTrue(self.pager.skip)

    def test_choice_settles_and_turns_skip_off(self) -> None:
        """
        验证跳过开启时收到选项请求会关闭跳过开关并进入等待绘制阶段，
        就绪前注意力保持 `flowing` 且版本号不变。
        """
        self.feed(SkipPauses("s", 1, True), CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, CHOOSE))
        self.assertFalse(self.pager.skip)
        self.assertPhase("flowing")
        self.assertEqual(self.pager.attention.version, 0)

    def test_stream_skip_policy_applies_in_order(self) -> None:
        """
        验证流中 `SkipPauses(True)` 按序开启跳过并确认已有未读内容，
        随后的 `SyncPanel` 关闭跳过开关且不改变注意力版本。
        """
        self.feed(lines(3), SkipPauses("s", 1, True))
        self.assertTrue(self.pager.skip)
        self.assertEqual(self.sheet.mark, 3)
        self.feed(SyncPanel("s", 1, 0, "settle"))
        self.assertFalse(self.pager.skip)
        self.assertEqual(self.pager.attention.version, 0)

    def test_continue_only_returns_to_follow(self) -> None:
        """
        验证流式阶段调用 `proceed` 不确认未读内容也不提交应答，
        在浏览态调用时仅将视口切回跟随模式。
        """
        self.feed(lines(3))
        before = self.pager.attention
        self.pager.proceed()
        self.assertIs(self.pager.attention, before)
        self.assertEqual(self.sheet.mark, 0)
        self.pager.scroll("browsing")
        self.pager.proceed()
        self.assertEqual(
            (self.pager.view, self.sheet.view), ("follow", "follow")
        )
        self.assertEqual(self.port.sent, [])

    def test_answer_is_ignored(self) -> None:
        """验证流式阶段调用 `answer` 时被忽略，不提交任何应答也不改变注意力版本。"""
        self.pager.answer("1", "keyboard")
        self.assertEqual(self.port.sent, [])
        self.assertEqual(self.pager.attention.version, 0)

    def test_player_skip_confirms_and_follows(self) -> None:
        """
        验证流式阶段调用 `fast_forward` 会开启跳过、确认当前未读内容并切回跟随模式，
        随后的大量剧情保持流式输出而不触发分页。
        """
        self.feed(lines(3))
        self.pager.scroll("browsing")
        self.pager.fast_forward()
        self.assertTrue(self.pager.skip)
        self.assertEqual((self.pager.view, self.sheet.mark), ("follow", 3))
        self.feed(lines(30))
        self.assertEqual(self.pager.phase, "streaming")

    def test_repaint_signal_is_ignored(self) -> None:
        """验证流式阶段收到绘制就绪信号时被忽略，阶段与注意力版本均保持不变。"""
        self.pager.settled(1)
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.pager.attention.version, 0)

    def test_scroll_switches_view(self) -> None:
        """验证流式阶段调用 `scroll` 会在浏览与跟随模式间同步切换画布视图，且不改变注意力版本。"""
        self.pager.scroll("browsing")
        self.assertEqual(self.sheet.view, "browsing")
        self.pager.scroll("follow")
        self.assertEqual(self.sheet.view, "follow")
        self.assertEqual(self.pager.attention.version, 0)

    def test_exit_closes(self) -> None:
        """验证收到 `Exit` 事件时立即关闭分页器，不绘制后续事件，并将注意力投影递增版本至 `closed`。"""
        self.feed(lines(3), Exit("s", 1, "normal"), lines(3))
        self.assertEqual(self.pager.phase, "closed")
        self.assertEqual(len(self.sheet.doc), 0)
        self.assertEqual(self.pager.attention.version, 1)
        self.assertPhase("closed")


class SettlingTest(PagerCase):
    """验证 `Pager` 在等待绘制完成阶段对新事件入队、输入拦截、跳过与就绪信号处理的测试类。"""

    def setUp(self) -> None:
        """初始化分页器并送入超屏文本使其停留在分页等待绘制阶段。"""
        super().setUp()
        self.hold()
        self.held = self.pager.phase

    def assertFenced(self, queued: int) -> None:
        """断言分页器仍处于原等待绘制阶段、队列长度与已绘内容符合预期且注意力版本未变。"""
        self.assertEqual(self.pager.phase, self.held)
        self.assertEqual(self.queued(), queued)
        self.assertEqual(len(self.sheet.doc), 10)
        self.assertEqual(self.pager.attention.version, 0)

    def test_narrative_waits_in_queue(self) -> None:
        """验证等待绘制阶段收到的新剧情文本只入队等待而不立即绘制。"""
        self.feed(lines(2))
        self.assertFenced(3)

    def test_button_waits_in_queue(self) -> None:
        """验证等待绘制阶段收到的按钮操作留在队列中且不添加到画布按钮集合。"""
        self.feed(BUTTON)
        self.assertFenced(2)
        self.assertEqual(self.sheet.live, set())

    def test_clear_waits_in_queue(self) -> None:
        """验证等待绘制阶段收到的清屏事件留在队列中且不立即清屏。"""
        self.feed(SCREEN)
        self.assertFenced(2)
        self.assertEqual(self.sheet.cleared, [])

    def test_request_waits_in_queue(self) -> None:
        """验证等待绘制阶段收到的后端请求留在队列中等待当前停顿结束。"""
        self.feed(PAUSE)
        self.assertFenced(2)

    def test_skip_policy_waits_in_queue(self) -> None:
        """验证等待绘制阶段收到的 `SkipPauses` 事件按序排队且不提前改变跳过开关。"""
        self.feed(SkipPauses("s", 1, True))
        self.assertFenced(2)
        self.assertFalse(self.pager.skip)

    def test_continue_is_fenced(self) -> None:
        """验证等待绘制阶段调用 `proceed` 不放行停顿，在浏览态时仅先将视口切回跟随模式。"""
        self.pager.proceed()
        self.assertFenced(1)
        self.pager.scroll("browsing")
        self.pager.proceed()
        self.assertEqual(self.pager.view, "follow")
        self.assertFenced(1)

    def test_answer_is_fenced(self) -> None:
        """验证选项请求处于等待绘制阶段时调用 `answer` 被拦截，不提交应答且保持等待阶段。"""
        self.pager.fast_forward()
        self.feed(SyncPanel("s", 1, 0, "settle"), CHOOSE)
        self.pager.answer("1", "button")
        self.assertEqual(self.port.sent, [])
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], CHOOSE)
        )

    def test_player_skip_releases_page_and_skippable_pause(self) -> None:
        """
        验证等待绘制阶段调用 `fast_forward` 可放行分页停顿并使旧代次信号失效，
        同时也能直接跳过等待中的可跳过暂停。
        """
        stale = self.sheet.gens[-1]
        self.pager.scroll("browsing")
        self.pager.fast_forward()
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual((self.pager.view, self.pager.skip), ("follow", True))
        self.assertEqual(self.sheet.shown()[-1], "next 0\n")
        self.assertEqual(self.pager.attention.seq, 1)
        self.pager.settled(stale)
        self.assertEqual(self.pager.attention.version, 1)
        self.feed(SyncPanel("s", 1, 0, "settle"), PAUSE)
        self.pager.fast_forward()
        self.assertEqual(self.port.sent, [Continue(1, 7, True)])

    def test_player_skip_marks_locked_pause(self) -> None:
        """
        验证不可跳过暂停等待绘制期间调用 `fast_forward` 仅开启跳过开关，
        不提前提交应答并维持等待阶段。
        """
        self.pager.fast_forward()
        self.feed(SyncPanel("s", 1, 0, "settle"), LOCKED)
        self.pager.fast_forward()
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], LOCKED)
        )
        self.assertTrue(self.pager.skip)
        self.assertEqual(self.port.sent, [])

    def test_player_skip_leaves_choice(self) -> None:
        """
        验证选项请求等待绘制期间调用 `fast_forward` 仅将视口切回跟随模式，
        不开启跳过也不提交应答。
        """
        self.pager.fast_forward()
        self.feed(CHOOSE)
        self.pager.scroll("browsing")
        self.pager.fast_forward()
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], CHOOSE)
        )
        self.assertEqual((self.pager.view, self.pager.skip), ("follow", False))
        self.assertEqual(self.port.sent, [])

    def test_matching_repaint_signal_arms(self) -> None:
        """
        验证代次不匹配的就绪信号被忽略，匹配信号使分页停顿显示提示并发布 `hold_page`，
        使选项请求发布 `awaiting_backend` 并聚焦输入框。
        """
        self.pager.settled(self.sheet.gens[-1] + 1)
        self.assertFenced(1)
        self.settle()
        self.assertPhase("hold_page")
        self.assertEqual(self.pager.attention.version, 1)
        self.assertTrue(self.sheet.cue)
        self.pager.proceed()
        self.feed(lines(9), CHOOSE)
        self.settle()
        self.assertPhase("awaiting_backend", "choose")
        self.assertEqual(self.sheet.focused, 1)

    def test_scroll_keeps_the_fence_generation(self) -> None:
        """验证等待绘制期间切换浏览视图不重置就绪代次，原代次信号到达后仍正常进入 `hold_page`。"""
        self.pager.scroll("browsing")
        self.assertEqual(self.sheet.view, "browsing")
        self.assertFenced(1)
        self.settle()
        self.assertPhase("hold_page")

    def test_close_drops_queue_and_late_signal(self) -> None:
        """验证等待绘制期间关闭分页器会清空队列并递增版本至 `closed`，其后迟到的就绪信号无效。"""
        self.pager.close()
        self.settle()
        self.assertEqual((self.pager.phase, self.queued()), ("closed", 0))
        self.assertEqual(self.pager.attention.version, 1)


class StreamUnitsTest(PagerCase):
    """验证渲染块单元拆分、附着快照回放与内部队列剩余空间计算的测试类。"""

    def test_units_split_at_newlines_and_buttons(self) -> None:
        """
        验证 `units` 按换行符拆分多行文本并在按钮前切分剧情单元，
        同时保持同行文本与图片同属一个单元。
        """
        button = ButtonOp("[1]", "1")
        image = ImageOp("7")
        items = units(chunk(TextOp("a\nb\nc"), image, button, TextOp("d")))
        self.assertEqual(
            items,
            [
                Narrative((TextOp("a\n"),)),
                Narrative((TextOp("b\n"),)),
                Narrative((TextOp("c"), image)),
                button,
                Narrative((TextOp("d"),)),
            ],
        )

    def test_attach_replays_history_as_read(self) -> None:
        """
        验证 `attach` 将历史投影标为已读并进入挂起请求等待阶段，
        应答选择后随后的超屏剧情按页停顿。
        """
        self.pager.attach(self.snapshot(lines(30), BUTTON, pending=CHOOSE))
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))
        self.assertEqual(self.pager.phase, Settling(1, CHOOSE))
        self.settle()
        self.pager.answer("2", "keyboard")
        self.feed(lines(11))
        self.assertEqual(self.pager.phase, Settling(3, "page"))

    def test_queue_room_counts_port_events(self) -> None:
        """
        验证 `room` 按等待中的端口事件条数而非拆分后的剧情行数量扣减队列余量。
        断言单条含五千行的大渲染块仅占 1 格，再入队至上限后余量归零。
        """
        self.hold()
        self.feed(lines(5000))
        self.assertEqual(self.pager.room(), QUEUE_LIMIT - 1)
        self.feed(*(lines(1) for _ in range(QUEUE_LIMIT - 1)))
        self.assertEqual(self.pager.room(), 0)
