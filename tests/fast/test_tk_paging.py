"""`Pager` 分页状态机与 `take_line` 切片函数的纯状态快速单元测试模块。"""

from Script.Frontend.Tk.paging import QUEUE_LIMIT, take_line
from Script.Protocol import (
    AttachmentSnapshot,
    ButtonOp,
    Clear,
    Continue,
    Exit,
    RenderChunk,
    SkipPauses,
    StyleDefOp,
    SubmitChoice,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.paging_rig import CHOOSE, LONG, WAIT, Rig, doc


class PagerTest(FastTestCase):
    """覆盖 `Pager` 全状态流转与 `take_line` 切片规则的单元测试类。"""

    def assert_rig(
        self, rig: Rig, look: tuple, text: str | None = None
    ) -> None:
        """断言夹具当前观测四元组符合预期，并可选校验表面完整文本内容。"""
        self.assertEqual(rig.look(), look)
        if text is not None:
            self.assertEqual(rig.sheet.text, text)

    def test_flowing_pages_by_pixel_height(self) -> None:
        """
        断言流式输出按像素高度触发分页停顿、排队后续输出并在继续后逐页推进。
        同时断言版本号、动作元组与继续提示标志同步更新。
        """
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig(view=view)
                before = rig.gate.attention
                rig.out(*"def")
                self.assert_rig(rig, ("hold_page", view, 1, True), doc("abcd"))
                now = rig.gate.attention
                self.assertEqual(now.version, before.version + 1)
                self.assertEqual(now.actions, ("continue",))
                self.assertEqual(rig.sheet.shown, (view, False, True, True))
                rig.out(LONG)
                self.assertEqual(len(rig.pager.queue), 2)
                rig.pager.scroll(True)
                rig.pager.proceed()
                self.assert_rig(
                    rig, ("hold_page", "follow", 1, True), doc("abcdef")
                )
                self.assertEqual(rig.gate.attention.seq, before.seq + 1)
                self.assertEqual(rig.gate.attention.version, now.version + 1)
                rig.pager.proceed()
                self.assert_rig(rig, ("hold_page", "follow", 0, True))
                self.assertEqual(rig.sheet.shown, ("follow", True, True, True))
                rig.pager.proceed()
                self.assert_rig(rig, ("hold_page", "follow", 0, True))
                self.assertEqual(rig.sheet.shown, ("follow", False, True, True))
                self.assertEqual(
                    rig.sheet.text[rig.sheet.page :], LONG[50:] + "\n"
                )
                rig.pager.proceed()
                self.assert_rig(rig, ("flowing", "follow", 0, False))
                self.assertEqual(
                    rig.sheet.shown, ("follow", False, False, False)
                )

    def test_oversized_output_on_an_empty_page_commits_and_holds(self) -> None:
        """
        断言跳过模式与无效尺寸下超长单行不分页停顿。
        在空未读页且尺寸有效时直接提交该行并按页首对齐进入分页停顿。
        """
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig(view=view)
                rig.pager.skip()
                rig.out(LONG)
                self.assert_rig(rig, ("flowing", "follow", 0, False))
                rig.pager.receive([SkipPauses("s", 3, False)])
                rig.pager.scroll(view == "follow")
                rig.out(LONG)
                self.assert_rig(rig, ("hold_page", view, 0, True))
                self.assertEqual(rig.sheet.shown, (view, True, True, True))
                rig.pager.scroll(True)
                rig.pager.proceed()
                rig.pager.proceed()
                rig.pager.resize(1, 1)
                rig.out(LONG, LONG)
                self.assert_rig(rig, ("flowing", "follow", 0, True))

    def test_continue_and_skip_in_flowing(self) -> None:
        """
        断言流式跟随态继续会确认未读并使 `seq` 与版本号加一，浏览态继续仅回跟随不改投影。
        同时断言跳过会确认未读，重复跳过不会再次递增 `seq`。
        """
        rig = Rig()
        before = rig.gate.attention
        rig.pager.proceed()
        self.assert_rig(rig, ("flowing", "follow", 0, False))
        now = rig.gate.attention
        self.assertEqual(
            (now.seq, now.version), (before.seq + 1, before.version + 1)
        )
        rig = Rig(view="browsing")
        before = rig.gate.attention
        rig.pager.proceed()
        self.assert_rig(rig, ("flowing", "follow", 0, True))
        self.assertIs(rig.gate.attention, before)
        rig = Rig(view="browsing")
        rig.pager.skip()
        self.assert_rig(rig, ("flowing", "follow", 0, False))
        self.assertEqual(rig.gate.attention.seq, 1)
        self.assertTrue(rig.gate.skip_requested)
        rig.pager.skip()
        self.assertEqual(rig.gate.attention.seq, 1)

    def test_layout_fallback_and_refit(self) -> None:
        """
        断言尺寸无效时直接提交输出并允许请求就绪。
        恢复有效尺寸后若未读超页则收回请求并进入分页停顿，放大尺寸不触发停顿。
        """
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig(view=view)
                before = rig.gate.attention
                rig.pager.resize(1, 1)
                self.assertIsNone(rig.pager.layout)
                self.assertIs(rig.gate.attention, before)
                rig.out(*"defghij")
                rig.pager.receive([CHOOSE])
                self.assert_rig(rig, ("awaiting_backend", view, 0, True))
                rig.size(10, 5)
                self.assert_rig(rig, ("hold_page", view, 1, True))
                self.assertFalse(rig.gate.armed)
                self.assertIs(rig.pager.queue[0], CHOOSE)
                rig.pager.scroll(True)
                rig.pager.proceed()
                self.assert_rig(rig, ("hold_page", "follow", 1, True))
                rig.pager.proceed()
                self.assert_rig(rig, ("awaiting_backend", "follow", 0, False))
                rig.size(10, 8)
                rig.size(20, 8)
                self.assert_rig(rig, ("awaiting_backend", "follow", 0, False))

    def test_shrink_and_narrow_hold_from_page_top(self) -> None:
        """
        断言在流式、分页停顿及三类等待状态下，变矮或变窄致折行超页时会撤回请求并按页首对齐停顿。
        同时断言跳过可解除该分页停顿。
        """
        for state in ("flowing", "hold", "choose", "text", "wait"):
            for view in ("follow", "browsing"):
                for cols, rows in ((10, 3), (4, 5)):
                    with self.subTest(
                        state=state, view=view, size=(cols, rows)
                    ):
                        rig = Rig(state, view)
                        queued = len(rig.pager.queue) + (
                            state not in ("flowing", "hold")
                        )
                        rig.size(cols, rows)
                        self.assert_rig(rig, ("hold_page", view, queued, True))
                        self.assertEqual(
                            rig.sheet.shown, (view, True, True, True)
                        )
                        self.assertFalse(rig.gate.armed)
                        rig.pager.skip()
                        self.assertNotEqual(
                            rig.gate.attention.attention, "hold_page"
                        )

    def test_hold_queues_stream_items_until_continue(self) -> None:
        """
        断言分页停顿期间后续文本、跳过开关、清屏与选项请求按序排队，期间的输入应答被忽略。
        连续继续后各队列项按序推进，直至清屏并激活选项请求。
        """
        stream = [
            RenderChunk("s", 3, (TextOp(doc("f")), TextOp(LONG + "\n"))),
            SkipPauses("s", 4, True),
            SkipPauses("s", 5, False),
            Clear("s", 6, "screen"),
            CHOOSE,
        ]
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig("hold", view)
                before = rig.gate.attention
                rig.pager.receive(stream)
                rig.pager.answer("1", "keyboard")
                rig.pager.scroll(view == "follow")
                self.assert_rig(rig, ("hold_page", view, 6, True), doc("abcd"))
                self.assertIs(rig.gate.attention, before)
                if view == "browsing":
                    rig.pager.proceed()
                    self.assert_rig(rig, ("hold_page", "follow", 6, True))
                    self.assertEqual(rig.gate.attention.seq, before.seq)
                rig.pager.proceed()
                self.assert_rig(
                    rig, ("hold_page", "follow", 5, True), doc("abcdef")
                )
                rig.pager.proceed()
                self.assert_rig(rig, ("hold_page", "follow", 4, True))
                self.assertEqual(rig.sheet.shown, ("follow", True, True, True))
                rig.pager.proceed()
                self.assert_rig(rig, ("hold_page", "follow", 4, True))
                rig.pager.proceed()
                self.assert_rig(
                    rig, ("awaiting_backend", "follow", 0, False), ""
                )
                self.assertEqual(rig.gate.attention.seq, before.seq + 4)
                self.assertFalse(rig.gate.skip_requested)
                rig.pager.answer("1", "keyboard")
                self.assertEqual(rig.sent, [SubmitChoice(1, 1, "1")])
                self.assert_rig(rig, ("flowing", "follow", 0, False))
                rig = Rig("hold", view)
                rig.pager.receive(stream)
                rig.pager.resize(1, 1)
                self.assert_rig(rig, ("hold_page", view, 6, True))
                rig.pager.scroll(True)
                rig.pager.proceed()
                self.assert_rig(
                    rig, ("awaiting_backend", "follow", 0, False), ""
                )

    def test_skip_releases_a_hold_in_stream_order(self) -> None:
        """断言分页停顿期间右键跳过会按流顺序冲刷队列，自动跳过可跳过暂停并停在后续选项请求处。"""
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig("hold", view)
                seq = rig.gate.attention.seq
                rig.out(LONG, "f")
                rig.pager.receive(
                    [WAIT, RenderChunk("s", 3, (TextOp(doc("g")),)), CHOOSE]
                )
                rig.pager.skip()
                self.assertEqual(rig.sent, [Continue(1, 1, skip_pauses=True)])
                self.assert_rig(rig, ("awaiting_backend", "follow", 0, False))
                self.assertTrue(rig.sheet.text.endswith(doc("fg")))
                self.assertFalse(rig.gate.skip_requested)
                self.assertEqual(rig.gate.attention.seq, seq + 2)

    def test_growth_releases_a_hold_that_now_fits(self) -> None:
        """
        断言分页停顿期间仅加宽不足以容纳时不解除停顿。
        增高后若待放行内容已能容纳则立即提交并恢复流式状态。
        """
        for view in ("follow", "browsing"):
            with self.subTest(view):
                rig = Rig("hold", view)
                rig.size(20, 5)
                self.assert_rig(rig, ("hold_page", view, 1, True))
                rig.size(10, 6)
                self.assert_rig(rig, ("flowing", view, 0, True), doc("abcde"))

    def test_awaiting_queues_trailing_stream_items(self) -> None:
        """
        断言三类请求就绪期间后续输出、跳过开关、暂停与清屏均排在队列中。
        同时断言尺寸变化与滚动不会破坏已就绪请求。
        """
        trail = [SkipPauses("s", 4, True), WAIT, Clear("s", 5, "screen")]
        for state in ("choose", "text", "wait"):
            for view in ("follow", "browsing"):
                with self.subTest(state=state, view=view):
                    rig = Rig(state, view)
                    before = rig.gate.attention
                    rig.out("d", LONG)
                    rig.pager.receive(trail)
                    rig.pager.resize(1, 1)
                    rig.size(10, 5)
                    rig.size(10, 8)
                    rig.pager.scroll(view == "follow")
                    self.assert_rig(
                        rig, ("awaiting_backend", view, 4, True), doc("abc")
                    )
                    self.assertIs(rig.gate.attention, before)
                    self.assertTrue(rig.gate.armed)
                    shown = rig.sheet.shown or ("", False, False, False)
                    self.assertEqual(shown[2], state == "wait")

    def test_exit_and_takeover_close_from_every_state(self) -> None:
        """
        断言流式、分页停顿与等待请求下收到 `Exit` 或调用 `close` 均立即进入 `closed`、
        清空队列并关闭表面。进入终态后任意后续输入均无效。
        """
        for state in ("flowing", "hold", "choose", "wait"):
            for view in ("follow", "browsing"):
                for close in ("exit", "takeover"):
                    with self.subTest(state=state, view=view, close=close):
                        rig = Rig(state, view)
                        rig.out("x")
                        rig.pager.resize(1, 1)
                        before = rig.gate.attention
                        if close == "exit":
                            rig.pager.receive([Exit("s", 9, "normal"), CHOOSE])
                        else:
                            rig.pager.close()
                        now = rig.gate.attention
                        self.assertEqual(
                            (now.attention, now.version),
                            ("closed", before.version + 1),
                        )
                        self.assertEqual(
                            (len(rig.pager.queue), rig.pager.room()), (0, 0)
                        )
                        self.assertTrue(rig.sheet.closed)
                        text = rig.sheet.text
                        for act in _inputs(rig):
                            act()
                        self.assertIs(rig.gate.attention, now)
                        self.assertEqual((rig.sheet.text, rig.sent), (text, []))
                        self.assertEqual(len(rig.pager.queue), 0)

    def test_clear_with_a_confirmed_page_returns_to_follow(self) -> None:
        """断言浏览态且当前页已确认时收到清屏事件会清空文本、切回跟随模式并保持原注意力投影不变。"""
        rig = Rig(view="browsing")
        rig.pager.skip()
        rig.pager.scroll(False)
        before = rig.gate.attention
        rig.pager.receive([Clear("s", 4, "screen")])
        self.assert_rig(rig, ("flowing", "follow", 0, False), "")
        self.assertIs(rig.gate.attention, before)

    def test_attach_replays_confirmed_history_and_arms_the_request(
        self,
    ) -> None:
        """断言 `attach` 直接提交超页历史并记为已读，关闭被非暂停请求覆盖的跳过开关并激活挂起选项请求。"""
        rig = Rig()
        chunk = RenderChunk("s", 1, (TextOp(LONG * 3 + "\n"),))
        rig.pager.attach(AttachmentSnapshot("s", 1, 1, (chunk,), CHOOSE, True))
        self.assert_rig(rig, ("awaiting_backend", "follow", 0, False))
        self.assertEqual(
            (rig.sheet.focus, rig.gate.skip_requested), ([True], False)
        )

    def test_queue_is_bounded_while_holding(self) -> None:
        """断言分页停顿期间 `room` 随队列填充递减，队列达到 `QUEUE_LIMIT` 上限时返回 0。"""
        rig = Rig("hold")
        self.assertEqual(rig.pager.room(), QUEUE_LIMIT - 1)
        rig.pager.receive([SkipPauses("s", 9, False)] * rig.pager.room())
        self.assertEqual(rig.pager.room(), 0)

    def test_continue_walks_a_multi_screen_page_one_screen_at_a_time(
        self,
    ) -> None:
        """
        断言窗口变矮或恢复有效尺寸产生多屏超页后，每次继续按一屏推进页首并使 `seq` 加一。
        余下内容缩至一屏内时视图转为末尾对齐，再次继续后激活挂起的选项请求。
        右键跳过则直接确认全部未读内容并解除停顿。
        """
        for cause in ("shrink", "fallback"):
            with self.subTest(cause):
                rig = Rig()
                rig.pager.resize(1, 1)
                rig.out(*"defghijklmnopqr")
                rig.pager.receive([CHOOSE])
                rig.size(10, 5 if cause == "fallback" else 8)
                if cause == "shrink":
                    rig.size(10, 5)
                tops, views = [], []
                while rig.gate.attention.attention == "hold_page":
                    seq = rig.gate.attention.seq
                    views.append(rig.sheet.shown)
                    tops.append(rig.sheet.text[rig.sheet.page])
                    rig.pager.proceed()
                    self.assertEqual(rig.gate.attention.seq, seq + 1)
                self.assertEqual(tops, ["a", "f", "k", "p"])
                self.assertEqual(
                    views,
                    [("follow", True, True, True)] * 3
                    + [("follow", False, True, True)],
                )
                self.assert_rig(rig, ("awaiting_backend", "follow", 0, False))
                rig = Rig()
                rig.pager.resize(1, 1)
                rig.out(*"defghijklmnopqr")
                rig.size(10, 5)
                rig.pager.skip()
                self.assert_rig(rig, ("flowing", "follow", 0, False))

    def test_screen_clear_waits_for_the_unread_page(self) -> None:
        """
        断言存在未读内容且尺寸有效时，清屏事件先触发分页停顿，待继续后再清屏并激活后续选项。
        同时断言开启跳过、无未读内容或尺寸无效时，清屏立即执行且不触发停顿。
        """
        clear = Clear("s", 4, "screen")
        rig = Rig()
        rig.out("d")
        rig.pager.receive([clear, CHOOSE])
        self.assert_rig(rig, ("hold_page", "follow", 2, True), doc("abcd"))
        self.assertEqual(rig.sheet.shown, ("follow", False, True, False))
        rig.pager.proceed()
        self.assert_rig(rig, ("awaiting_backend", "follow", 0, False), "")
        for setup in ("skip", "read", "fallback"):
            with self.subTest(setup):
                rig = Rig()
                if setup == "skip":
                    rig.pager.skip()
                elif setup == "read":
                    rig.pager.proceed()
                else:
                    rig.pager.resize(1, 1)
                rig.pager.receive([clear])
                self.assertEqual(rig.sheet.text, "")
                self.assertNotEqual(rig.gate.attention.attention, "hold_page")

    def test_idle_continue_and_empty_page_resize_change_nothing(self) -> None:
        """
        断言无未读内容且未分页停顿时，再次继续不会改变注意力投影。
        同时断言无未读内容时将阅读区缩至小于单行高度，不会触发分页停顿或收回已就绪的选项请求。
        """
        rig = Rig()
        rig.pager.proceed()
        before = rig.gate.attention
        rig.pager.proceed()
        self.assertIs(rig.gate.attention, before)
        rig.pager.receive([CHOOSE])
        armed = rig.gate.attention
        rig.pager.resize(100, 5)
        rig.pager.resize(100, 3)
        self.assertIs(rig.gate.attention, armed)
        self.assertTrue(rig.gate.armed)

    def test_take_line_splits_at_line_ends_and_control_ops(self) -> None:
        """断言 `take_line` 在文本换行符、带换行按钮及样式等控制操作边界处按序切出单个分页单元。"""
        style = StyleDefOp("t", "#fff", "#000", "f", 10, False, False, False)
        button = ButtonOp("[1]\n", "1")
        ops = (
            TextOp("a"),
            TextOp("b\nc\n", ("t",)),
            style,
            button,
            TextOp("d"),
        )
        first, rest = take_line(ops)
        self.assertEqual(first, (TextOp("a"), TextOp("b\n", ("t",))))
        self.assertEqual(
            take_line(rest),
            ((TextOp("c\n", ("t",)),), (style, button, TextOp("d"))),
        )
        self.assertEqual(
            take_line((style, button, TextOp("d"))),
            ((style,), (button, TextOp("d"))),
        )
        self.assertEqual(
            take_line((button, TextOp("d"))), ((button,), (TextOp("d"),))
        )
        self.assertEqual(take_line((TextOp("d"),)), ((TextOp("d"),), ()))


def _inputs(rig: Rig) -> list:
    pager = rig.pager
    replay = (RenderChunk("s", 1, (TextOp("old\n"),)),)
    return [
        lambda: rig.out("late"),
        lambda: pager.receive(
            [CHOOSE, SkipPauses("s", 9, True), Clear("s", 9, "screen")]
        ),
        pager.proceed,
        lambda: pager.answer("1", "keyboard"),
        pager.skip,
        lambda: pager.resize(100, 100),
        lambda: pager.resize(1, 1),
        lambda: pager.scroll(False),
        lambda: pager.scroll(True),
        lambda: pager.attach(AttachmentSnapshot("s", 1, 1, replay, WAIT, True)),
        pager.close,
        pager.present,
    ]
