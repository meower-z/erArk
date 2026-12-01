"""
`Pager` 流式阶段与关闭终态单元测试。
覆盖流式入队、超页停顿、面板与清屏停顿、请求处理、附着回放及关闭后丢弃全部输入。
"""

from Script.Frontend.Tk.gate import Closed, HoldPage, Settling, Streaming
from Script.Protocol import (
    AttachmentSnapshot,
    AttentionProjection,
    BgColorOp,
    Continue,
    ImageBatchOp,
    ImageOp,
    NarrativeChunk,
    SkipPauses,
    SyncPanel,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    PAUSE,
    TEXT,
    Rig,
    clear,
    grow,
    narrative,
    panel,
    story,
)

FLOWING = AttentionProjection(0, "flowing", None, 0, ())
"""分页器初始的默认 `flowing` 注意力投影样本。"""


class StreamingTest(FastTestCase):
    """验证 `Pager` 在 `Streaming` 阶段处理叙事、面板、清屏、请求与控制事件的测试类。"""

    def test_fitting_story_streams_without_a_hold(self) -> None:
        """断言未超页剧情与纯空白文本均直接流式绘制而不触发翻页停顿。"""
        rig = Rig().send(story(3))
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertEqual(
            rig.surface.unread(), ["line 0\n", "line 1\n", "line 2\n"]
        )
        self.assertEqual((rig.queued(), rig.surface.gens), (0, []))
        self.assertEqual(rig.gate.attention, FLOWING)
        blank = Rig().send(narrative(BgColorOp("#000"), TextOp("\n\n\n")))
        self.assertIsInstance(blank.gate.phase, Streaming)
        self.assertEqual((blank.surface.unread(), blank.surface.p), ([], 3))

    def test_skip_or_hidden_window_streams_every_line(self) -> None:
        """断言开启跳过开关或窗口不可见时连续剧情逐行绘制且不触发停顿。"""
        rig = Rig().send(SkipPauses("s", 1, True), story(30))
        self.assertEqual(
            (len(rig.surface.shown()), rig.surface.unread()), (30, [])
        )
        hidden = Rig(h=None).send(story(30))
        self.assertIsInstance(hidden.gate.phase, Streaming)
        self.assertEqual(len(hidden.surface.unread()), 30)

    def test_page_budget_keeps_a_floor_within_the_page(self) -> None:
        """断言 `page_budget` 对样本页高返回预期预算，且在 1 至 2000 像素内不小于 1 且不超过页高。"""
        from Script.Frontend.Tk.paging import page_budget

        self.assertEqual(
            [page_budget(h) for h in (1, 2, 100, 650, 920)],
            [1, 1, 85, 552, 782],
        )
        self.assertTrue(all(1 <= page_budget(h) <= h for h in range(1, 2001)))

    def test_paragraph_that_overflows_waits_whole_at_the_queue_head(
        self,
    ) -> None:
        """断言超出页面填充预算的下一段整段留在队头等待，同一批内无空行的多行整段绘制后再按超页规则停顿。"""
        rig = Rig().send(story(8)).send(story(7, "more"))
        self.assertEqual(rig.surface.shown()[-1], "line 7\n")
        self.assertEqual((rig.surface.span(), rig.queued()), (80, 1))
        self.assertEqual(rig.gate.phase, Settling(1, HoldPage()))
        self.assertEqual(rig.gate.attention, FLOWING)
        self.assertEqual(rig.surface.top, None)
        whole = Rig().send(story(15))
        self.assertEqual(len(whole.surface.unread()), 15)
        self.assertEqual((whole.gate.holding, whole.surface.top), (True, 0))

    def test_oversized_unit_or_style_growth_holds_after_commit(self) -> None:
        """断言单条超页内容与样式放大超页在绘制后停顿，且超大空白行不触发停顿。"""
        rig = Rig().send(narrative(ImageOp("tall"), TextOp("beside\n")))
        self.assertEqual(rig.surface.shown(), ["<tall>beside\n"])
        self.assertTrue(rig.gate.holding)
        self.assertEqual(rig.surface.top, 0)
        grown = Rig().send(story(6), narrative(grow(20)))
        self.assertTrue(grown.gate.holding)
        self.assertEqual(grown.surface.span(), 120)
        blank = Rig().send(narrative(TextOp("\n", ("huge",))), story(2))
        self.assertIsInstance(blank.gate.phase, Streaming)
        self.assertEqual(blank.surface.unread(), ["line 0\n", "line 1\n"])

    def test_unit_past_the_budget_within_the_page_holds_once(self) -> None:
        """断言高于页面填充预算但未超页的单元接请求时直接进入重绘，接后续剧情时先翻页停顿一次。"""
        wide = narrative(ImageBatchOp(("a", "b", "c")))
        for request in (PAUSE, CHOOSE):
            rig = Rig().send(wide, request)
            self.assertEqual(rig.gate.phase, Settling(1, request))
            self.assertEqual((rig.surface.span(), rig.surface.top), (90, None))
        rig = Rig().send(story(9)).send(story(2, "after"))
        self.assertEqual(rig.gate.phase, Settling(1, HoldPage()))
        self.assertEqual(len(rig.surface.unread()), 9)
        self.assertEqual(rig.surface.top, None)
        rig.settle()
        rig.pager.proceed()
        self.assertEqual(rig.surface.unread(), ["after 0\n", "after 1\n"])

    def test_panel_after_unread_story_holds_once(self) -> None:
        """断言未读剧情之后的面板先停顿一次，继续后整块绘制而不触发分页。"""
        rig = Rig().send(story(3), panel(3), panel(200, 3))
        self.assertTrue(rig.gate.holding)
        self.assertEqual(rig.queued(), 2)
        self.assertFalse(
            any(row.startswith("header") for row in rig.surface.shown())
        )
        rig.settle()
        self.assertTrue(rig.pager.proceed())
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertTrue(rig.surface.shown()[-1].endswith("[202]\n"))
        self.assertEqual((rig.surface.unread(), len(rig.surface.gens)), ([], 1))

    def test_panel_without_unread_story_draws_at_once(self) -> None:
        """断言紧接面板、空白文本、开启跳过或隐藏窗口时的面板立即绘制不停顿。"""
        for rig in (
            Rig().send(panel(2), panel(200, 2)),
            Rig().send(narrative(TextOp("\n\n")), panel(2)),
            Rig().send(SkipPauses("s", 1, True), story(3), panel(2)),
            Rig(h=None).send(story(30), panel(2)),
        ):
            self.assertIsInstance(rig.gate.phase, Streaming)
            self.assertEqual((rig.surface.unread(), rig.surface.gens), ([], []))
            self.assertIn("header\n", rig.surface.shown())

    def test_clear_screen_holds_once_over_unread_story(self) -> None:
        """断言未读剧情后的清屏先停顿一次，而面板后的清屏直接执行不停顿。"""
        rig = Rig().send(story(3), clear("input"), clear("buttons"), clear())
        self.assertTrue(rig.gate.holding)
        self.assertEqual(len(rig.surface.shown()), 3)
        self.assertNotIn("clear screen", rig.surface.log)
        rig.settle()
        rig.pager.proceed()
        self.assertEqual((rig.surface.shown(), rig.surface.p), ([], 0))
        self.assertIn("clear screen", rig.surface.log)
        quiet = Rig().send(panel(2), clear())
        self.assertIsInstance(quiet.gate.phase, Streaming)
        self.assertEqual(quiet.surface.log[-1], "clear screen")

    def test_request_reaching_the_queue_head(self) -> None:
        """断言队头请求按跳过开关、恢复可见超页与失控关闭规则分别处理。"""
        rig = Rig().send(SkipPauses("s", 1, True), story(3), PAUSE)
        self.assertEqual(rig.port.sent, [Continue(1, 7, skip_pauses=True)])
        self.assertEqual(
            rig.gate.attention, AttentionProjection(1, "flowing", None, 1, ())
        )
        normal = Rig().send(SkipPauses("s", 1, True), story(3), CHOOSE)
        self.assertFalse(normal.gate.skip_requested)
        self.assertEqual(normal.gate.phase, Settling(1, CHOOSE))
        self.assertEqual(normal.surface.gens, [1])
        hidden = Rig(h=None).send(story(15))
        hidden.surface.h = 100
        hidden.send(TEXT)
        self.assertEqual(
            (hidden.gate.phase, hidden.queued()), (Settling(1, HoldPage()), 1)
        )
        taken = Rig().send(SkipPauses("s", 1, True))
        taken.port.accept = taken.port.owner = False
        taken.send(PAUSE)
        self.assertIsInstance(taken.gate.phase, Closed)
        self.assertEqual(taken.closes, 1)

    def test_skip_policy_updates_in_stream_order(self) -> None:
        """断言 `SkipPauses` 与 `SyncPanel` 按事件流顺序切换跳过开关并影响后续分页。"""
        rig = Rig().send(story(3), SkipPauses("s", 2, True))
        self.assertTrue(rig.gate.skip_requested)
        self.assertEqual(rig.surface.unread(), [])
        rig.send(SyncPanel("s", 3, 1, "pick"), story(15))
        self.assertFalse(rig.gate.skip_requested)
        self.assertTrue(rig.gate.holding)

    def test_continue_and_answer_without_a_wait_do_nothing(self) -> None:
        """断言流式阶段无挂起等待项时继续与提交应答均返回 False 且不改动状态。"""
        rig = Rig().send(story(3))
        before = rig.gate.attention
        self.assertFalse(rig.pager.proceed())
        self.assertFalse(rig.pager.answer("abc", "keyboard"))
        self.assertFalse(rig.pager.answer("", "keyboard"))
        self.assertEqual((rig.port.sent, len(rig.surface.unread())), ([], 3))
        self.assertIs(rig.gate.attention, before)

    def test_player_skip_confirms_the_page(self) -> None:
        """断言流式阶段右键跳过开启跳过开关并确认当前未读内容。"""
        rig = Rig().send(story(3))
        rig.pager.skip()
        self.assertTrue(rig.gate.skip_requested)
        self.assertEqual((rig.surface.unread(), rig.port.sent), ([], []))
        self.assertIsInstance(rig.gate.phase, Streaming)

    def test_stale_repaint_is_ignored(self) -> None:
        """断言流式阶段收到的过期重绘信号返回 False 且不改变注意力投影。"""
        rig = Rig().send(story(3))
        before = rig.gate.attention
        self.assertFalse(rig.pager.settled(1))
        self.assertIs(rig.gate.attention, before)
        self.assertIsInstance(rig.gate.phase, Streaming)

    def test_follow_anchor_aligns_the_end(self) -> None:
        """断言流式未超页与隐藏窗口时视口页偏移保持 None 且不显示翻页提示。"""
        rig = Rig().send(story(3))
        self.assertEqual((rig.surface.top, rig.surface.cue), (None, False))
        hidden = Rig(h=None).send(story(30))
        self.assertEqual(hidden.surface.top, None)

    def test_attach_replays_confirmed_history_and_trims(self) -> None:
        """断言附着回放历史投影后确认已读、执行裁剪并按快照跳过开关处理挂起暂停。"""
        rig = Rig()
        history = (
            story(30),
            clear(),
            NarrativeChunk("s", 3, (TextOp("kept\n"),)),
        )
        rig.pager.attach(AttachmentSnapshot("s", 1, 3, history, PAUSE, True))
        self.assertEqual(
            (rig.surface.shown(), rig.surface.unread()), (["kept\n"], [])
        )
        self.assertEqual(rig.surface.log[-1], "trim")
        self.assertEqual(rig.port.sent, [Continue(1, 7, skip_pauses=True)])

    def test_exit_closes_at_once(self) -> None:
        """断言收到 `Exit` 事件后立即关闭分页器、清空队列并忽略同批后续事件。"""
        from Script.Protocol import Exit

        rig = Rig().send(story(3), Exit("s", 9, "normal"), story(3, "late"))
        self.assertIsInstance(rig.gate.phase, Closed)
        self.assertEqual(
            rig.gate.attention, AttentionProjection(1, "closed", None, 0, ())
        )
        self.assertEqual((rig.closes, rig.queued()), (1, 0))


