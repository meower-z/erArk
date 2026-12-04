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
from Script.Core import constant, flow_handle, get_text, io_init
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

    @io_init.channel("narrative")
    def show(self, text: str, *, full_width: bool = False) -> None:
        """
        在 io_init.channel("narrative") 叙事输出作用域内使用 NormalDraw 绘制一段文本。
        Keyword arguments:
        text -- str，要显示的文本
        full_width -- bool，为真时将绘制宽度设为 window_width，默认为 False
        Return arguments:
        None -- 无返回值
        """
        self._before_first_output()
        now_draw = draw.NormalDraw()
        now_draw.text = text
        if full_width:
            now_draw.width = window_width
        else:
            self.streamed = True
            now_draw.style = self._base_style
        now_draw.draw()

    @io_init.channel("narrative")
    def line_break(self) -> None:
        """
        在 io_init.channel("narrative") 叙事输出作用域内使用 NormalDraw 绘制 " \n" 换行。
        Return arguments:
        None -- 无返回值
        """
        self._before_first_output()
        line_draw = draw.NormalDraw()
        line_draw.text = " \n"
        line_draw.draw()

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
