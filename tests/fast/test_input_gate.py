"""
`InputGate` 输入门控单元测试。
验证重绘等待阶段与代次编号门控、跳过暂停开关、聚焦判定、请求应答规则及注意力投影发布。
"""

import dataclasses

from Script.Frontend.Tk.gate import InputGate
from Script.Protocol import (
    AttentionProjection,
    Choose,
    Continue,
    InputText,
    Pause,
    RequestKind,
    SkipPauses,
    SubmitChoice,
    SubmitText,
    SyncPanel,
    UiRequest,
)
from tests.fast.base import FastTestCase

EPOCH = 1
"""测试用例使用的固定控制器代次编号。"""
PAUSE = Pause("s", 1, EPOCH, 7)
"""测试用的可跳过暂停请求样本。"""
LOCKED = Pause("s", 2, EPOCH, 8, skippable=False)
"""测试用的不可跳过暂停请求样本。"""
CHOOSE = Choose("s", 3, EPOCH, 9, ("1", "2"))
"""测试用的选项输入请求样本。"""
TEXT = InputText("s", 4, EPOCH, 10, 8)
"""测试用的最大长度为 8 且不允许空串的文本输入请求样本。"""
FLOWING = AttentionProjection(0, "flowing", None, 0, ())
"""门控初始化时的默认 flowing 注意力投影样本。"""


def armed(request: UiRequest) -> InputGate:
    """
    构造一个已登记指定请求并通过重绘进入 `Armed` 阶段的 `InputGate` 实例。

    参数：
    request (UiRequest) -- 待登记并置为就绪的后端输入请求

    返回值类型：InputGate -- 处于 `Armed` 阶段的输入门控实例
    """
    gate = InputGate(EPOCH)
    gate.offer(request)
    gen = gate.fence
    assert gen is not None
    gate.settled(gen)
    return gate


