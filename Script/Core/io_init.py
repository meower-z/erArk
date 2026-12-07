# -*- coding: UTF-8 -*-
"""游戏后端与协议端口之间的 IO 适配层，负责发送渲染操作与叙事包、清屏、同步前端配置与阻塞请求玩家输入。"""

import secrets
import sys
from collections.abc import Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from typing import Literal, NoReturn

from Script.Config import normal_config
from Script.Core import perf_hook
from Script.Protocol import (
    BarOp,
    BgColorOp,
    ButtonOp,
    ClearButtonsOp,
    DiagnosticLevel,
    ExitReason,
    FrontendInitConfig,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    NarrativeOp,
    SessionCancelled,
    StorySegment,
    StyleDefOp,
    TextOp,
    ThreadedUiPort,
    UiPort,
)

TEXT_LIMIT = sys.maxsize
"""调用 `ask_text` 时传给端口的文本长度上限，取 `sys.maxsize` 表示不限制输入长度。"""
_port: UiPort = ThreadedUiPort(secrets.token_hex(16))
type Channel = Literal["narrative", "panel"]
_channel: Channel = "narrative"
"""当前经 `_emit` 发送的非按钮渲染操作所走的输出通道名，取值为 "narrative" 或 "panel"，默认为 "narrative"。"""


def configure(port: UiPort) -> None:
    """
    替换后端当前使用的通信端口实例

    参数：
    port (UiPort) -- 新的后端通信端口

    返回值类型：None
    """
    global _port
    _port = port


def apply_frontend_config(config: FrontendInitConfig) -> None:
    """
    将前端初始配置中的窗口尺寸、文本宽度与字号写入全局 `normal_config.config_normal`

    参数：
    config (FrontendInitConfig) -- 前端上报的窗口与字号配置

    返回值类型：None
    """
    normal = normal_config.config_normal
    normal.window_width = config.window_width
    normal.window_hight = config.window_height
    normal.text_width = config.text_width
    normal.font_size = config.font_size
    normal.order_font_size = config.font_size - 2


def _count(kind: str = "") -> None:
    if not perf_hook.enabled:
        return
    if not perf_hook.get_mark("flow.screen_first_msg"):
        perf_hook.mark("flow.screen_first_msg")
    perf_hook.hook_count("flow.msg_total")
    if kind:
        perf_hook.hook_count(kind)


@contextmanager
def channel(name: Channel) -> Generator[None]:
    """将块内非按钮输出切至通道 name。正常退出或抛出任意异常时恢复原通道。支持嵌套。本函数也可作装饰器使用。"""
    global _channel
    outer, _channel = _channel, name
    try:
        yield
    finally:
        _channel = outer


def is_panel_channel() -> bool:
    """返回当前非按钮渲染操作是否处于交互面板输出通道。"""
    return _channel == "panel"


def begin_panel_frame(*, discard_buffered: bool = True) -> None:
    """
    通知端口下一帧面板采用整帧覆写。

    参数：
    discard_buffered (bool) -- 为真时丢弃缓冲中过期的非样式面板指令，为假时保留已缓冲反馈，默认为 True

    返回值类型：None
    """
    _port.begin_panel_frame(discard_buffered=discard_buffered)


def _emit(op: NarrativeOp, kind: str = "") -> None:
    _count(kind)
    (_port.emit_panel if _channel == "panel" else _port.emit_narrative)(op)


def _style(style: str | tuple[str, ...]) -> tuple[str, ...]:
    return (style,) if isinstance(style, str) else tuple(style)


def ask_choice(valid_ids: tuple[str, ...]) -> str:
    """
    标记本屏入队完成并阻塞等待前端从指定合法选项中返回选择

    参数：
    valid_ids (tuple[str, ...]) -- 本次提示允许接受的选项编号元组

    返回值类型：str -- 前端提交的原始选项文本
    """
    perf_hook.mark("flow.enqueue_done")
    return _port.choose(valid_ids).raw_value


def ask_text(allow_empty: bool) -> str:
    """
    标记本屏入队完成、关闭跳过暂停并阻塞等待前端返回自由文本

    参数：
    allow_empty (bool) -- 是否允许前端提交空字符串

    返回值类型：str -- 前端提交的文本内容
    """
    perf_hook.mark("flow.enqueue_done")
    return _port.input_text(TEXT_LIMIT, allow_empty=allow_empty).text


