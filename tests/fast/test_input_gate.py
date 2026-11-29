"""`InputGate` 输入门控单元测试，验证跳过暂停开关、聚焦判定、不可跳过暂停处理、各类请求的应答规则及注意力投影发布。"""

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


def ready_gate() -> InputGate:
    """构造绑定固定代次且文本区尺寸已知的 `InputGate` 测试实例。"""
    gate = InputGate(EPOCH)
    gate.set_ready(True)
    return gate


class InputGateTest(FastTestCase):
    """验证 `InputGate` 在跳过开关状态转换、输入框聚焦与应答构造场景下行为正确的测试类。"""

    def test_right_click_before_arming_skips_the_pending_pause(self) -> None:
        """断言暂停就绪前右键后，门控返回跳过应答，接受该应答后仍保持跳过开关开启并跳过下一次可跳过暂停。"""
        gate = ready_gate()
        self.assertIsNone(gate.offer(PAUSE))
        gate.right_click()
        answer = gate.arm()
        self.assertEqual(answer, Continue(EPOCH, 7, skip_pauses=True))
        self.assertFalse(gate.armed)
        assert answer is not None
        gate.accepted(answer)
        self.assertTrue(gate.skip_requested)
        self.assertEqual(gate.offer(PAUSE), answer)

    def test_stream_skip_events_set_skip_in_order(self) -> None:
        """断言门控按顺序应用 `SkipPauses` 事件，开启时跳过暂停，右键后收到关闭事件时关闭开关并等待暂停。"""
        gate = ready_gate()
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
        gate = ready_gate()
        gate.right_click()
        gate.observe(SyncPanel("s", 5, 1, "pick"))
        self.assertFalse(gate.skip_requested)
        self.assertIsNone(gate.offer(PAUSE))

    def test_choice_or_text_arrival_turns_skip_off(self) -> None:
        """断言跳过开关开启时，门控收到 `Choose` 或 `InputText` 请求会关闭开关并使后续暂停返回 `None`。"""
        for request in (CHOOSE, TEXT):
            with self.subTest(type(request).__name__):
                gate = ready_gate()
                gate.observe(SkipPauses("s", 5, True))
                self.assertIsNone(gate.offer(request))
                self.assertFalse(gate.skip_requested)
                gate.rejected()
                self.assertIsNone(gate.offer(PAUSE))

    def test_right_click_during_choice_or_text_queues_no_skip(self) -> None:
        """断言在 `Choose` 或 `InputText` 请求期间右键不会预排跳过，且 `continue_pause` 返回 `None`。"""
        for request in (CHOOSE, TEXT):
            with self.subTest(type(request).__name__):
                gate = ready_gate()
                gate.offer(request)
                self.assertIsNone(gate.arm())
                gate.right_click()
                self.assertFalse(gate.skip_requested)
                self.assertIsNone(gate.continue_pause(True))

    def test_arming_focuses_choice_and_text_prompts(self) -> None:
        """断言门控就绪后 `Choose` 与 `InputText` 请求需要聚焦输入框，`Pause` 不需要聚焦。"""
        expected = {PAUSE: False, CHOOSE: True, TEXT: True}
        for request, focus in expected.items():
            with self.subTest(type(request).__name__):
                gate = ready_gate()
                gate.offer(request)
                gate.arm()
                self.assertTrue(gate.armed)
                self.assertEqual(gate.wants_focus(), focus)

    def test_queued_skip_waits_for_a_skippable_pause(self) -> None:
        """断言预排的跳过会越过不可跳过暂停并留待下一个可跳过暂停生效，遇到 `Choose` 请求时被清除。"""
        gate = ready_gate()
        gate.right_click()
        self.assertIsNone(gate.offer(LOCKED))
        self.assertIsNone(gate.arm())
        self.assertEqual(gate.continue_pause(False), Continue(EPOCH, 8))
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
                gate = ready_gate()
                gate.offer(request)
                self.assertIsNone(gate.submit(text, "button"))
                gate.arm()
                self.assertEqual(gate.submit(text, "button"), expected)
                self.assertTrue(gate.armed)