class SettlingFenceTest(FastTestCase):
    """验证 `InputGate` 在重绘等待、输出重置编号、离态退役编号与等待期右键跳过场景下行为正确的测试类。"""

    def test_request_waits_for_its_own_repaint(self) -> None:
        """
        断言三类请求在收到对应编号的重绘信号前维持 `flowing` 且拒绝提交。
        旧编号与重复编号的重绘信号均返回 `False`，匹配编号的重绘信号使门控进入 `Armed`。
        """
        for request in (PAUSE, CHOOSE, TEXT):
            with self.subTest(type(request).__name__):
                gate = InputGate(EPOCH)
                self.assertIsNone(gate.offer(request))
                gen = gate.fence
                assert gen is not None
                before = gate.attention
                self.assertEqual(before, FLOWING)
                self.assertIsNone(gate.submit("", "keyboard"))
                self.assertIsNone(gate.submit("1", "button"))
                self.assertIsNone(gate.continue_pause())
                self.assertFalse(gate.settled(gen - 1))
                self.assertIs(gate.attention, before)
                self.assertTrue(gate.settled(gen))
                self.assertTrue(gate.armed)
                self.assertIsNone(gate.fence)
                self.assertFalse(gate.settled(gen))

    def test_new_output_restarts_the_fence(self) -> None:
        """
        断言 `Streaming` 阶段调用 `repaint` 不改变状态，等待或就绪阶段调用 `repaint` 会递增重绘编号。
        就绪后遇到新输出会退回 `flowing` 并停用旧编号，待新编号的重绘信号到达后再次就绪。
        """
        gate = InputGate(EPOCH)
        before = gate.attention
        gate.repaint()
        self.assertIsNone(gate.fence)
        self.assertIs(gate.attention, before)
        gate.offer(PAUSE)
        first = gate.fence
        gate.repaint()
        second = gate.fence
        assert first is not None and second is not None
        self.assertGreater(second, first)
        self.assertFalse(gate.settled(first))
        self.assertIsNone(gate.continue_pause())
        self.assertTrue(gate.settled(second))
        awaiting = gate.attention
        gate.repaint()
        third = gate.fence
        assert third is not None
        self.assertEqual(
            gate.attention, dataclasses.replace(FLOWING, version=2)
        )
        self.assertIsNone(gate.continue_pause())
        self.assertFalse(gate.settled(second))
        self.assertTrue(gate.settled(third))
        self.assertEqual(
            gate.attention,
            dataclasses.replace(awaiting, version=awaiting.version + 2),
        )

    def test_leaving_the_wait_retires_its_fence(self) -> None:
        """
        断言 `Settling` 阶段经 `accepted`、`rejected` 或 `close` 离开等待后，原重绘编号立即失效。
        迟到的旧编号信号返回 `False`，且不改动门控投影或就绪状态。
        """
        leave = {
            "accepted": InputGate.accepted,
            "rejected": InputGate.rejected,
            "closed": InputGate.close,
        }
        for name, act in leave.items():
            with self.subTest(name):
                gate = InputGate(EPOCH)
                gate.offer(PAUSE)
                gen = gate.fence
                assert gen is not None
                act(gate)
                after = gate.attention
                self.assertIsNone(gate.fence)
                self.assertFalse(gate.settled(gen))
                self.assertIs(gate.attention, after)
                self.assertFalse(gate.armed)

    def test_player_skip_answers_a_settling_skippable_pause(self) -> None:
        """
        断言可跳过暂停在 `Settling` 阶段收到右键时立即返回带跳过标记的 `Continue`。
        应答被接受后旧重绘信号返回 `False`，投影维持 `flowing` 且跳过开关保持开启。
        """
        gate = InputGate(EPOCH)
        gate.offer(PAUSE)
        gen = gate.fence
        assert gen is not None
        answer = gate.right_click()
        self.assertEqual(answer, Continue(EPOCH, 7, skip_pauses=True))
        gate.accepted()
        self.assertFalse(gate.settled(gen))
        self.assertEqual(
            gate.attention, AttentionProjection(1, "flowing", None, 1, ())
        )
        self.assertTrue(gate.skip_requested)
        self.assertEqual(gate.offer(PAUSE), answer)

    def test_player_skip_waits_out_a_settling_locked_pause(self) -> None:
        """
        断言不可跳过暂停在 `Settling` 阶段收到右键时仅开启跳过开关并返回 `None`。
        待对应重绘信号到达就绪后，`continue_pause` 与 `right_click` 按就绪规则返回 `Continue`。
        """
        gate = InputGate(EPOCH)
        gate.offer(LOCKED)
        gen = gate.fence
        assert gen is not None
        self.assertIsNone(gate.right_click())
        self.assertTrue(gate.skip_requested)
        self.assertTrue(gate.settled(gen))
        self.assertEqual(gate.continue_pause(), Continue(EPOCH, 8))
        self.assertEqual(
            gate.right_click(), Continue(EPOCH, 8, skip_pauses=True)
        )


