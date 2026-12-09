"""Tk 前端启动阶段的常用字形、字体变体与进度条图片预热模块。"""

import time
from collections.abc import Sequence

from PIL.ImageTk import PhotoImage

from Script.Core import perf_hook
from Script.Frontend.Tk.bar_render import (
    DEFAULT_FILL_RGB,
    DEFAULT_TRACK_RGB,
    bar_dimensions,
    bar_metrics,
    render_bar_pil,
)
from Script.Frontend.Tk.window import Window

VARIANT_SAMPLE = "预热字体变体样本0123456789体力气力理智"
"""用于预热粗体、下划线与斜体变体的样本字符串。"""
VARIANTS = (("bold",), ("underline",), ("italic",))
"""预热阶段需要额外测量的字体样式修饰元组序列。"""


def warm_up(
    window: Window,
    family: str,
    size: int,
    sample_lines: Sequence[str] = (),
) -> None:
    """
    向文本框写入样本行、字体变体与单条平滑比例条样本并触发同步度量，打印耗时后清理样本内容与临时标签

    参数：
    window (Window) -- Tk 主窗口对象
    family (str) -- 预热使用的字体名称
    size (int) -- 预热使用的字号
    sample_lines (Sequence[str]) -- 后端预收集的预热样本行序列

    返回值类型：None
    """
    textbox = window.textbox
    tags = [f"warm_up_{index}" for index in range(len(VARIANTS) + 1)]
    textbox.tag_configure(tags[0], font=(family, size))
    for line in sample_lines:
        textbox.insert("end", line + "\n", (tags[0],))
    for tag, variant in zip(tags[1:], VARIANTS, strict=True):
        textbox.tag_configure(tag, font=(family, size, *variant))
        textbox.insert("end", VARIANT_SAMPLE + "\n", (tag,))
    char_w, height_px = bar_metrics(window.normal_font)
    w_px, h_px, fill_px = bar_dimensions(10, 5, 10, char_w, height_px)
    sample_bar = PhotoImage(
        render_bar_pil(DEFAULT_FILL_RGB, DEFAULT_TRACK_RGB, w_px, h_px, fill_px)
    )
    textbox.image_create("end", image=sample_bar)
    textbox.insert("end", "\n")
    start = time.perf_counter()
    try:
        textbox.tk.call(str(textbox), "sync")
    except Exception:
        pass
    duration = time.perf_counter() - start
    print(f"常用字符预热完毕，耗时 {duration:.2f} 秒")
    if perf_hook.enabled:
        perf_hook.hook_time("gui.metrics_sync", duration)
    textbox.delete("1.0", "end")
    for tag in tags:
        textbox.tag_delete(tag)