FLOWING = AttentionProjection(1, "flowing", None, 0, ())
"""文本区尺寸首次已知后、无挂起请求时的预期 `flowing` 注意力投影。"""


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
                gate = ready_gate()
                self.assertEqual(gate.attention, FLOWING)
                gate.offer(request)
                self.assertEqual(gate.attention, FLOWING)
                gate.arm()
                self.assertEqual(
                    gate.attention,
                    AttentionProjection(
                        2, "awaiting_backend", kind, 0, actions
                    ),
                )

    def test_only_an_accepted_answer_advances_seq(self) -> None:
        """断言无效输入与构造应答不改动投影，仅接受应答递增 seq，被拒绝时回到 flowing 且不递增 seq。"""
        gate = ready_gate()
        gate.offer(CHOOSE)
        gate.arm()
        awaiting = gate.attention
        self.assertIsNone(gate.submit("", "keyboard"))
        answer = gate.submit("2", "keyboard")
        self.assertIs(gate.attention, awaiting)
        assert answer is not None
        gate.accepted(answer)
        self.assertEqual(
            gate.attention, AttentionProjection(3, "flowing", None, 1, ())
        )
        gate.offer(TEXT)
        gate.arm()
        gate.rejected()
        self.assertEqual(
            gate.attention, AttentionProjection(5, "flowing", None, 1, ())
        )

    def test_queued_skip_confirms_without_awaiting(self) -> None:
        """断言命中右键预排跳过时直接确认并递增 seq，期间不经过 awaiting_backend 状态。"""
        gate = ready_gate()
        gate.right_click()
        answer = gate.offer(PAUSE)
        self.assertEqual(gate.attention, FLOWING)
        assert answer is not None
        gate.accepted(answer)
        self.assertEqual(
            gate.attention, AttentionProjection(2, "flowing", None, 1, ())
        )

    def test_skip_switch_changes_leave_the_projection(self) -> None:
        """断言 flowing 或等待暂停时，流事件开关跳过、面板同步与右键只改跳过开关，不替换投影也不递增 seq。"""
        for arm in (False, True):
            with self.subTest(armed=arm):
                gate = ready_gate()
                if arm:
                    gate.offer(PAUSE)
                    gate.arm()
                before = gate.attention
                for event in (
                    SkipPauses("s", 5, True),
                    SkipPauses("s", 6, False),
                    SyncPanel("s", 7, 1, "pick"),
                ):
                    gate.observe(event)
                    self.assertIs(gate.attention, before)
                gate.right_click()
                self.assertIs(gate.attention, before)
                self.assertTrue(gate.skip_requested)
                self.assertEqual(gate.armed, arm)

    def test_closed_is_final(self) -> None:
        """
        断言门控关闭进入终态 `closed` 后，再次调用 `close`、`offer`、`arm`、`set_ready(True)`、
        `right_click`、`observe`（跳过开关与面板同步事件）、`accepted` 与 `rejected` 均不改变该投影对象。
        关闭后 `offer`、`arm`、`submit` 与 `continue_pause` 均返回 `None`。
        终态投影的所有字段均不可修改。
        """
        gate = ready_gate()
        gate.offer(CHOOSE)
        gate.arm()
        gate.close()
        closed = gate.attention
        self.assertEqual(closed, AttentionProjection(3, "closed", None, 0, ()))
        gate.close()
        self.assertIsNone(gate.offer(PAUSE))
        self.assertIsNone(gate.arm())
        gate.set_ready(True)
        gate.right_click()
        for event in (
            SkipPauses("s", 5, True),
            SkipPauses("s", 6, False),
            SyncPanel("s", 7, 1, "pick"),
        ):
            gate.observe(event)
        gate.accepted(Continue(EPOCH, 7))
        gate.rejected()
        self.assertIs(gate.attention, closed)
        self.assertIsNone(gate.submit("", "keyboard"))
        self.assertIsNone(gate.continue_pause(True))
        for field in dataclasses.fields(closed):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(closed, field.name, None)


