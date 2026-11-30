"""
`Pager` 后端请求就绪阶段单元测试。
验证等待后端应答期间事件排队、分类提交、隐藏恢复分页、右键跳过与关闭行为。
"""

from Script.Frontend.Tk.gate import Armed, Closed, HoldPage, Settling, Streaming
from Script.Protocol import (
    BackendEvent,
    AttentionProjection,
    Continue,
    SkipPauses,
    SubmitChoice,
    SubmitText,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    PAUSE,
    TEXT,
    Rig,
    armed,
    clear,
    panel,
    story,
)


class BackendWaitTest(FastTestCase):
    """验证 `Pager` 在 `Armed` 后端请求阶段处理队列、应答与恢复分页规则的测试类。"""

    def assert_queued(self, *events: BackendEvent) -> None:
        """断言三类就绪后端请求收到指定事件时仅入队且不改动画面或投影。"""
        for request in (PAUSE, CHOOSE, TEXT):
            rig = armed(request)
            before, shown = rig.gate.attention, rig.surface.shown()
            rig.send(*events)
            self.assertEqual(rig.gate.phase, Armed(request))
            self.assertEqual(rig.surface.shown(), shown)
            self.assertEqual(rig.queued(), len(events))
            self.assertIs(rig.gate.attention, before)

    def test_narrative_waits_behind_the_request(self) -> None:
        """断言后端请求就绪期间到达的叙事块排在队列中等待。"""
        self.assert_queued(story(1, "late"))

    def test_panel_waits_behind_the_request(self) -> None:
        """断言后端请求就绪期间到达的面板块排在队列中等待。"""
        self.assert_queued(panel(3))

    def test_clear_waits_behind_the_request(self) -> None:
        """断言后端请求就绪期间到达的清屏事件排在队列中等待。"""
        self.assert_queued(clear())

    def test_request_waits_behind_the_request(self) -> None:
        """断言后端请求就绪期间到达的后续请求排在队列中等待。"""
        self.assert_queued(PAUSE)

    def test_skip_policy_waits_behind_the_request(self) -> None:
        """断言后端请求就绪期间到达的跳过开关事件排在队列中等待。"""
        self.assert_queued(SkipPauses("s", 5, True))

    def test_continue_answers_a_wait(self) -> None:
        """断言就绪暂停下继续会提交应答并消费队列，拒绝、失控及非暂停请求均按规则处理。"""
        rig = armed(PAUSE).send(story(2, "after"))
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.port.sent, [Continue(1, 7)])
        self.assertEqual(rig.surface.unread(), ["after 0\n", "after 1\n"])
        self.assertEqual(
            rig.gate.attention, AttentionProjection(2, "flowing", None, 1, ())
        )
        stale = armed(PAUSE).send(story(1, "after"))
        stale.port.accept = False
        self.assertFalse(stale.pager.proceed())
        self.assertIsInstance(stale.gate.phase, Streaming)
        self.assertEqual(stale.surface.shown()[-1], "after 0\n")
        taken = armed(PAUSE)
        taken.port.accept = taken.port.owner = False
        taken.pager.proceed()
        self.assertEqual((type(taken.gate.phase), taken.closes), (Closed, 1))
        for request in (CHOOSE, TEXT):
            rig = armed(request)
            self.assertFalse(rig.pager.proceed())
            self.assertEqual(
                (rig.gate.phase, rig.port.sent), (Armed(request), [])
            )

    def test_continue_after_reopen_recovers_into_a_page(self) -> None:
        """断言隐藏期间就绪的暂停在窗口重新可见后经继续或 `tick` 恢复为翻页停顿。"""
        rig = Rig(h=None).send(story(25), PAUSE)
        rig.settle()
        self.assertEqual(rig.gate.attention.request_kind, "wait")
        rig.surface.h = 100
        self.assertFalse(rig.pager.proceed())
        self.assertEqual(rig.port.sent, [])
        self.assertEqual(
            (rig.gate.phase, rig.surface.top), (Settling(2, HoldPage()), 0)
        )
        ticked = Rig(h=None).send(story(25), PAUSE)
        ticked.settle()
        ticked.pager.tick()
        self.assertEqual(ticked.gate.phase, Armed(PAUSE))
        ticked.surface.h = 100
        ticked.pager.tick()
        self.assertTrue(ticked.gate.holding)
        shown = Rig().send(story(5), PAUSE)
        shown.settle()
        shown.pager.tick()
        self.assertTrue(shown.pager.proceed())
        self.assertEqual(shown.port.sent, [Continue(1, 7)])

    def test_reopen_with_one_page_of_unread_answers_at_once(self) -> None:
        """断言隐藏期间积压超预算但未超整页的剧情与暂停在重现后保持就绪，单次继续直接提交应答。"""
        rig = Rig(h=None).send(story(9), PAUSE)
        rig.settle()
        rig.surface.h = 100
        rig.pager.tick()
        self.assertEqual(
            (rig.gate.phase, rig.surface.top), (Armed(PAUSE), None)
        )
        self.assertTrue(rig.pager.proceed())
        self.assertEqual(rig.port.sent, [Continue(1, 7)])

    def test_answer_by_request_kind(self) -> None:
        """断言 `Choose`、`InputText` 与 `Pause` 按各自校验规则提交应答并处理拒绝与失控。"""
        rig = armed(CHOOSE).send(story(2, "after"))
        self.assertFalse(rig.pager.answer("", "keyboard"))
        self.assertTrue(rig.pager.answer("2", "button"))
        self.assertEqual(rig.port.sent, [SubmitChoice(1, 9, "2", "button")])
        self.assertEqual(rig.surface.unread(), ["after 0\n", "after 1\n"])
        text = armed(TEXT)
        self.assertFalse(text.pager.answer("123456789", "keyboard"))
        self.assertTrue(text.pager.answer("abc", "keyboard"))
        self.assertEqual(text.port.sent, [SubmitText(1, 10, "abc")])
        wait = armed(PAUSE)
        self.assertFalse(wait.pager.answer("abc", "keyboard"))
        self.assertEqual((wait.gate.phase, wait.port.sent), (Armed(PAUSE), []))
        self.assertTrue(wait.pager.answer("", "keyboard"))
        self.assertEqual(wait.port.sent, [Continue(1, 7)])
        stale = armed(CHOOSE)
        stale.port.accept = False
        self.assertFalse(stale.pager.answer("1", "keyboard"))
        self.assertEqual(stale.gate.attention.attention, "flowing")
        taken = armed(TEXT)
        taken.port.accept = taken.port.owner = False
        taken.pager.answer("abc", "keyboard")
        self.assertEqual(taken.gate.attention.attention, "closed")

    def test_player_skip_on_an_armed_request(self) -> None:
        """断言就绪暂停右键跳过会连续跳过后续暂停，选择与文本请求忽略右键，失控时关闭。"""
        rig = armed(PAUSE).send(PAUSE)
        rig.pager.skip()
        self.assertEqual(rig.port.sent, [Continue(1, 7, skip_pauses=True)] * 2)
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertEqual(rig.gate.attention.seq, 2)
        for request in (CHOOSE, TEXT):
            choice = armed(request)
            before = choice.gate.attention
            choice.pager.skip()
            self.assertFalse(choice.gate.skip_requested)
            self.assertIs(choice.gate.attention, before)
        taken = armed(PAUSE)
        taken.port.accept = taken.port.owner = False
        taken.pager.skip()
        self.assertEqual(taken.gate.attention.attention, "closed")

    def test_stale_repaint_keeps_the_request(self) -> None:
        """断言后端请求就绪后收到旧编号重绘返回 False 且保持当前投影不变。"""
        rig = armed(CHOOSE)
        before = rig.gate.attention
        self.assertFalse(rig.pager.settled(rig.surface.gens[-1]))
        self.assertIs(rig.gate.attention, before)

    def test_scroll_anchor_while_awaiting(self) -> None:
        """断言常规后端请求就绪时保持页偏移为 None、不显示翻页提示且保留未读内容。"""
        rig = armed(PAUSE)
        self.assertEqual((rig.surface.top, rig.surface.cue), (None, False))
        self.assertEqual(
            rig.surface.unread(), ["line 0\n", "line 1\n", "line 2\n"]
        )

    def test_close_while_awaiting(self) -> None:
        """断言后端请求就绪期间关闭会清空队列、发布 `closed` 投影并拒绝后续提交。"""
        rig = armed(CHOOSE).send(story(2))
        rig.pager.close()
        self.assertEqual(rig.gate.attention.attention, "closed")
        self.assertEqual(rig.gate.attention.version, 2)
        self.assertEqual((rig.closes, rig.queued(), rig.port.sent), (1, 0, []))
        self.assertFalse(rig.pager.answer("1", "keyboard"))
