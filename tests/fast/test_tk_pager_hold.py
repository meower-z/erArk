"""
`Pager` 翻页停顿就绪阶段单元测试。
验证停顿期间新事件排队、翻页与超高内容步进、忽略文本输入、右键跳过与关闭行为。
"""

from Script.Frontend.Tk.gate import Armed, HoldPage, Settling, Streaming
from Script.Protocol import (
    BackendEvent,
    AttentionProjection,
    Continue,
    ImageOp,
    SkipPauses,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import (
    CHOOSE,
    PAUSE,
    Rig,
    blank,
    block,
    clear,
    holding,
    narrative,
    panel,
    story,
)

HOLD = AttentionProjection(1, "hold_page", None, 0, ("continue",))
"""翻页停顿就绪后的标准 `hold_page` 注意力投影样本。"""


def tall() -> Rig:
    """构造包含超高图片与后续文本并已就绪进入翻页停顿的测试夹具。"""
    rig = Rig().send(narrative(ImageOp("tall"), TextOp("beside\n")))
    rig.send(story(2, "next"))
    rig.settle()
    return rig


class HoldPageTest(FastTestCase):
    """验证 `Pager` 在就绪翻页停顿阶段各项交互与队列规则的测试类。"""

    def assert_queued(self, *events: BackendEvent) -> None:
        """断言翻页停顿就绪时收到指定事件仅入队，不绘制且保持 `hold_page` 投影。"""
        rig = holding()
        shown, queued = rig.surface.shown(), rig.queued()
        rig.send(*events)
        self.assertEqual(rig.gate.phase, Armed(HoldPage()))
        self.assertEqual(rig.surface.shown(), shown)
        self.assertEqual(rig.queued(), queued + len(events))
        self.assertEqual((rig.gate.attention, rig.surface.cue), (HOLD, True))

    def test_narrative_waits_behind_the_page(self) -> None:
        """断言翻页停顿就绪期间到达的语义块排在队列中等待。"""
        self.assert_queued(block("beat", 1))

    def test_panel_waits_behind_the_page(self) -> None:
        """断言翻页停顿就绪期间到达的面板块排在队列中等待。"""
        self.assert_queued(panel(5))

    def test_clear_waits_behind_the_page(self) -> None:
        """断言翻页停顿就绪期间到达的清屏事件排在队列中等待。"""
        self.assert_queued(clear())

    def test_request_waits_behind_the_page(self) -> None:
        """断言翻页停顿就绪期间到达的后端请求排在队列中等待。"""
        self.assert_queued(PAUSE)

    def test_skip_policy_waits_behind_the_page(self) -> None:
        """断言翻页停顿就绪期间到达的跳过开关事件排在队列中等待。"""
        self.assert_queued(SkipPauses("s", 5, True))

    def test_continue_turns_to_the_next_page(self) -> None:
        """断言多次继续按段落依次翻过剩余叙事页，并在面板前停顿一次后接入选择请求。"""
        rig = holding().send(blank(), story(5, "late"), panel(2), CHOOSE)
        pages = []
        for _ in range(2):
            self.assertTrue(rig.pager.proceed())
            self.assertTrue(rig.gate.holding)
            pages.append(rig.surface.unread())
            rig.settle()
        self.assertEqual(pages[0], [f"more {n}\n" for n in range(7)] + ["\n"])
        self.assertEqual(pages[1], [f"late {n}\n" for n in range(5)])
        rig.pager.proceed()
        self.assertEqual(rig.gate.phase, Settling(rig.surface.gens[-1], CHOOSE))
        self.assertEqual((rig.port.sent, rig.gate.attention.seq), ([], 3))

    def test_continue_steps_an_oversized_unit_by_the_page_budget(self) -> None:
        """断言超高内容按页面填充预算步进至余量不超页后停在下一行前，窗口不可见时直接推进队列。"""
        rig = tall()
        self.assertEqual(rig.surface.top, 0)
        rig.pager.proceed()
        self.assertEqual(
            (rig.surface.top, rig.gate.phase), (85, Settling(2, HoldPage()))
        )
        rig.settle()
        rig.pager.proceed()
        self.assertEqual(
            (rig.surface.top, rig.gate.phase), (None, Settling(3, HoldPage()))
        )
        self.assertEqual(rig.surface.shown()[-1], "<tall>beside\n")
        rig.settle()
        rig.pager.proceed()
        self.assertEqual(rig.surface.unread(), ["next 0\n", "next 1\n"])
        self.assertIsInstance(rig.gate.phase, Streaming)
        hidden = tall()
        hidden.surface.h = None
        hidden.pager.proceed()
        self.assertEqual(hidden.surface.unread(), ["next 0\n", "next 1\n"])

    def test_answer_text_on_a_page_is_ignored(self) -> None:
        """断言翻页停顿期间非空文本与按钮提交被忽略，仅空文本回车触发翻页。"""
        rig = holding()
        self.assertFalse(rig.pager.answer("abc", "keyboard"))
        self.assertFalse(rig.pager.answer("1", "button"))
        self.assertEqual((rig.gate.attention, rig.port.sent), (HOLD, []))
        self.assertTrue(rig.pager.answer("", "keyboard"))
        self.assertEqual(rig.gate.attention.seq, 1)

    def test_player_skip_releases_the_page_and_drains(self) -> None:
        """断言翻页停顿期间右键跳过会放行全部剧情、跳过暂停并停在后续选择请求。"""
        rig = holding().send(story(30, "more"), PAUSE, CHOOSE)
        rig.pager.skip()
        self.assertEqual(rig.port.sent, [Continue(1, 7, skip_pauses=True)])
        self.assertEqual(rig.surface.unread(), [])
        self.assertEqual(rig.gate.phase, Settling(rig.surface.gens[-1], CHOOSE))
        self.assertFalse(rig.gate.skip_requested)
        self.assertEqual(rig.gate.attention.seq, 2)

    def test_stale_repaint_keeps_the_page(self) -> None:
        """断言翻页停顿就绪后重复收到旧编号重绘返回 False 且保持停顿投影。"""
        rig = holding()
        self.assertFalse(rig.pager.settled(rig.surface.gens[-1]))
        self.assertEqual(rig.gate.attention, HOLD)

    def test_oversized_page_pins_the_scroll_anchor(self) -> None:
        """断言超高内容停顿时固定页偏移为 0，普通满页停顿保持页偏移为 None 且显示提示。"""
        rig = tall()
        self.assertEqual((rig.surface.top, rig.surface.cue), (0, True))
        normal = holding()
        self.assertEqual((normal.surface.top, normal.surface.cue), (None, True))

    def test_close_discards_the_page(self) -> None:
        """断言翻页停顿期间关闭会清空队列、切入 `closed` 并使后续继续返回 False。"""
        rig = holding()
        rig.pager.close()
        self.assertEqual(rig.gate.attention.attention, "closed")
        self.assertEqual(rig.gate.attention.version, 2)
        self.assertEqual((rig.closes, rig.queued()), (1, 0))
        self.assertFalse(rig.pager.proceed())
