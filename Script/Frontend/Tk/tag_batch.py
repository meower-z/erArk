"""Tk 文本框按钮样式标签的批量规划与单次 Tcl 调用执行模块。"""

from collections.abc import Callable, Sequence
from tkinter import END, Text

from Script.Frontend.Tk.spans import ButtonSpan

_TAG_BATCH_TCL = "{w ops} {foreach op $ops {$w tag {*}$op}}"
"""在单次 Python→Tcl 调用内顺序执行多条 `$w tag` 子命令的 Tcl 匿名过程。"""


def clear_button_tags(
    textbox: Text,
    spans: Sequence[ButtonSpan],
    tk_range: Callable[[ButtonSpan], tuple[str, str]],
    button_tag: str,
    clear_all: bool,
    hovered_id: str | None,
) -> None:
    """
    规划并批量执行按钮清理所需的全部标签移除与 `standard` 恢复操作。
    在真实 Tk 文本框上合并为单次 Tcl 调用以避免多线程 GIL 争用，在测试替身上逐对回退调用。

    参数：
    textbox (Text) -- 目标 Tk 文本框或测试替身
    spans (Sequence[ButtonSpan]) -- 本次待清理的按钮跨度序列
    tk_range (Callable[[ButtonSpan], tuple[str, str]]) -- 按钮跨度到 Tk 起止索引对的换算函数
    button_tag (str) -- 活跃命令按钮共用的共享交互标签名
    clear_all (bool) -- 是否为全量清按钮（为真时整窗一次移除共享标签）
    hovered_id (str | None) -- 清理前处于悬停状态的按钮编号（不在 spans 中时忽略）

    返回值类型：None
    """
    if not spans:
        return
    removes: dict[str, list[str]] = {}
    add_standard: list[str] = []
    if clear_all:
        removes[button_tag] = ["1.0", END]
    for span in spans:
        is_hovered = span.command_id == hovered_id and not span.is_image
        tags = span.normal_tags
        if (
            clear_all
            and not is_hovered
            and (span.is_image or tags == ("standard",))
        ):
            continue
        first, last = tk_range(span)
        if not clear_all:
            removes.setdefault(button_tag, []).extend((first, last))
        drop = (*tags, *span.hover_tags) if is_hovered else tags
        for tag in drop:
            if tag != "standard":
                removes.setdefault(tag, []).extend((first, last))
        if not span.is_image and (is_hovered or "standard" not in tags):
            add_standard.extend((first, last))
    ops = [("remove", tag, *idx) for tag, idx in removes.items()]
    if add_standard:
        ops.append(("add", "standard", *add_standard))
    if not ops:
        return
    if hasattr(textbox, "tk"):
        textbox.tk.call("apply", _TAG_BATCH_TCL, str(textbox), ops)
        return
    for kind, tag, *idx in ops:
        fn = textbox.tag_remove if kind == "remove" else textbox.tag_add
        for i in range(0, len(idx), 2):
            fn(tag, idx[i], idx[i + 1])