class ClosedTest(FastTestCase):
    """验证 `Pager` 关闭后对所有事件与交互调用均保持终态不变的测试类。"""

    def setUp(self) -> None:
        """构造已关闭的分页器夹具并记录关闭时的投影与已绘内容基线。"""
        super().setUp()
        self.rig = Rig().send(story(15))
        self.rig.pager.close()
        self.closed = self.rig.gate.attention
        self.shown = self.rig.surface.shown()

    def assert_unchanged(self) -> None:
        """断言关闭后投影对象、已绘内容、应答记录、关闭次数与队列均未变化。"""
        rig = self.rig
        self.assertIs(rig.gate.attention, self.closed)
        self.assertEqual(self.closed.attention, "closed")
        self.assertEqual((rig.surface.shown(), rig.port.sent), (self.shown, []))
        self.assertEqual((rig.closes, rig.queued()), (1, 0))

    def test_narrative_is_dropped(self) -> None:
        """断言关闭后到达的叙事块被直接丢弃。"""
        self.rig.send(story(3, "late"))
        self.assert_unchanged()

    def test_panel_is_dropped(self) -> None:
        """断言关闭后到达的面板块被直接丢弃。"""
        self.rig.send(panel(3))
        self.assert_unchanged()

    def test_clear_is_dropped(self) -> None:
        """断言关闭后到达的清屏事件被直接丢弃。"""
        self.rig.send(clear())
        self.assert_unchanged()

    def test_request_is_dropped(self) -> None:
        """断言关闭后到达的后端输入请求被直接丢弃。"""
        self.rig.send(PAUSE, CHOOSE)
        self.assert_unchanged()

    def test_skip_policy_is_dropped(self) -> None:
        """断言关闭后到达的跳过开关事件被丢弃且不改变跳过标志。"""
        self.rig.send(SkipPauses("s", 5, True))
        self.assertFalse(self.rig.gate.skip_requested)
        self.assert_unchanged()

    def test_continue_is_dropped(self) -> None:
        """断言关闭后调用 `proceed` 返回 False 且不改变终态。"""
        self.assertFalse(self.rig.pager.proceed())
        self.assert_unchanged()

    def test_answer_is_dropped(self) -> None:
        """断言关闭后调用 `answer` 均返回 False 且不改变终态。"""
        self.assertFalse(self.rig.pager.answer("1", "button"))
        self.assertFalse(self.rig.pager.answer("", "keyboard"))
        self.assert_unchanged()

    def test_player_skip_is_dropped(self) -> None:
        """断言关闭后调用 `skip` 不改变终态。"""
        self.rig.pager.skip()
        self.assert_unchanged()

    def test_repaint_is_dropped(self) -> None:
        """断言关闭后调用 `settled` 与 `tick` 均不改变终态。"""
        self.assertFalse(self.rig.pager.settled(1))
        self.rig.pager.tick()
        self.assert_unchanged()

    def test_scroll_anchor_is_left_alone(self) -> None:
        """断言关闭后收到事件不改动视口页偏移锚点。"""
        top = self.rig.surface.top
        self.rig.send(story(3))
        self.assertEqual(self.rig.surface.top, top)
        self.assert_unchanged()

    def test_attach_replay_is_dropped(self) -> None:
        """断言关闭后调用 `attach` 回放快照被直接忽略。"""
        history = (story(30, "replay"),)
        snapshot = AttachmentSnapshot("s", 1, 1, history, PAUSE, True)
        self.rig.pager.attach(snapshot)
        self.assert_unchanged()

    def test_close_is_idempotent(self) -> None:
        """断言重复调用 `close` 不重复触发关闭回调且保持终态不变。"""
        self.rig.pager.close()
        self.assert_unchanged()
