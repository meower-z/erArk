"""
文本生成AI界面面板（chat_ai_panel）
===================================
提供文本生成AI的 Tk 输出实现 DrawOutput 与直接对话界面 direct_chat_with_ai。
调用方实例化 DrawOutput 向 handle_chat_ai 传入绘制与刷新能力。
直接对话完成后的动作选择委托给 chat_ai_service.choose。
"""

from collections.abc import Callable, Iterable, Iterator
from types import FunctionType

from Script.Config import normal_config
from Script.Core import constant, flow_handle, get_text, io_init, rich_text
from Script.Design import handle_chat_ai, handle_premise
from Script.Modules.gameplay_resolution import chat_ai_service
from Script.UI.Moudle import draw, panel, view

_: FunctionType = get_text._
""" 翻译函数 """
line_feed = draw.NormalDraw()
""" 宽度为 1 的换行绘制对象 """
line_feed.text = "\n"
line_feed.width = 1
window_width: int = normal_config.config_normal.text_width
""" 界面文本宽度，本模块在配置加载后按需首次导入时读取该值 """


class DrawOutput:
    """ChatAiOutput 的 Tk 绘制与刷新实现。"""

    def __init__(
        self,
        *,
        base_style: str = "standard",
        on_first_output: Callable[[], None] | None = None,
    ) -> None:
        """
        初始化文本生成AI输出对象。
        Keyword arguments:
        base_style -- str，流式正文绘制使用的基础样式名，默认为 "standard"
        on_first_output -- Callable[[], None] | None，首次输出前调用一次的前置回调，默认为 None
        Return arguments:
        None -- 无返回值
        """
        self._base_style = base_style
        self._on_first_output = on_first_output
        self._parser = rich_text.IncrementalRichTextParser(base_style)
        self._pending_leading_ws: list[tuple[str, rich_text.RichStyle]] = []
        self._finished: bool = False
        self.emitted: bool = False
        self.streamed: bool = False

    def _before_first_output(self) -> None:
        """
        在首次输出前触发并清空前置回调，确保同一实例至多执行一次。
        Return arguments:
        None -- 无返回值
        """
        if self.emitted:
            return
        self.emitted = True
        callback = self._on_first_output
        self._on_first_output = None
        if callback is not None:
            callback()

    def _emit_body_runs(
        self, runs: list[tuple[str, rich_text.RichStyle]]
    ) -> None:
        """
        将增量解析出的正文样式片段发往叙事通道；在首个可见正文前暂存纯空白，并在首次提交前触发前置回调。
        Keyword arguments:
        runs -- list[tuple[str, rich_text.RichStyle]]，待输出的 (文本, 样式) 片段列表
        Return arguments:
        None -- 无返回值
        """
        for text, style in runs:
            if not text:
                continue
            if not self.streamed:
                if not text.strip():
                    self._pending_leading_ws.append((text, style))
                    continue
                self._before_first_output()
                self.streamed = True
                for ws_text, ws_style in self._pending_leading_ws:
                    io_init.era_print(ws_text, ws_style)
                self._pending_leading_ws.clear()
            io_init.era_print(text, style)

    @io_init.channel("narrative")
    def show(self, text: str, *, full_width: bool = False) -> None:
        """
        在 io_init.channel("narrative") 叙事输出作用域内输出提示或增量解析并渲染流式富文本正文。
        Keyword arguments:
        text -- str，要显示的文本
        full_width -- bool，为真时按 window_width 以 NormalDraw 立即输出调用提示，默认为 False
        Return arguments:
        None -- 无返回值
        """
        if full_width:
            self._before_first_output()
            now_draw = draw.NormalDraw()
            now_draw.text = text
            now_draw.width = window_width
            now_draw.draw()
            return
        self._emit_body_runs(self._parser.feed(text))

    @io_init.channel("narrative")
    def finish(self, interruption: str = "") -> bool:
        """
        在 io_init.channel("narrative") 叙事输出作用域内结束流式输出。
        先刷出解析器中残留的未闭合标签字面文本；若已有可见正文，再输出可选中断提示与 " \n" 间隔。
        Keyword arguments:
        interruption -- str，流式异常中断时追加的纯文本提示，默认为空字符串
        Return arguments:
        bool -- 本次流式输出是否已提交可见正文
        """
        if self._finished:
            return self.streamed
        self._finished = True
        self._emit_body_runs(self._parser.finish())
        if not self.streamed:
            self._pending_leading_ws.clear()
            return False
        if interruption:
            io_init.era_print(interruption, self._base_style)
        io_init.era_print(" \n", "standard")
        return True

    def flush(self) -> None:
        """
        调用 io_init.flush 立即刷新界面输出。
        Return arguments:
        None -- 无返回值
        """
        io_init.flush()

    def flushing[T](self, items: Iterable[T]) -> Iterator[T]:
        """
        调用 io_init.flushing 逐项产出元素并在每项处理后刷新输出。
        Keyword arguments:
        items -- Iterable[T]，待逐项产出的元素序列
        Return arguments:
        Iterator[T] -- 按原顺序逐项产出元素的迭代器
        """
        return io_init.flushing(items)


def direct_chat_with_ai() -> str:
    """
    绘制与AI进行直接对话界面，接收玩家输入的动作文本并调用文本AI。
    界面本身留在当前面板输出作用域内。
    界面中的 AI 回复文本在 io_init.channel("narrative") 叙事输出作用域内绘制。
    模型调用完成后由 chat_ai_service.choose 选择玩家动作且不返回。
    提前返回或功能未开启时等待点击返回按钮并返回回复文本。
    Return arguments:
    str -- 提前返回或未开启时的回复文本，输入为空时返回空字符串
    """
    title_draw = draw.TitleLineDraw("与AI进行直接对话", window_width)
    while True:
        title_draw.draw()
        line_feed.draw()
        return_list = []
        if not handle_premise.handle_ai_chat_on(0):
            info_text = _(
                "\nAI对话功能未开启，请前往【系统设置】中的【文本生成AI设置】中开启。\n"
            )
            info_draw = draw.WaitDraw()
            info_draw.style = "gold_enrod"
            info_draw.text = info_text
            info_draw.draw()
            reply_text = ""
        else:
            ask_text = _("\n请描述你想要进行的动作：\n")
            ask_panel = panel.AskForOneMessage()
            ask_panel.set(ask_text, 999)
            user_input = ask_panel.draw()
            line_feed.draw()
            if not user_input:
                return ""
            character_id = 0
            behavior_id = "ai_chat_instruct"
            reply_text = handle_chat_ai.judge_use_text_ai(
                character_id,
                behavior_id,
                user_input,
                DrawOutput(),
                settle=chat_ai_service.choose,
            )
            if normal_config.ai_setting.ai_chat_setting[14] != 1:
                reply_text = reply_text.replace("\\n", "\n")
                reply_text = reply_text.replace("text:", "")
                reply_draw = draw.NormalDraw()
                reply_draw.text = _("\nAI回复：\n") + reply_text + _("\n")
                reply_draw.width = window_width
                with io_init.channel("narrative"):
                    reply_draw.draw()
        line_feed.draw()
        line_feed.draw()
        back_draw = draw.CenterButton(_("[返回]"), _("返回"), window_width)
        back_draw.draw()
        line_feed.draw()
        return_list.append(back_draw.return_text)
        yrn = flow_handle.askfor_all(return_list)
        if yrn == back_draw.return_text:
            view.now_panel_id = constant.Panel.IN_SCENE
            break
    return reply_text
