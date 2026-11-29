"""不依赖 Tk 的 `Presenter` 单元测试，验证文本区尺寸未知与挂起请求期间的事件排队及按序提交。"""

from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.presenter import INBOX_LIMIT, Presenter
from Script.Protocol import (
    BackendEvent,
    Choose,
    Clear,
    Pause,
    RenderChunk,
    SkipPauses,
    TextOp,
)
from tests.fast.base import FastTestCase


def chunk(seq: int) -> RenderChunk:
    """按给定事件序号构造包含单条文本指令的 `RenderChunk` 测试样本。"""
    return RenderChunk("s", seq, (TextOp(f"line {seq}\n"),))


class Rig:
    """串联 `InputGate` 与 `Presenter` 并记录已提交事件的纯 Python 测试夹具。"""

    def __init__(self) -> None:
        """初始化测试门控、已提交事件列表与绑定到 `commit` 的 `Presenter` 实例。"""
        self.gate = InputGate(1)
        self.committed: list[BackendEvent] = []
        self.presenter = Presenter(self.gate, self.commit)

    def commit(self, event: BackendEvent) -> None:
        """记录已提交事件，并把 `SkipPauses` 与 `Pause`/`Choose` 转交给门控及即时接受自动跳过应答。"""
        self.committed.append(event)
        if isinstance(event, SkipPauses):
            self.gate.observe(event)
        elif isinstance(event, Pause | Choose):
            answer = self.gate.offer(event)
            if answer is not None:
                self.gate.accepted(answer)


class PresenterTest(FastTestCase):
    """验证 `Presenter` 在尺寸未知、挂起请求阻塞、提交中途尺寸变为未知与预排跳过场景下的队列行为。"""

    def test_unknown_geometry_queues_everything_in_stream_order(self) -> None:
        """
        断言文本区尺寸未知时所有事件均滞留队列并占用剩余空间，
        尺寸已知后按流序提交至首个请求处停止，后续事件留在队列中。
        """
        rig = Rig()
        pause = Pause("s", 3, 1, 1)
        events = [chunk(1), Clear("s", 2, "screen"), pause, chunk(4)]
        rig.presenter.receive(events)
        self.assertEqual(rig.committed, [])
        self.assertEqual(rig.presenter.room(), INBOX_LIMIT - 4)
        rig.gate.set_ready(True)
        rig.presenter.reconcile()
        self.assertEqual(rig.committed, events[:3])
        self.assertIs(rig.gate.request, pause)
        self.assertEqual(rig.presenter.room(), INBOX_LIMIT - 1)

    def test_events_behind_a_request_wait_for_its_answer(self) -> None:
        """
        断言挂起请求之后的事件在其应答前持续等待，即使期间经历尺寸未知并恢复也不提前提交。
        请求被接受后推进队列，后续输出、跳过事件与暂停按序提交并完成自动跳过。
        """
        rig = Rig()
        rig.gate.set_ready(True)
        choose = Choose("s", 1, 1, 1, ("1",))
        later = [chunk(2), SkipPauses("s", 3, True), Pause("s", 4, 1, 2)]
        rig.presenter.receive([choose, *later])
        rig.gate.arm()
        armed = rig.gate.attention
        self.assertEqual(rig.committed, [choose])
        self.assertEqual(armed.attention, "awaiting_backend")
        self.assertFalse(rig.gate.skip_requested)
        rig.gate.set_ready(False)
        rig.gate.set_ready(True)
        rig.presenter.reconcile()
        self.assertEqual(rig.committed, [choose])
        rig.gate.arm()
        self.assertEqual(rig.gate.attention.request_kind, "choose")
        answer = rig.gate.submit("1", "keyboard")
        assert answer is not None
        rig.gate.accepted(answer)
        rig.presenter.reconcile()
        self.assertEqual(rig.committed, [choose, *later])
        self.assertIsNone(rig.gate.request)
        self.assertEqual(rig.gate.attention.seq, 2)
        self.assertEqual(rig.presenter.room(), INBOX_LIMIT)

    def test_unknown_geometry_stops_mid_inbox(self) -> None:
        """断言提交中途文本区尺寸变为未知时循环立即中止，尺寸恢复已知后继续按序提交剩余事件。"""
        rig = Rig()
        rig.gate.set_ready(True)
        events = [chunk(seq) for seq in range(1, 6)]

        def commit(event: BackendEvent) -> None:
            rig.committed.append(event)
            if event is events[1]:
                rig.gate.set_ready(False)

        rig.presenter = Presenter(rig.gate, commit)
        rig.presenter.receive(events)
        self.assertEqual(rig.committed, events[:2])
        rig.gate.set_ready(True)
        rig.presenter.reconcile()
        self.assertEqual(rig.committed, events)

    def test_queued_skip_answers_inside_the_reconcile(self) -> None:
        """断言预排跳过在队列推进期间直接应答可跳过暂停，后续文本与第二个暂停在同一轮内按序提交。"""
        rig = Rig()
        rig.gate.right_click()
        events = [Pause("s", 1, 1, 1), chunk(2), Pause("s", 3, 1, 2)]
        rig.presenter.receive(events)
        rig.gate.set_ready(True)
        rig.presenter.reconcile()
        self.assertEqual(rig.committed, events)
        self.assertEqual(rig.gate.attention.seq, 2)
        self.assertIsNone(rig.gate.request)
        self.assertTrue(rig.gate.skip_requested)
