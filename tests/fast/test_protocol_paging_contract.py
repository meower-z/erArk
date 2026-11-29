"""
通信协议分页停留注意力状态与控制器控制权查询契约的单元测试。
验证 Attention 字面量集合包含 "hold_page" 在内的四个状态。
验证 ThreadedUiPort.controls 在接入、接管、断连、会话结束与并发场景下的行为。
"""

from typing import get_args

from Script.Protocol import (
    Attention,
    Cancel,
    Continue,
    Pause,
    RenderChunk,
    TextOp,
    ThreadedUiPort,
)
from tests.fast.base import FastTestCase
from tests.fast.test_protocol_pending_exit import _finish_waiting
from tests.fast.test_protocol_ports import TOKEN, _blocked, _next, _start


class HoldPageAttentionTest(FastTestCase):
    """验证 Attention 字面量类型定义包含 "hold_page" 在内的四个注意力状态。"""

    def test_attention_vocabulary_keeps_states_and_adds_hold_page(
        self,
    ) -> None:
        """
        验证 Attention 的字面量取值集合恰好为 "flowing"、"hold_page"、
        "awaiting_backend" 与 "closed"。
        """
        self.assertEqual(
            set(get_args(Attention.__value__)),
            {"flowing", "hold_page", "awaiting_backend", "closed"},
        )


class ControlsTest(FastTestCase):
    """验证 ThreadedUiPort.controls 的控制权判定、无副作用只读语义及并发锁行为。"""

    def test_controls_follows_attach_takeover_and_detach(self) -> None:
        """
        验证 controls 在未接入、令牌校验失败、首次接入与新控制器接管时仅对当前在线代次返回 True。
        验证过期代次调用 detach 后，controls 对当前代次仍返回 True，当前代次调用 detach 后返回 False。
        验证断连后再次接入时，controls 仅对新代次返回 True，对旧代次均返回 False。
        """
        port = ThreadedUiPort(TOKEN)
        self.assertEqual((port.controls(0), port.controls(1)), (False, False))
        with self.assertRaises(PermissionError):
            port.attach("wrong")
        self.assertFalse(port.controls(1))
        first = port.attach(TOKEN).controller_epoch
        self.assertEqual(
            [port.controls(e) for e in (first - 1, first, first + 1)],
            [False, True, False],
        )
        second = port.attach(TOKEN).controller_epoch
        self.assertEqual(
            (port.controls(first), port.controls(second)), (False, True)
        )
        port.detach(first)
        self.assertTrue(port.controls(second))
        port.detach(second)
        self.assertFalse(port.controls(second))
        third = port.attach(TOKEN).controller_epoch
        self.assertEqual(
            [port.controls(e) for e in (first, second, third)],
            [False, False, True],
        )

    def test_controls_survives_session_end_until_detach(self) -> None:
        """
        验证会话经由 finish、Cancel 或 close 结束后，controls 对当前在线代次仍返回 True。
        验证该代次调用 detach 后 controls 返回 False，再次接入后 controls 仅对新代次返回 True。
        """
        for end in ("finish", "cancel", "close"):
            with self.subTest(end=end):
                port = ThreadedUiPort(TOKEN)
                epoch = port.attach(TOKEN).controller_epoch
                if end == "finish":
                    port.finish("normal")
                elif end == "cancel":
                    self.assertTrue(port.submit(Cancel(epoch, "quit")))
                else:
                    port.close()
                self.assertTrue(port.controls(epoch))
                port.detach(epoch)
                self.assertFalse(port.controls(epoch))
                again = port.attach(TOKEN).controller_epoch
                self.assertEqual(
                    (port.controls(epoch), port.controls(again)),
                    (False, True),
                )

    def test_controls_leaves_queue_and_waiting_workers_alone(self) -> None:
        """
        验证 controls 对过期、当前与超前代次的查询均不消费待读队列中的 RenderChunk。
        验证等待 pause 的工作线程在 controls 查询后仍保持阻塞，并在收到后续 Continue 时返回该响应。
        验证因队列满阻塞于 finish 的工作线程在 controls 查询后仍保持阻塞，并在控制器断连后返回 None。
        """
        port = ThreadedUiPort(TOKEN)
        epoch = port.attach(TOKEN).controller_epoch
        port.emit_op(TextOp("a"))
        port.flush()
        for probe in (epoch - 1, epoch, epoch + 1):
            port.controls(probe)
        chunk = RenderChunk("session", 1, (TextOp("a"),))
        self.assertEqual(port.drain(epoch), [chunk])
        worker = _start(port.pause)
        self.assertEqual(_next(port, epoch), Pause("session", 2, epoch, 1))
        self.assertTrue(port.controls(epoch))
        self.assertTrue(_blocked(worker))
        self.assertTrue(port.submit(Continue(epoch, 1)))
        self.assertEqual(worker.result(5), Continue(epoch, 1))
        port = ThreadedUiPort(TOKEN, capacity=1)
        epoch, worker = _finish_waiting(port)
        self.assertTrue(port.controls(epoch))
        self.assertTrue(_blocked(worker))
        port.detach(epoch)
        self.assertIsNone(worker.result(5))
        self.assertFalse(port.controls(epoch))

    def test_controls_is_atomic_with_takeover_and_free_during_receive(
        self,
    ) -> None:
        """
        验证其他线程持有端口锁并执行 attach 接管期间，并发的 controls 查询会等待锁释放，
        并在接管完成后对旧代次返回 False。
        验证另一线程阻塞在 receive 期间，controls 对当前代次仍立即返回 True，并在再次接管后返回 False。
        验证该次接管同时唤醒阻塞中的 receive 使其返回 None。
        """
        port = ThreadedUiPort(TOKEN)
        first = port.attach(TOKEN).controller_epoch
        with port._cond:
            query = _start(lambda: port.controls(first))
            self.assertTrue(_blocked(query))
            second = port.attach(TOKEN).controller_epoch
        self.assertIs(query.result(5), False)
        listener = _start(lambda: port.receive(second))
        self.assertTrue(_blocked(listener))
        self.assertTrue(port.controls(second))
        port.attach(TOKEN)
        self.assertIsNone(listener.result(5))
        self.assertFalse(port.controls(second))
