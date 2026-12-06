"""
叙事载荷的 Tk 桥接回调
======================
load_order 导入本模块时完成以下登记，本模块不登记内核钩子：
- narrative_hooks：剧情载荷整包发布为剧情包（保留提示段与剧情段），摘要载荷整包发布为摘要包。
- ui_hooks：数值变化发布为摘要包。
- settle_hooks：行为结算文本发布为摘要包。
- playthrough：设定表补齐提示发布为纯提示剧情包。
片段只按自带样式转成叙事指令，不按载荷种类附加背景、边框等视觉格式。
"""

from collections.abc import Iterator
from typing import Unpack

from Script.Config import normal_config
from Script.Core import io_init, text_handle
from Script.Modules.domains import playthrough
from Script.Modules.gameplay_resolution import narrative_hooks, settle_hooks
from Script.Modules.gameplay_resolution import ui_hooks
from Script.Protocol import ImageOp, NarrativeOp, StorySegment, TextOp
from Script.Protocol.delta_events import DeltaEntry, DeltaValue
from Script.Protocol.narrative_events import EventFacts
from Script.Protocol.narrative_payloads import (
    Divider,
    Image,
    Piece,
    RichText,
    StoryPayload,
    SummaryPayload,
    Text,
)
from Script.UI.Moudle import rich_text_draw

FILLED_STYLE = "gold_enrod"
""" 设定表补齐提示的样式名。 """


def _wrap(text: str, width: int) -> Iterator[str]:
    if width <= 0:
        if text:
            yield text
        return
    while text:
        line = ""
        for char in text:
            if text_handle.get_text_index(line + char) > width:
                break
            line += char
        line = line or text[0]
        yield line
        text = text[len(line) :]


def _ops(piece: Piece) -> Iterator[NarrativeOp]:
    width = normal_config.config_normal.text_width
    match piece:
        case Text(text=text, style=style, use_text_width=wrap):
            styles = (
                ("standard",)
                if style is None
                else (style,) if isinstance(style, str) else style
            )
            for line in _wrap(text, width) if wrap else (text,):
                yield TextOp(line, styles)
        case RichText(text=text, base_style=base):
            for rich in rich_text_draw.get_rich_text_draw_list(text, base):
                styles = (
                    (rich.style,)
                    if isinstance(rich.style, str)
                    else tuple(rich.style)
                )
                for line in _wrap(rich.text, width):
                    yield TextOp(line, styles)
        case Divider(char=char):
            count = max(0, int(width / text_handle.get_text_index(char)))
            yield TextOp(char * count + "\n")
        case Image(name=name):
            yield ImageOp(name)


def _render(pieces: tuple[Piece, ...]) -> tuple[NarrativeOp, ...]:
    return tuple(op for piece in pieces for op in _ops(piece))


@io_init.channel("narrative")
def emit_narrative_pieces(pieces: tuple[Piece, ...]) -> None:
    """
    将结构化片段转成叙事指令，并在叙事输出通道中按顺序发往端口。
    Keyword arguments:
    pieces -- tuple[Piece, ...]，待输出的叙事片段元组
    Return arguments:
    None -- 无返回值
    """
    for op in _render(pieces):
        if isinstance(op, TextOp):
            io_init.era_print(op.text, op.style, op.tooltip)
        elif isinstance(op, ImageOp):
            io_init.image_print(op.asset_id)


def _segments(payload: StoryPayload) -> tuple[StorySegment, ...]:
    return tuple(
        StorySegment(segment.kind, _render(segment.pieces))
        for segment in payload.segments
    )


@narrative_hooks.on_story
def publish_story(payload: StoryPayload) -> None:
    """
    将剧情载荷的有序分段转成叙事指令，经 io_init.emit_story 整包发布为剧情包。
    Keyword arguments:
    payload -- StoryPayload，同一事件的有序提示与剧情分段
    Return arguments:
    None -- 无返回值
    """
    io_init.emit_story(_segments(payload))


@narrative_hooks.on_story_preview
def publish_preview(payload: StoryPayload) -> None:
    """
    将实时流式新增的剧情载荷分段转成叙事指令，经 io_init.preview_story 立即发布为剧情预览。
    Keyword arguments:
    payload -- StoryPayload，本次新增的有序提示与剧情分段
    Return arguments:
    None -- 无返回值
    """
    io_init.preview_story(_segments(payload))


@narrative_hooks.on_summary
def publish_summary(payload: SummaryPayload) -> None:
    """
    将摘要载荷转成叙事指令，经 io_init.emit_summary 整包发布为摘要包。
    Keyword arguments:
    payload -- SummaryPayload，可整段略过的数值与数据汇总
    Return arguments:
    None -- 无返回值
    """
    io_init.emit_summary(_render(payload.pieces))


def _amount(value: DeltaValue, unit: str, signed: bool = False) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value + unit
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value}{unit}"


def _delta_text(entries: tuple[DeltaEntry, ...]) -> str:
    lines: list[str] = []
    for entry in entries:
        line = (
            f"{entry.target_label} {entry.field}："
            f"{_amount(entry.delta, entry.unit, signed=True)}"
        )
        if entry.before is not None and entry.after is not None:
            line += (
                f"（{_amount(entry.before, entry.unit)} → "
                f"{_amount(entry.after, entry.unit)}）"
            )
        lines.append(line + "\n")
    return "".join(lines)


@ui_hooks.on_delta
def publish_delta(
    entries: tuple[DeltaEntry, ...],
    *,
    source: str,
    summary_text: str | None,
    use_text_width: bool,
    **facts: Unpack[EventFacts],
) -> None:
    """
    将数值变化发布为单段摘要包，生成文本为空时不发布。
    summary_text 非 None 时用作文本，为 None 时按变化项逐行生成，前后值俱在时行尾附前后值。
    Keyword arguments:
    entries -- tuple[DeltaEntry, ...]，数值变化项元组
    source -- str，事件来源标识
    summary_text -- str | None，整段显示文本
    use_text_width -- bool，为真时按配置的文本宽度折行
    facts -- EventFacts，可选事件事实关键字参数
    Return arguments:
    None -- 无返回值
    """
    text = summary_text if summary_text is not None else _delta_text(entries)
    if text:
        publish_summary(
            SummaryPayload((Text(text, use_text_width=use_text_width),))
        )


@settle_hooks.on_settle_text
def publish_settle_text(text: str) -> None:
    """
    将非空行为结算富文本连同末尾换行发布为摘要包，空文本不发布。
    Keyword arguments:
    text -- str，含行内样式标签的行为结算文本
    Return arguments:
    None -- 无返回值
    """
    if text:
        publish_summary(SummaryPayload((RichText(text), Text("\n"))))


@playthrough.on_filled
def publish_filled(text: str) -> None:
    """
    将非空设定表补齐提示以 FILLED_STYLE 样式发布为纯提示剧情包，空文本不发布。
    Keyword arguments:
    text -- str，补齐提示文本
    Return arguments:
    None -- 无返回值
    """
    if text:
        publish_story(StoryPayload(notice=(Text(text, style=FILLED_STYLE),)))