class InputGateTest(FastTestCase):
    """验证 `InputGate` 在跳过开关状态转换、输入框聚焦与应答构造场景下行为正确的测试类。"""

    def test_stream_skip_events_set_skip_in_order(self) -> None:
        """断言门控按顺序应用 `SkipPauses` 事件，开启时跳过暂停，右键后收到关闭事件时关闭开关并等待暂停。"""
        gate = InputGate(EPOCH)
        gate.observe(SkipPauses("s", 5, True))
        self.assertTrue(gate.skip_requested)
        self.assertEqual(
            gate.offer(PAUSE), Continue(EPOCH, 7, skip_pauses=True)
        )
        gate.rejected()
        gate.right_click()
        gate.observe(SkipPauses("s", 6, False))
        self.assertFalse(gate.skip_requested)
        self.assertIsNone(gate.offer(PAUSE))

    def test_sync_panel_turns_skip_off(self) -> None:
        """断言右键开启跳过后，门控收到 `SyncPanel` 事件会关闭跳过开关并对随后的暂停返回 `None`。"""
        gate = InputGate(EPOCH)
        gate.right_click()
        gate.observe(SyncPanel("s", 5, 1, "pick"))
        self.assertFalse(gate.skip_requested)
        self.assertIsNone(gate.offer(PAUSE))

    def test_choice_or_text_arrival_turns_skip_off(self) -> None:
        """断言跳过开关开启时，门控收到 `Choose` 或 `InputText` 请求会关闭开关并使后续暂停返回 `None`。"""
        for request in (CHOOSE, TEXT):
            with self.subTest(type(request).__name__):
                gate = InputGate(EPOCH)
                gate.observe(SkipPauses("s", 5, True))
                self.assertIsNone(gate.offer(request))
                self.assertFalse(gate.skip_requested)
                gate.rejected()
                self.assertIsNone(gate.offer(PAUSE))

    def test_right_click_during_choice_or_text_queues_no_skip(self) -> None:
        """
        断言在 `Choose` 或 `InputText` 请求的等待重绘与就绪阶段，右键均返回 `None` 且不开启跳过开关。
        就绪阶段右键同时保持当前投影对象不变，且 `continue_pause` 返回 `None`。
        """
        for request in (CHOOSE, TEXT):
            with self.subTest(type(request).__name__):
                gate = InputGate(EPOCH)
                gate.offer(request)
                self.assertIsNone(gate.right_click())
                gate = armed(request)
                awaiting = gate.attention
                self.assertIsNone(gate.right_click())
                self.assertFalse(gate.skip_requested)
                self.assertIsNone(gate.continue_pause())
                self.assertIs(gate.attention, awaiting)

    def test_arming_focuses_choice_and_text_prompts(self) -> None:
        """断言门控就绪后 `Choose` 与 `InputText` 请求需要聚焦输入框，`Pause` 不需要聚焦。"""
        expected = {PAUSE: False, CHOOSE: True, TEXT: True}
        for request, focus in expected.items():
            with self.subTest(type(request).__name__):
                gate = armed(request)
                self.assertTrue(gate.armed)
                self.assertEqual(gate.wants_focus(), focus)

    def test_queued_skip_waits_for_a_skippable_pause(self) -> None:
        """断言预排的跳过会越过不可跳过暂停并留待下一个可跳过暂停生效，遇到 `Choose` 请求时被清除。"""
        gate = InputGate(EPOCH)
        gate.right_click()
        self.assertIsNone(gate.offer(LOCKED))
        gen = gate.fence
        assert gen is not None
        self.assertTrue(gate.settled(gen))
        self.assertEqual(gate.continue_pause(), Continue(EPOCH, 8))
        skip = gate.offer(PAUSE)
        self.assertEqual(skip, Continue(EPOCH, 7, skip_pauses=True))
        gate.offer(CHOOSE)
        self.assertFalse(gate.skip_requested)

    def test_submit_answers_by_request_kind(self) -> None:
        """断言未就绪时提交返回 `None`，就绪后按 `Pause`、`Choose`、`InputText` 规则返回应答或拒绝且保持就绪。"""
        cases = [
            (PAUSE, "", Continue(EPOCH, 7)),
            (PAUSE, "x", None),
            (CHOOSE, "", None),
            (CHOOSE, "2", SubmitChoice(EPOCH, 9, "2", "button")),
            (TEXT, "", None),
            (TEXT, "123456789", None),
            (TEXT, "abc", SubmitText(EPOCH, 10, "abc")),
        ]
        for request, text, expected in cases:
            with self.subTest(f"{type(request).__name__} {text!r}"):
                gate = InputGate(EPOCH)
                gate.offer(request)
                self.assertIsNone(gate.submit(text, "button"))
                gate = armed(request)
                self.assertEqual(gate.submit(text, "button"), expected)
                self.assertTrue(gate.armed)


