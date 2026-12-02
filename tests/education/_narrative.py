"""
养成脚本的叙事载荷与绘制文本捕获辅助
====================================
为 tests/education/_bootstrap.py 与养成脚本提供静音绘制和结构化叙事载荷的统一捕获入口。
"""

import contextlib
from collections.abc import Callable, Generator
from typing import Any, cast

from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol.narrative_payloads import (
    StoryPayload,
    SummaryPayload,
    Text,
)


def install(draw_module: object, drawn_text: list[str]) -> None:
    """
    屏蔽 draw_module 中的绘制类并把绘制文本与叙事载荷文本统一写入 drawn_text。
    Keyword arguments:
    draw_module -- object，Script.UI.Moudle.draw 模块
    drawn_text -- list[str]，按顺序追加文本的列表
    Return arguments:
    None -- 无返回值
    """

    def _record_draw(self: object, *args: object, **kwargs: object) -> None:
        text = getattr(self, "text", None) or getattr(self, "title", None)
        if text:
            drawn_text.append(str(text))

    for name in dir(draw_module):
        cls = getattr(draw_module, name)
        if isinstance(cls, type) and hasattr(cls, "draw"):
            with contextlib.suppress(Exception):
                cast(Any, cls).draw = _record_draw

    def _record_story(payload: StoryPayload) -> None:
        for piece in (*payload.notice, *payload.story):
            if isinstance(piece, Text):
                drawn_text.append(piece.text)

    def _record_summary(payload: SummaryPayload) -> None:
        for piece in payload.pieces:
            if isinstance(piece, Text):
                drawn_text.append(piece.text)

    narrative_hooks.on_story(_record_story)
    narrative_hooks.on_summary(_record_summary)


@contextlib.contextmanager
def capture_notices(
    on_text: Callable[[str], object],
) -> Generator[None]:
    """
    临时替换 narrative_hooks._stories，把每个剧情载荷提示段中的文本片段交给 on_text。
    Keyword arguments:
    on_text -- Callable[[str], object]，收到提示文本时的回调
    Return arguments:
    Generator[None] -- 上下文管理器
    """

    def _collect(payload: StoryPayload) -> None:
        for piece in payload.notice:
            if isinstance(piece, Text):
                on_text(piece.text)

    orig = list(narrative_hooks._stories)
    narrative_hooks._stories[:] = [_collect]
    try:
        yield
    finally:
        narrative_hooks._stories[:] = orig
