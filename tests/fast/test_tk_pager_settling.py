"""
`Pager` 等待重绘阶段单元测试。
验证等待重绘期间事件排队、重绘前丢弃输入、右键跳过、隐藏恢复分页与关闭退役编号。
"""

from Script.Frontend.Tk.gate import Armed, Closed, HoldPage, Settling, Streaming
from Script.Protocol import (
    BackendEvent,
    AttentionProjection,
    Continue,
    SkipPauses,
    SubmitChoice,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    LOCKED,
    PAUSE,
    Rig,
    clear,
    held,
    panel,
    story,
    waiting,
)

FLOWING = AttentionProjection(0, "flowing", None, 0, ())
"""等待重绘阶段保持不变的默认 `flowing` 注意力投影样本。"""


def fenced() -> list[Rig]:
    """构造翻页停顿、`Pause` 与 `Choose` 三类等待重绘夹具列表。"""
    return [held(), waiting(PAUSE), waiting(CHOOSE)]


class SettlingTest(FastTestCase):
    """验证 `Pager` 在 `Settling` 阶段对队列、输入、重绘信号与关闭处理规则的测试类。"""

    def assert_queued(self, *events: BackendEvent) -> None:
        """断言三类等待重绘夹具收到指定事件后均仅入队而不绘制或改变阶段。"""
        for rig in fenced():
            phase, shown, queued = (
                rig.gate.phase,
                rig.surface.shown(),
                rig.queued(),
            )
            rig.send(*events)
            self.assertIs(rig.gate.phase, phase)
            self.assertEqual(rig.surface.shown(), shown)
            self.assertEqual(rig.queued(), queued + len(events))
            self.assertEqual(rig.gate.attention, FLOWING)

    def test_narrative_waits_in_the_queue(self) -> None:
        """断言等待重绘期间到达的叙事块留在队列中等待。"""
        self.assert_queued(story(1, "late"))

    def test_panel_waits_in_the_queue(self) -> None:
        """断言等待重绘期间到达的面板块留在队列中等待。"""
        self.assert_queued(panel(3))

    def test_clear_waits_in_the_queue(self) -> None:
        """断言等待重绘期间到达的清屏事件留在队列中等待。"""
        self.assert_queued(clear())

    def test_request_waits_in_the_queue(self) -> None:
        """断言等待重绘期间到达的新后端请求留在队列中等待。"""
        self.assert_queued(LOCKED)

    def test_skip_policy_waits_in_the_queue(self) -> None:
        """断言等待重绘期间到达的跳过开关事件留在队列中且暂不生效。"""
        self.assert_queued(SkipPauses("s", 5, True))
        for rig in fenced():
            rig.send(SkipPauses("s", 5, True))
            self.assertFalse(rig.gate.skip_requested)

    def test_continue_before_the_repaint_is_dropped(self) -> None:
        """断言重绘完成前调用 `proceed` 返回 False 且不改变阶段或投影。"""
        for rig in fenced():
            phase = rig.gate.phase
            self.assertFalse(rig.pager.proceed())
            self.assertIs(rig.gate.phase, phase)
            self.assertEqual((rig.port.sent, rig.gate.attention), ([], FLOWING))

    def test_answer_before_the_repaint_is_dropped(self) -> None:
        """断言重绘完成前调用 `answer` 返回 False 且不提交应答。"""
        for rig in fenced():
            self.assertFalse(rig.pager.answer("1", "button"))
            self.assertFalse(rig.pager.answer("", "keyboard"))
            self.assertEqual((rig.port.sent, rig.gate.attention), ([], FLOWING))

    def test_player_skip_releases_a_settling_page(self) -> None:
        """断言等待重绘的翻页停顿收到右键跳过后立即放行并绘制队列剩余内容。"""
        rig = held()
        rig.pager.skip()
        self.assertTrue(rig.gate.skip_requested)
        self.assertIsInstance(rig.gate.phase, Streaming)
        self.assertEqual(
            (len(rig.surface.shown()), rig.surface.unread()), (15, [])
        )
        self.assertEqual(
            rig.gate.attention, AttentionProjection(1, "flowing", None, 1, ())
        )
        self.assertEqual(rig.port.sent, [])

    def test_player_skip_on_a_settling_wait(self) -> None:
        """断言等待重绘的暂停、不可跳过暂停、选择请求及失控端口下右键跳过的行为。"""
        rig = waiting(PAUSE).send(story(2, "after"))
        rig.pager.skip()
        self.assertEqual(rig.port.sent, [Continue(1, 7, skip_pauses=True)])
        self.assertEqual(
            (rig.surface.shown()[-1], rig.surface.unread()), ("after 1\n", [])
        )
        self.assertEqual(rig.gate.attention.seq, 1)
        locked = waiting(LOCKED)
        locked.pager.skip()
        self.assertTrue(locked.gate.skip_requested)
        self.assertEqual(
            (locked.gate.phase, locked.port.sent), (Settling(1, LOCKED), [])
        )
        choice = waiting(CHOOSE)
        choice.pager.skip()
        self.assertFalse(choice.gate.skip_requested)
        self.assertEqual(choice.gate.phase, Settling(1, CHOOSE))
        taken = waiting(PAUSE)
        taken.port.accept = taken.port.owner = False
        taken.pager.skip()
        self.assertIsInstance(taken.gate.phase, Closed)

    def test_matching_repaint_arms_and_stale_repaint_is_ignored(self) -> None:
        """断言旧编号重绘被忽略，匹配编号重绘使三类等待项就绪并按需显示翻页提示。"""
        expected = [
            AttentionProjection(1, "hold_page", None, 0, ("continue",)),
            AttentionProjection(
                1, "awaiting_backend", "wait", 0, ("continue",)
            ),
            AttentionProjection(1, "awaiting_backend", "choose", 0, ("1", "2")),
        ]
        for rig, attention in zip(fenced(), expected, strict=True):
            gen = rig.surface.gens[-1]
            self.assertFalse(rig.pager.settled(gen - 1))
            self.assertEqual(rig.gate.attention, FLOWING)
            self.assertTrue(rig.pager.settled(gen))
            self.assertEqual(rig.gate.attention, attention)
            self.assertEqual(
                rig.surface.cue, attention.attention == "hold_page"
            )

    def test_repaint_after_reopen_recovers_into_a_page(self) -> None:
        """断言隐藏期间挂起的暂停在恢复可见后重绘时先转为逐页翻页停顿再进入就绪。"""
        rig = Rig(h=None).send(story(25), PAUSE)
        self.assertEqual(rig.gate.phase, Settling(1, PAUSE))
        rig.surface.h = 100
        before = rig.gate.attention.version
        self.assertFalse(rig.settle())
        self.assertEqual(rig.gate.attention.version, before + 1)
        self.assertEqual(
            (rig.gate.phase, rig.queued()), (Settling(2, HoldPage()), 1)
        )
        self.assertEqual(rig.surface.top, 0)
        rig.settle()
        self.assertEqual(rig.gate.attention.attention, "hold_page")
        for top in (100, 200):
            rig.pager.proceed()
            self.assertEqual(rig.surface.top, top if top < 200 else None)
            rig.settle()
        self.assertEqual(rig.gate.phase, Armed(PAUSE))
        self.assertEqual(rig.port.sent, [])
        rig.pager.proceed()
        self.assertEqual(rig.port.sent, [Continue(1, 7)])

    def test_scroll_anchor_while_settling(self) -> None:
        """断言等待重绘阶段常规等待与刚好填满页的停顿均不固定页偏移或显示提示。"""
        for rig in fenced():
            self.assertEqual((rig.surface.top, rig.surface.cue), (None, False))
        tall = Rig().send(story(3), story(30, "tall"))
        self.assertTrue(tall.gate.holding)
        self.assertEqual(tall.surface.top, None)

    def test_close_retires_the_fence(self) -> None:
        """断言等待重绘阶段关闭后原重绘代次编号失效且后续重绘信号被忽略。"""
        for rig in fenced():
            gen = rig.surface.gens[-1]
            rig.pager.close()
            closed = rig.gate.attention
            self.assertEqual((closed.attention, closed.version), ("closed", 1))
            self.assertFalse(rig.pager.settled(gen))
            self.assertIs(rig.gate.attention, closed)
            self.assertEqual((rig.closes, rig.queued()), (1, 0))

    def test_answer_after_the_repaint_goes_through(self) -> None:
        """断言重绘完成进入就绪后提交有效选择应答被端口正常接受。"""
        rig = waiting(CHOOSE)
        rig.settle()
        self.assertTrue(rig.pager.answer("2", "button"))
        self.assertEqual(rig.port.sent, [SubmitChoice(1, 9, "2", "button")])