class InputGateAttentionTest(FastTestCase):
    """验证 `InputGate` 在就绪、提交、接受、拒绝、右键跳过、跳过开关变化与关闭场景下发布注意力投影的测试类。"""

    def test_arming_publishes_the_request_kind_and_actions(self) -> None:
        """断言仅在门控就绪后发布对应请求类型与可见动作，登记请求尚未就绪时维持 flowing。"""
        expected: dict[UiRequest, tuple[RequestKind, tuple[str, ...]]] = {
            CHOOSE: ("choose", ("1", "2")),
            TEXT: ("text", ("text",)),
            PAUSE: ("wait", ("continue",)),
        }
        for request, (kind, actions) in expected.items():
            with self.subTest(kind):
                gate = InputGate(EPOCH)
                gate.offer(request)
                self.assertEqual(gate.attention, FLOWING)
                gate = armed(request)
                self.assertEqual(
                    gate.attention,
                    AttentionProjection(
                        1, "awaiting_backend", kind, 0, actions
                    ),
                )

    def test_only_an_accepted_answer_advances_seq(self) -> None:
        """断言无效输入与构造应答不改动投影，仅接受应答递增 seq，被拒绝时回到 flowing 且不递增 seq。"""
        gate = armed(CHOOSE)
        awaiting = gate.attention
        self.assertIsNone(gate.submit("", "keyboard"))
        self.assertIsNotNone(gate.submit("2", "keyboard"))
        self.assertIs(gate.attention, awaiting)
        gate.accepted()
        self.assertEqual(
            gate.attention, AttentionProjection(2, "flowing", None, 1, ())
        )
        gate.offer(TEXT)
        gen = gate.fence
        assert gen is not None
        gate.settled(gen)
        gate.rejected()
        self.assertEqual(
            gate.attention, AttentionProjection(4, "flowing", None, 1, ())
        )

    def test_queued_skip_confirms_without_awaiting(self) -> None:
        """断言命中右键预排跳过时直接确认并递增 seq，期间不经过 awaiting_backend 状态。"""
        gate = InputGate(EPOCH)
        gate.right_click()
        answer = gate.offer(PAUSE)
        self.assertEqual(gate.attention, FLOWING)
        self.assertIsNotNone(answer)
        gate.accepted()
        self.assertEqual(
            gate.attention, AttentionProjection(1, "flowing", None, 1, ())
        )

    def test_skip_switch_changes_leave_the_projection(self) -> None:
        """
        断言 `Streaming` 或就绪暂停时，`SkipPauses` 与 `SyncPanel` 均不替换投影也不改变就绪状态。
        无挂起请求时右键仅开启跳过开关并返回 `None`，当前投影对象保持不变。
        """
        for arm in (False, True):
            with self.subTest(armed=arm):
                gate = armed(PAUSE) if arm else InputGate(EPOCH)
                before = gate.attention
                for event in (
                    SkipPauses("s", 5, True),
                    SkipPauses("s", 6, False),
                    SyncPanel("s", 7, 1, "pick"),
                ):
                    gate.observe(event)
                    self.assertIs(gate.attention, before)
                self.assertEqual(gate.armed, arm)
        gate = InputGate(EPOCH)
        before = gate.attention
        self.assertIsNone(gate.right_click())
        self.assertIs(gate.attention, before)
        self.assertTrue(gate.skip_requested)

    def test_closed_is_final(self) -> None:
        """
        断言关闭后调用 `close`、`offer`、`repaint`、`settled`、`right_click`、`observe`、
        `accepted`、`rejected`、`submit` 与 `continue_pause` 均不改变终态 `closed` 投影。
        其中 `offer`、`fence`、`right_click`、`submit` 与 `continue_pause` 返回 `None`，
        `settled` 返回 `False`，且投影各字段均不可修改。
        """
        gate = armed(CHOOSE)
        gate.close()
        closed = gate.attention
        self.assertEqual(closed, AttentionProjection(2, "closed", None, 0, ()))
        gate.close()
        gate.accepted()
        gate.rejected()
        self.assertIsNone(gate.offer(PAUSE))
        self.assertIsNone(gate.fence)
        gate.repaint()
        self.assertFalse(gate.settled(1))
        self.assertIsNone(gate.right_click())
        for event in (
            SkipPauses("s", 5, True),
            SkipPauses("s", 6, False),
            SyncPanel("s", 7, 1, "pick"),
        ):
            gate.observe(event)
        self.assertIs(gate.attention, closed)
        self.assertIsNone(gate.submit("", "keyboard"))
        self.assertIsNone(gate.continue_pause())
        for field in dataclasses.fields(closed):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(closed, field.name, None)