def wait_continue() -> None:
    """
    标记本屏入队完成并调用端口暂停，跳过模式开启且允许跳过时端口会在刷出缓冲后立即返回

    参数：无

    返回值类型：None
    """
    perf_hook.mark("flow.enqueue_done")
    _port.pause()


def set_skip_pauses(enabled: bool) -> None:
    """
    向端口设置跳过可跳过暂停的开关状态

    参数：
    enabled (bool) -- 为 True 时开启跳过暂停，为 False 时关闭

    返回值类型：None
    """
    _port.set_skip_pauses(enabled)


def flush() -> None:
    """
    立即刷出端口中已缓冲的渲染操作

    参数：无

    返回值类型：None
    """
    _port.flush()


def flushing[T](items: Iterable[T]) -> Iterator[T]:
    """
    逐项产出可迭代对象中的元素，并在调用方处理完每一项后调用 `flush()` 立即刷出缓冲输出

    参数：
    items (Iterable[T]) -- 待逐项处理的数据流

    返回值类型：Iterator[T] -- 依次产出 `items` 元素的迭代器
    """
    for item in items:
        yield item
        flush()


def end_session(reason: ExitReason = "normal") -> NoReturn:
    """
    向端口发送会话结束事件并抛出 `SessionCancelled` 以正常退出游戏流程线程

    参数：
    reason (ExitReason) -- 会话结束原因，默认 "normal"

    返回值类型：NoReturn -- 始终抛出 `SessionCancelled`
    """
    _port.finish(reason)
    raise SessionCancelled(reason)


def era_print(
    string: str, style: str | tuple[str, ...] = "standard", tooltip: str = ""
) -> None:
    """
    向端口发送一条带样式与可选悬停提示的文本渲染操作

    参数：
    string (str) -- 要显示的文本内容
    style (str | tuple[str, ...]) -- 单个样式名或样式名元组
    tooltip (str) -- 鼠标悬停提示文本，为空时不绑定提示

    返回值类型：None
    """
    _emit(TextOp(string, _style(style), tooltip or ""), "flow.msg_text")


def emit_story(segments: Sequence[StorySegment]) -> None:
    """
    向端口整包发送剧情包并按到达顺序保留各分段，不受当前输出通道影响。

    参数：
    segments (Sequence[StorySegment]) -- 按呈现顺序排列的提示与剧情分段序列

    返回值类型：None -- 分段为空或含非法对象时端口抛错
    """
    _port.emit_story(segments=segments)
    _count("flow.msg_story")


def preview_story(segments: Sequence[StorySegment]) -> None:
    """
    向端口立即发送一条实时剧情预览，作为后续闭合剧情包的增量部分，不受当前输出通道影响。

    参数：
    segments (Sequence[StorySegment]) -- 本次新增的有序提示与剧情分段序列

    返回值类型：None -- 分段为空或含非法对象时端口抛错
    """
    _port.preview_story(segments)
    _count("flow.msg_preview")


def emit_summary(ops: Sequence[NarrativeOp]) -> None:
    """
    向端口整包发送摘要包，不受当前输出通道影响。

    参数：
    ops (Sequence[NarrativeOp]) -- 数值与数据汇总的叙事指令

    返回值类型：None -- ops 为空或含非叙事指令时端口抛错
    """
    _port.emit_summary(ops)
    _count("flow.msg_summary")


def emit_diagnostic(
    level: DiagnosticLevel,
    summary: str,
    *,
    detail: str = "",
    source: str = "",
    count: int = 1,
) -> None:
    """
    向当前端口的带外通道发送一条诊断通知，不刷出缓冲也不受当前输出通道影响。

    参数：
    level (DiagnosticLevel) -- 诊断级别（"info"、"warning" 或 "error"）
    summary (str) -- 非空诊断摘要
    detail (str) -- 可选附加详情，默认为空
    source (str) -- 可选来源标识，默认为空
    count (int) -- 非负诊断计数，默认为 1

    返回值类型：None
    """
    port = _port
    port.emit_diagnostic(
        level,
        summary,
        detail=detail,
        source=source,
        count=count,
    )