NOT_READY = AttentionProjection(0, "not_ready", None, 0, ())
"""输入门控初始化后文本区尺寸未知时的预期 `not_ready` 注意力投影。"""


class InputGateGeometryTest(FastTestCase):
    """验证 `InputGate` 在文本区尺寸未知、恢复已知、跳过开关变更与关闭场景下的状态与投影规则。"""

    def test_requests_wait_until_geometry_is_known(self) -> None:
        """
        断言文本区尺寸未知时登记选项请求无法就绪或提交，投影保持 `not_ready`，
        待尺寸已知后依次转入 `flowing` 与 `awaiting_backend`。
        """
        gate = InputGate(EPOCH)
        self.assertEqual(gate.attention, NOT_READY)
        before = gate.attention
        self.assertIsNone(gate.offer(CHOOSE))
        self.assertIsNone(gate.arm())
        self.assertFalse(gate.armed)
        self.assertIsNone(gate.submit("1", "keyboard"))
        self.assertIs(gate.attention, before)
        gate.set_ready(True)
        self.assertEqual(gate.attention, FLOWING)
        gate.arm()
        self.assertEqual(
            gate.attention,
            AttentionProjection(2, "awaiting_backend", "choose", 0, ("1", "2")),
        )

    def test_unknown_geometry_disarms_and_keeps_the_request(self) -> None:
        """
        断言三类请求就绪后若文本区尺寸变为未知，门控解除就绪并保留请求、拒绝提交且发布 `not_ready`。
        重复设为未知不递增版本，尺寸恢复已知后可重新就绪并回到 `awaiting_backend`。
        """
        for request, kind, actions in (
            (CHOOSE, "choose", ("1", "2")),
            (TEXT, "text", ("text",)),
            (PAUSE, "wait", ("continue",)),
        ):
            with self.subTest(kind):
                gate = ready_gate()
                gate.offer(request)
                gate.arm()
                gate.set_ready(False)
                self.assertEqual(
                    gate.attention,
                    AttentionProjection(3, "not_ready", None, 0, ()),
                )
                self.assertIs(gate.request, request)
                self.assertFalse(gate.armed)
                self.assertIsNone(gate.submit("1", "button"))
                self.assertIsNone(gate.continue_pause(False))
                before = gate.attention
                gate.set_ready(False)
                self.assertIs(gate.attention, before)
                gate.set_ready(True)
                self.assertEqual(
                    gate.attention,
                    AttentionProjection(4, "flowing", None, 0, ()),
                )
                self.assertIsNone(gate.arm())
                self.assertEqual(
                    gate.attention,
                    AttentionProjection(
                        5, "awaiting_backend", kind, 0, actions
                    ),
                )

    def test_skip_switch_changes_wait_out_unknown_geometry(self) -> None:
        """
        断言文本区尺寸未知期间右键与 `SkipPauses` 事件更新跳过开关而不改投影，
        尺寸恢复已知后 `arm` 直接返回带跳过标记的 `Continue`。
        """
        gate = ready_gate()
        gate.offer(PAUSE)
        gate.arm()
        gate.set_ready(False)
        before = gate.attention
        gate.right_click()
        self.assertTrue(gate.skip_requested)
        self.assertIsNone(gate.arm())
        gate.observe(SkipPauses("s", 5, True))
        self.assertIs(gate.attention, before)
        gate.set_ready(True)
        self.assertEqual(gate.arm(), Continue(EPOCH, 7, skip_pauses=True))
        self.assertFalse(gate.armed)

    def test_close_while_geometry_is_unknown(self) -> None:
        """断言文本区尺寸未知时关闭门控直接进入终态 `closed`，此后设为尺寸已知与调用 `arm` 均不改变投影。"""
        gate = InputGate(EPOCH)
        gate.offer(PAUSE)
        gate.close()
        closed = gate.attention
        self.assertEqual(closed, AttentionProjection(1, "closed", None, 0, ()))
        gate.set_ready(True)
        self.assertIsNone(gate.arm())
        self.assertIs(gate.attention, closed)
