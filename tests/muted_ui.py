"""
无界面测试的静音界面夹具
========================
mute() 屏蔽 draw 模块中各绘制类的 draw 方法，并登记记录回调，返回四份按发生顺序追加的记录：
wait_texts 记 WaitDraw 绘制过的非空文本，notice_texts 记 ui_hooks.emit_notice 的文本，
stories 与 summaries 分别记 narrative_hooks.emit_story 与 emit_summary 收到的结构化载荷。
"""

from __future__ import annotations

import contextlib
import inspect
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from Script.Protocol.narrative_payloads import StoryPayload, SummaryPayload
    from Script.UI.Moudle import draw


class Muted(NamedTuple):
    """静音界面的四份记录，测试只读取或清空它们。"""

    wait_texts: list[str]
    notice_texts: list[str]
    stories: list[StoryPayload]
    summaries: list[SummaryPayload]


def mute() -> Muted:
    """
    屏蔽绘制并登记提示、故事载荷与数值载荷的记录回调。同一进程只应调用一次。
    Keyword arguments:
    无
    Return arguments:
    Muted -- 之后持续追加的 wait_texts、notice_texts、stories 与 summaries
    """
    from Script.Modules.gameplay_resolution import narrative_hooks, ui_hooks
    from Script.UI.Moudle import draw

    muted = Muted([], [], [], [])

    def record_wait_draw(
        self: draw.WaitDraw, *args: object, **kwargs: object
    ) -> None:
        """记录型 WaitDraw 桩：将实例的非空 text 转为字符串并追加到 wait_texts。"""
        if getattr(self, "text", None):
            muted.wait_texts.append(str(self.text))

    for cls_name in dir(draw):
        cls = getattr(draw, cls_name)
        if inspect.isclass(cls) and hasattr(cls, "draw"):
            with contextlib.suppress(AttributeError, TypeError):
                cls.draw = lambda self, *args, **kwargs: None
    draw.WaitDraw.draw = record_wait_draw
    ui_hooks.on_notice(lambda text, **_: muted.notice_texts.append(text))
    narrative_hooks.on_story(muted.stories.append)
    narrative_hooks.on_summary(muted.summaries.append)
    return muted