def image_print(image_name: str, tooltip: str = "") -> None:
    """
    向端口发送单张带可选悬停提示的图片渲染操作

    参数：
    image_name (str) -- 图片资源名
    tooltip (str) -- 鼠标悬停提示文本，为空时不绑定提示

    返回值类型：None
    """
    _emit(ImageOp(image_name, tooltip or ""), "flow.msg_image")


def image_list_print(image_name_list: list[str]) -> None:
    """
    向端口批量发送多张图片的渲染操作，列表为空时直接返回

    参数：
    image_name_list (list[str]) -- 按显示顺序排列的图片资源名列表

    返回值类型：None
    """
    if not image_name_list:
        return
    if perf_hook.enabled:
        perf_hook.hook_count("flow.msg_image", len(image_name_list))
    _emit(ImageBatchOp(tuple(image_name_list)), "flow.msg_image_batch")


def bar_print(
    fill_asset: str,
    track_asset: str,
    width: int,
    value: int,
    max_value: int,
) -> None:
    """
    向端口发送单条比例条渲染操作，width 不大于 0 时直接返回

    参数：
    fill_asset (str) -- 进度填充色来源资源名
    track_asset (str) -- 背景底轨色来源资源名
    width (int) -- 比例条字符列宽
    value (int) -- 当前数值
    max_value (int) -- 最大数值

    返回值类型：None
    """
    if width <= 0:
        return
    _emit(
        BarOp(fill_asset, track_asset, width, value, max_value),
        "flow.msg_bar",
    )


def clear_screen() -> None:
    """
    向端口发送清空屏幕内容的指令

    参数：无

    返回值类型：None
    """
    _count()
    _port.clear("screen")


def frame_style_def(
    style_name: str,
    foreground: str,
    background: str,
    font: str,
    fontsize: int,
    bold: bool,
    underline: bool,
    italic: bool,
) -> None:
    """
    向端口发送一条富文本样式定义操作

    参数：
    style_name (str) -- 样式名称
    foreground (str) -- 前景色
    background (str) -- 背景色
    font (str) -- 字体名称
    fontsize (int) -- 字号大小
    bold (bool) -- 是否加粗
    underline (bool) -- 是否加下划线
    italic (bool) -- 是否斜体

    返回值类型：None
    """
    _emit(
        StyleDefOp(
            style_name,
            foreground,
            background,
            font,
            fontsize,
            bold,
            underline,
            italic,
        )
    )


def set_background(color: str) -> None:
    """
    向端口发送修改文本框背景色的操作

    参数：
    color (str) -- 目标背景色字符串

    返回值类型：None
    """
    _emit(BgColorOp(color))


def clear_order() -> None:
    """
    向端口发送清空输入框内容的指令

    参数：无

    返回值类型：None
    """
    _count()
    _port.clear("input")


def io_print_cmd(
    cmd_str: str,
    cmd_number: int | str,
    normal_style: str = "standard",
    on_style: str = "onbutton",
    tooltip: str = "",
) -> None:
    """
    向端口发送一个文本命令按钮的渲染操作

    参数：
    cmd_str (str) -- 按钮显示文字
    cmd_number (int | str) -- 按钮对应的命令编号
    normal_style (str) -- 常态样式名
    on_style (str) -- 鼠标悬停样式名
    tooltip (str) -- 悬停提示文本

    返回值类型：None
    """
    op = ButtonOp(
        cmd_str,
        str(cmd_number),
        _style(normal_style),
        _style(on_style),
        tooltip or "",
    )
    _count("flow.msg_cmd")
    _port.emit_panel(op)


def io_print_image_cmd(
    cmd_str: str, cmd_number: int | str, tooltip: str = ""
) -> None:
    """
    向端口发送一个图片命令按钮的渲染操作

    参数：
    cmd_str (str) -- 按钮图片资源名
    cmd_number (int | str) -- 按钮对应的命令编号
    tooltip (str) -- 悬停提示文本

    返回值类型：None
    """
    _count()
    _port.emit_panel(ImageButtonOp(cmd_str, str(cmd_number), tooltip or ""))


def io_clear_cmd(*cmd_numbers: int | str) -> None:
    """
    向端口发送清除指定或全部命令按钮的操作

    参数：
    cmd_numbers (int | str) -- 要清除的命令编号，不传时清除当前全部按钮

    返回值类型：None
    """
    ids = tuple(str(number) for number in cmd_numbers) if cmd_numbers else None
    _count()
    _port.emit_panel(ClearButtonsOp(ids))
