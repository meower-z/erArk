"""
`Pager` 在分页停顿、后端请求就绪与关闭终态下的快速单元测试模块。
基于无 Tk 替身夹具验证各态输入响应。
"""

from Script.Frontend.Tk.page_model import Armed, Settling
from Script.Protocol import (
    ButtonOp,
    Choose,
    Continue,
    InputText,
    Pause,
    SkipPauses,
    SubmitChoice,
    SubmitText,
    SyncPanel,
)
from tests.fast.pager_rig import (
    CHOOSE,
    LOCKED,
    PAUSE,
    SCREEN,
    TEXT,
    PagerCase,
    chunk,
    lines,
    tall,
)

BUTTON = chunk(ButtonOp("[1]", "1"))
"""包含单个命令按钮的渲染块测试样本。"""


class HoldPageTest(PagerCase):
    """验证 `Pager` 处于已就绪分页停顿态时对各类事件与玩家操作处理的测试类。"""

    def setUp(self) -> None:
        """初始化分页器并推进至已就绪的 `hold_page` 分页停顿状态。"""
        super().setUp()
        self.hold()
        self.settle()
        self.armed = self.pager.attention

    def assertHolding(self, queued: int) -> None:
        """断言分页器保持在原分页停顿投影、队列长度与已绘内容不变且继续显示续页提示。"""
        self.assertEqual(self.pager.phase, Armed("page"))
        self.assertIs(self.pager.attention, self.armed)
        self.assertEqual(self.queued(), queued)
        self.assertEqual(len(self.sheet.doc), 10)
        self.assertTrue(self.sheet.cue)

    def test_narrative_waits_behind_the_cue(self) -> None:
        """验证分页停顿期间到达的新剧情文本留在队列中等待而不绘制。"""
        self.feed(lines(2))
        self.assertHolding(3)

    def test_button_waits_behind_the_cue(self) -> None:
        """验证分页停顿期间到达的按钮操作留在队列中且不写入画布按钮集合。"""
        self.feed(BUTTON)
        self.assertHolding(2)
        self.assertEqual(self.sheet.live, set())

    def test_clear_waits_behind_the_cue(self) -> None:
        """验证分页停顿期间到达的清屏事件留在队列中等待而不提前清屏。"""
        self.feed(SCREEN)
        self.assertHolding(2)

    def test_request_waits_behind_the_cue(self) -> None:
        """验证分页停顿期间到达的后端请求留在队列中等待翻页后处理。"""
        self.feed(CHOOSE)
        self.assertHolding(2)

    def test_skip_policy_waits_behind_the_cue(self) -> None:
        """验证分页停顿期间到达的 `SkipPauses` 事件留在队列中且不提前开启跳过。"""
        self.feed(SkipPauses("s", 1, True))
        self.assertHolding(2)
        self.assertFalse(self.pager.skip)

    def test_continue_from_browsing_only_follows(self) -> None:
        """验证分页停顿且处于浏览态时调用 `proceed` 仅切回跟随模式，不放行当前页停顿。"""
        self.pager.scroll("browsing")
        self.pager.proceed()
        self.assertEqual(self.sheet.view, "follow")
        self.assertHolding(1)

    def test_continue_turns_the_page(self) -> None:
        """
        验证分页停顿下调用 `proceed` 会确认当前页、推进绘出下一页并在清屏前再次停顿，
        二次翻页后完成清屏且不向端口提交应答。
        """
        self.feed(lines(9), SCREEN, lines(2))
        self.pager.proceed()
        self.assertEqual(self.pager.phase, Settling(3, "page"))
        page = ["next 0\n"] + [f"line {n}\n" for n in range(9)]
        self.assertEqual(self.sheet.shown()[10:], page)
        self.assertEqual(self.pager.attention.seq, 1)
        self.assertEqual(self.pager.attention.version, 2)
        self.settle()
        self.pager.proceed()
        self.assertEqual(self.sheet.cleared, ["screen"])
        self.assertEqual(self.pager.phase, "streaming")
        self.assertEqual(self.port.sent, [])

    def test_continue_steps_an_oversized_unit(self) -> None:
        """
        验证超出单屏的单元每次翻页按页高递增未读偏移直到末屏对齐末尾，
        之后再输出普通文本仍按剩余空间正常分页。
        """
        self.pager.proceed()
        self.feed(SCREEN)
        self.settle()
        self.pager.proceed()
        self.feed(tall(250))
        tops = [self.sheet.top]
        while self.pager.phase != "streaming":
            self.settle()
            self.pager.proceed()
            tops.append(self.sheet.top)
        self.assertEqual(tops, [0, 100, None])
        self.feed(lines(4))
        self.assertEqual(self.pager.phase, "streaming")
        self.feed(lines(1))
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], "page")
        )

    def test_answer_is_ignored(self) -> None:
        """验证分页停顿期间调用 `answer` 被忽略，不提交应答并维持当前停顿状态。"""
        self.pager.answer("1", "keyboard")
        self.assertEqual(self.port.sent, [])
        self.assertHolding(1)

    def test_player_skip_drains_the_queue(self) -> None:
        """
        验证分页停顿期间调用 `fast_forward` 会开启跳过、冲刷后续文本并跳过可跳过暂停，
        直至停在不可跳过暂停处。
        """
        self.feed(lines(20), PAUSE, lines(1, "after"), LOCKED)
        self.pager.fast_forward()
        self.assertEqual(self.sheet.shown()[-1], "after 0\n")
        self.assertEqual(self.port.sent, [Continue(1, 7, True)])
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], LOCKED)
        )
        self.assertEqual(self.pager.attention.seq, 2)

    def test_stale_repaint_signal_is_ignored(self) -> None:
        """验证分页停顿已就绪时再次收到当前或新代次就绪信号均被忽略，停顿状态不变。"""
        self.pager.settled(self.sheet.gens[-1])
        self.pager.settled(self.sheet.gens[-1] + 1)
        self.assertHolding(1)

    def test_scroll_keeps_the_hold(self) -> None:
        """验证分页停顿期间切换浏览与跟随模式会同步更新画布视图，同时保持停顿状态不变。"""
        self.pager.scroll("browsing")
        self.assertEqual(self.sheet.view, "browsing")
        self.assertHolding(1)
        self.pager.scroll("follow")
        self.assertEqual(self.sheet.view, "follow")

    def test_close_drops_the_queue(self) -> None:
        """验证分页停顿期间关闭分页器会清空队列并使注意力投影递增版本进入 `closed`。"""
        self.pager.close()
        self.assertEqual((self.pager.phase, self.queued()), ("closed", 0))
        self.assertEqual(self.pager.attention.version, self.armed.version + 1)


