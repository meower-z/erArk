"""
`Pager` 在菜单块判定、空行处理、动态屏高变化、应答返回值与附着回放裁剪上的边界快速单元测试模块。
基于无 Tk 替身夹具运行。
"""

from Script.Frontend.Tk.page_model import Armed, Settling
from Script.Protocol import (
    ButtonOp,
    Clear,
    ImageButtonOp,
    RenderChunk,
    TextOp,
)
from tests.fast.pager_rig import (
    CHOOSE,
    MISSING,
    PAGE,
    PAUSE,
    SCREEN,
    PagerCase,
    chunk,
    lines,
    tall,
)

MENU = chunk(*(ButtonOp(f"[{n}]\n", str(n)) for n in range(10)))
"""包含十个换行命令按钮的菜单渲染块测试样本。"""
BUTTON = chunk(ButtonOp("[1]", "1"))
"""包含单个命令按钮的渲染块测试样本。"""
BROKEN = chunk(ImageButtonOp(MISSING, "9"))
"""引用缺失图片资源的图片按钮渲染块测试样本。"""
BLANK = chunk(*(TextOp("\n") for _ in range(5)))
"""包含五个纯换行文本操作的空行渲染块测试样本。"""


def buttons(first: int, last: int) -> RenderChunk:
    """生成包含从 first 到 last（不含）编号换行按钮的 `RenderChunk` 事件。"""
    return chunk(*(ButtonOp(f"[{n}]\n", str(n)) for n in range(first, last)))


class MenuBlockTest(PagerCase):
    """验证 `Pager` 对菜单块即时预量测、空行忽略及缺失图片按钮处理的测试类。"""

    def test_tall_menu_holds_before_its_first_button(self) -> None:
        """
        验证未读剧情加上整块菜单超出单屏时在首个按钮绘制前先停住一次。
        继续翻页后十个按钮全部绘出并进入选择请求等待绘制阶段，确认序号递增为 1。
        """
        self.feed(lines(3), MENU, CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.live, set())
        self.settle()
        self.pager.proceed()
        self.assertEqual(len(self.sheet.live), 10)
        self.assertEqual(self.pager.phase, Settling(3, CHOOSE))
        self.assertEqual(self.pager.attention.seq, 1)

    def test_menu_decides_with_what_is_queued(self) -> None:
        """
        验证三行未读文本后仅收到单个按钮时立即按已入队内容判定，不等待后续请求。
        断言分页器保持流式阶段，按钮立即绘出且全部已绘内容标为已读。
        """
        self.feed(lines(3), BUTTON)
        self.assertEqual(
            (self.pager.phase, self.sheet.live), ("streaming", {"1"})
        )
        self.assertEqual(self.sheet.mark, len(self.sheet.doc))

    def test_input_clear_keeps_one_menu_block(self) -> None:
        """
        验证两段按钮之间夹杂清空输入框事件时仍合并为同一菜单块进行预量测。
        断言未读文本加上合并后的十一个按钮超屏时在首个按钮前停住且不绘出按钮。
        """
        typed = Clear("s", 1, "input")
        self.feed(lines(3), buttons(0, 5), typed, buttons(5, 11), CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual(self.sheet.live, set())

    def test_blank_lines_never_hold_before_a_tall_menu(self) -> None:
        """
        验证五行空行后紧接十个菜单按钮与选择请求时不触发分页停顿。
        断言十个按钮全部绘出、直接进入选择请求等待绘制阶段且确认序号保持为 0。
        """
        self.feed(BLANK, MENU, CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, CHOOSE))
        self.assertEqual(
            (len(self.sheet.live), self.pager.attention.seq), (10, 0)
        )

    def test_blank_lines_never_hold_before_an_oversized_unit(self) -> None:
        """
        验证五行空行后紧接 250 像素超屏图片时先将空行标为已读，再直接对图片停顿。
        断言未读标记位于图片起点、图片已绘入文档且视口顶部停在偏移 0。
        """
        self.feed(BLANK, tall(250))
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual((self.sheet.mark, len(self.sheet.doc)), (5, 7))
        self.assertEqual(self.sheet.top, 0)

    def test_menu_after_read_story_never_holds(self) -> None:
        """
        验证无未读剧情时收到整块菜单、后续三十行文本与选择请求均不触发分页停顿。
        断言十个按钮全部绘出并直接进入选择请求等待绘制阶段。
        """
        self.feed(MENU, lines(30), CHOOSE)
        self.assertEqual(self.pager.phase, Settling(1, CHOOSE))
        self.assertEqual(len(self.sheet.live), 10)

    def test_missing_image_button_keeps_paging(self) -> None:
        """
        验证缺失图片资源的图片按钮未被绘出且不开启无分页菜单状态。
        断言随后输出十一行剧情文本时仍正常触发分页等待绘制阶段。
        """
        self.feed(BROKEN)
        self.assertEqual(self.sheet.live, set())
        self.feed(lines(11))
        self.assertEqual(self.pager.phase, Settling(1, "page"))

    def test_missing_image_button_leaves_story_unread(self) -> None:
        """
        验证未读剧情后出现缺失图片资源的图片按钮时不将既有剧情标为已读。
        断言紧随其后的清屏事件先触发分页等待绘制且尚未清空画布。
        """
        self.feed(lines(3), BROKEN, SCREEN)
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertEqual((self.sheet.mark, self.sheet.cleared), (0, []))