class BackendWaitTest(PagerCase):
    """验证 `Pager` 处于后端请求已就绪等待应答态时处理事件与操作的测试类。"""

    def arm(self, request: Pause | Choose | InputText = PAUSE) -> None:
        """送入指定后端请求并完成绘制就绪，保存当前就绪态注意力投影。"""
        self.ask(request)
        self.settle()
        self.armed = self.pager.attention

    def assertWaiting(self, queued: int) -> None:
        """断言分页器仍停留在原就绪投影、队列长度与已绘内容不变且尚未提交应答。"""
        self.assertIs(self.pager.attention, self.armed)
        self.assertEqual(self.queued(), queued)
        self.assertEqual(len(self.sheet.doc), 2)
        self.assertEqual(self.port.sent, [])

    def test_narrative_waits_behind_the_request(self) -> None:
        """验证等待后端请求期间到达的新剧情文本留在队列中等待而不绘制。"""
        self.arm()
        self.feed(lines(2))
        self.assertWaiting(2)

    def test_button_waits_behind_the_request(self) -> None:
        """验证等待后端请求期间到达的按钮操作留在队列中等待。"""
        self.arm()
        self.feed(BUTTON)
        self.assertWaiting(1)

    def test_clear_waits_behind_the_request(self) -> None:
        """验证等待后端请求期间到达的清屏事件留在队列中等待。"""
        self.arm()
        self.feed(SCREEN)
        self.assertWaiting(1)

    def test_request_waits_behind_the_request(self) -> None:
        """验证等待后端请求期间到达的下一个后端请求留在队列中等待。"""
        self.arm()
        self.feed(CHOOSE)
        self.assertWaiting(1)

    def test_skip_policy_waits_behind_the_request(self) -> None:
        """验证等待后端请求期间到达的 `SkipPauses` 事件留在队列中且不提前开启跳过。"""
        self.arm()
        self.feed(SkipPauses("s", 1, True))
        self.assertWaiting(1)
        self.assertFalse(self.pager.skip)

    def test_continue_answers_a_wait_once(self) -> None:
        """
        验证等待暂停且处于浏览态时首次 `proceed` 仅切回跟随，
        再次调用才提交 `Continue` 并立即执行队列中的清屏与输出。
        """
        self.arm()
        self.feed(SCREEN, lines(1))
        self.pager.scroll("browsing")
        self.pager.proceed()
        self.assertWaiting(2)
        self.pager.proceed()
        self.assertEqual(self.port.sent, [Continue(1, 7)])
        self.assertEqual(self.sheet.cleared, ["screen"])
        self.assertEqual(self.pager.attention.seq, 1)
        self.assertEqual(self.pager.phase, "streaming")

    def test_continue_leaves_a_choice_waiting(self) -> None:
        """验证等待选项请求时调用 `proceed` 不提交应答，请求保持就绪等待。"""
        self.arm(CHOOSE)
        self.pager.proceed()
        self.assertWaiting(0)

    def test_answer_submits_and_leaves_the_menu(self) -> None:
        """
        验证等待选项时忽略空文本，合法提交后会发送 `SubmitChoice`、恢复跟随并退出菜单态，
        使后续超屏剧情重新分页。
        """
        self.feed(BUTTON)
        self.arm(CHOOSE)
        self.pager.scroll("browsing")
        self.pager.answer("", "keyboard")
        self.assertEqual(self.port.sent, [])
        self.pager.answer("1", "button")
        self.assertEqual(self.port.sent, [SubmitChoice(1, 9, "1", "button")])
        self.assertEqual(
            (self.pager.view, self.pager.phase), ("follow", "streaming")
        )
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))
        self.feed(lines(11))
        self.assertEqual(
            self.pager.phase, Settling(self.sheet.gens[-1], "page")
        )

    def test_text_answer_must_fit(self) -> None:
        """验证等待文本输入时超长输入被忽略，长度符合 `max_len` 的输入才会提交 `SubmitText`。"""
        self.arm(TEXT)
        self.pager.answer("123456789", "keyboard")
        self.assertEqual(self.port.sent, [])
        self.pager.answer("1234", "keyboard")
        self.assertEqual(self.port.sent, [SubmitText(1, 10, "1234")])

    def test_rejected_answer_drops_the_request(self) -> None:
        """
        验证端口拒绝应答时若仍保有控制权则退回流式态且不增确认序号，
        若已失去控制权则直接关闭进入 `closed`。
        """
        self.arm(CHOOSE)
        self.port.accepts = False
        self.pager.answer("1", "keyboard")
        self.assertEqual(self.pager.phase, "streaming")
        self.assertPhase("flowing")
        self.assertEqual(self.pager.attention.version, self.armed.version + 1)
        self.assertEqual(self.pager.attention.seq, 0)
        self.arm(CHOOSE)
        self.port.controlling = False
        self.pager.answer("1", "keyboard")
        self.assertPhase("closed")

    def test_player_skip_answers_any_wait(self) -> None:
        """
        验证等待不可跳过暂停且处于浏览态时调用 `fast_forward` 会开启跳过、
        切回跟随并提交带跳过标记的 `Continue`。
        """
        self.arm(LOCKED)
        self.pager.scroll("browsing")
        self.pager.fast_forward()
        self.assertEqual(self.port.sent, [Continue(1, 8, True)])
        self.assertTrue(self.pager.skip)
        self.assertEqual(
            (self.pager.view, self.pager.phase), ("follow", "streaming")
        )

    def test_player_skip_leaves_a_choice(self) -> None:
        """
        验证等待选项请求且处于浏览态时调用 `fast_forward` 仅切回跟随模式，
        不开启跳过也不提交应答。
        """
        self.arm(CHOOSE)
        self.pager.scroll("browsing")
        self.pager.fast_forward()
        self.assertEqual(self.sheet.view, "follow")
        self.assertFalse(self.pager.skip)
        self.assertWaiting(0)

    def test_stale_repaint_signal_keeps_the_request(self) -> None:
        """验证后端请求已就绪时再收到旧代次就绪信号会被忽略，保持原等待状态。"""
        self.arm()
        self.pager.settled(self.sheet.gens[-1])
        self.assertWaiting(0)

    def test_scroll_keeps_the_request(self) -> None:
        """验证等待后端请求期间调用 `scroll` 会更新画布视图并保持请求等待不变。"""
        self.arm()
        self.pager.scroll("browsing")
        self.assertEqual(self.sheet.view, "browsing")
        self.assertWaiting(0)

    def test_close_drops_the_request(self) -> None:
        """验证等待后端请求期间关闭分页器会清空队列、不提交应答并递增版本进入 `closed`。"""
        self.arm()
        self.feed(lines(2))
        self.pager.close()
        self.assertEqual((self.pager.phase, self.queued()), ("closed", 0))
        self.assertEqual(self.pager.attention.version, self.armed.version + 1)
        self.assertEqual(self.port.sent, [])