class LiveHeightTest(PagerCase):
    """验证 `Pager` 实时读取画布高度与超屏停顿下滚动触底视图行为的测试类。"""

    def test_mapped_window_pages_text_from_while_hidden(self) -> None:
        """
        验证画布高度不可用期间写入的三十行文本保持流式输出且保留未读标记在起点。
        恢复有效页高后再收到一行文本时立即进入分页等待绘制，且视口顶端停在偏移 0。
        """
        self.sheet.size = None
        self.feed(lines(30))
        self.assertEqual((self.pager.phase, self.sheet.mark), ("streaming", 0))
        self.sheet.size = PAGE
        self.feed(lines(1, "next"))
        self.assertEqual(self.pager.phase, Settling(1, "page"))
        self.assertNotIn("next 0\n", self.sheet.shown())
        self.assertEqual(self.sheet.top, 0)

    def test_shrunk_window_steps_by_the_current_height(self) -> None:
        """
        验证送入 250 像素图片与 10 像素文本行并在 100 像素画布高度下步进一次，
        再将画布高度缩小为 60 像素后，分页器按当前高度继续翻页。
        断言后续停顿记录的顶部偏移依次为 100 与 160。
        断言读完后分页器回到流式阶段，并将视口对齐内容末尾。
        """
        self.feed(tall(250))
        self.settle()
        self.pager.proceed()
        self.sheet.size = 60
        tops = []
        while isinstance(self.pager.phase, Settling):
            self.settle()
            tops.append(self.sheet.top)
            self.pager.proceed()
        self.assertEqual(tops, [100, 160])
        self.assertEqual(
            (self.pager.phase, self.sheet.top), ("streaming", None)
        )

    def test_scroll_to_bottom_keeps_an_oversized_hold_browsing(self) -> None:
        """
        验证超屏内容停顿期间收到触底滚动事件时仍保持浏览模式而不切回跟随。
        随后调用 `proceed` 仅将视口切回跟随并停在偏移 0，不推进翻页确认序号。
        """
        self.feed(tall(250))
        self.settle()
        self.pager.scroll("follow")
        self.assertEqual((self.pager.view, self.sheet.view), ("browsing",) * 2)
        self.pager.proceed()
        self.assertEqual((self.pager.view, self.sheet.top), ("follow", 0))
        self.assertEqual(self.pager.phase, Armed("page"))
        self.assertEqual(self.pager.attention.seq, 0)

    def test_scroll_to_bottom_follows_a_fitting_hold(self) -> None:
        """验证未超屏内容停顿期间先切入浏览模式再滚动触底时，分页器与画布同步恢复为跟随模式。"""
        self.hold()
        self.settle()
        self.pager.scroll("browsing")
        self.pager.scroll("follow")
        self.assertEqual((self.pager.view, self.sheet.view), ("follow",) * 2)


class AnswerResultTest(PagerCase):
    """验证 `Pager.answer` 按应答构造与端口接收结果准确返回布尔值的测试类。"""

    def test_answer_reports_whether_it_was_taken(self) -> None:
        """验证 `answer` 在输入无法构造应答或端口拒收应答时返回 False，在端口接收时返回 True。"""
        self.ask(PAUSE)
        self.settle()
        self.assertFalse(self.pager.answer("draft", "keyboard"))
        self.assertEqual(self.port.sent, [])
        self.assertTrue(self.pager.answer("", "keyboard"))
        self.ask(CHOOSE)
        self.settle()
        self.port.accepts = False
        self.assertFalse(self.pager.answer("1", "keyboard"))
        self.assertEqual(len(self.port.sent), 2)


class ReplayTest(PagerCase):
    """验证 `Pager.attach` 回放历史投影后将内容标为已读并执行旧行裁剪的测试类。"""

    def test_attach_trims_the_confirmed_history(self) -> None:
        """验证附着包含三十行历史的快照后先将未读标记推进到末尾，再触发一次旧行裁剪。"""
        self.pager.attach(self.snapshot(lines(30)))
        self.assertEqual(self.sheet.trims, [30])
        self.assertEqual(self.sheet.mark, 30)