class ClosedTest(PagerCase):
    """验证 `Pager` 进入 `closed` 终态后忽略一切后续事件与操作的测试类。"""

    def setUp(self) -> None:
        """初始化分页器并关闭，记录终态注意力投影与已绘文档快照。"""
        super().setUp()
        self.hold()
        self.pager.close()
        self.closed = self.pager.attention
        self.doc = list(self.sheet.doc)

    def assertInert(self) -> None:
        """断言终态下注意力投影对象、阶段、已绘文档、队列、应答记录、裁剪与清屏状态均未变化。"""
        self.assertIs(self.pager.attention, self.closed)
        self.assertEqual(self.pager.phase, "closed")
        self.assertEqual(self.sheet.doc, self.doc)
        self.assertEqual((self.queued(), self.port.sent), (0, []))
        self.assertEqual((self.sheet.trims, self.sheet.cleared), ([], []))

    def test_narrative_is_dropped(self) -> None:
        """验证关闭后收到的剧情文本被直接丢弃，状态保持静止。"""
        self.feed(lines(2))
        self.assertInert()

    def test_button_is_dropped(self) -> None:
        """验证关闭后收到的按钮操作被直接丢弃，状态保持静止。"""
        self.feed(BUTTON)
        self.assertInert()

    def test_clear_is_dropped(self) -> None:
        """验证关闭后收到的清屏事件被直接丢弃，状态保持静止。"""
        self.feed(SCREEN)
        self.assertInert()

    def test_request_is_dropped(self) -> None:
        """验证关闭后收到的后端请求被直接丢弃，状态保持静止。"""
        self.feed(PAUSE)
        self.assertInert()

    def test_skip_policy_is_dropped(self) -> None:
        """验证关闭后收到的跳过策略与面板同步事件被丢弃，跳过开关保持关闭。"""
        self.feed(SkipPauses("s", 1, True), SyncPanel("s", 1, 0, "settle"))
        self.assertFalse(self.pager.skip)
        self.assertInert()

    def test_continue_is_dropped(self) -> None:
        """验证关闭后调用 `proceed` 无任何效果，状态保持静止。"""
        self.pager.proceed()
        self.assertInert()

    def test_answer_is_dropped(self) -> None:
        """验证关闭后调用 `answer` 无任何效果，状态保持静止。"""
        self.pager.answer("1", "button")
        self.assertInert()

    def test_player_skip_is_dropped(self) -> None:
        """验证关闭后调用 `fast_forward` 不开启跳过且无其他效果。"""
        self.pager.fast_forward()
        self.assertFalse(self.pager.skip)
        self.assertInert()

    def test_repaint_signal_is_dropped(self) -> None:
        """验证关闭后收到任意代次的就绪信号均被忽略，状态保持静止。"""
        for gen in self.sheet.gens + [self.sheet.gens[-1] + 1]:
            self.pager.settled(gen)
        self.assertInert()

    def test_scroll_is_dropped(self) -> None:
        """验证关闭后调用 `scroll` 不改变视口模式且状态保持静止。"""
        self.pager.scroll("browsing")
        self.assertEqual(self.pager.view, "follow")
        self.assertInert()

    def test_close_again_changes_nothing(self) -> None:
        """验证关闭后重复调用 `close` 为空操作，状态与投影保持不变。"""
        self.pager.close()
        self.assertInert()
