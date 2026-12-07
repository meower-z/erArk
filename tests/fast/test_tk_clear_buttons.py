"""Tk 按钮批量清理单元测试：验证全量与局部清理的标签状态、悬停收尾、重复替换与 O(1) 标签调用数。"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

CHILD = """
import sys
from tkinter import END
from types import ModuleType, SimpleNamespace as NS

image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {"icon_a": object(), "icon_b": object()}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.render import BUTTON_TAG, Renderer
from Script.Protocol import ButtonOp, ClearButtonsOp, ImageButtonOp


class FakeText:
    def __init__(self):
        self.lines = [""]
        self.spans = {}
        self.bindings = {}
        self.tag_ops = []

    def _end(self):
        return f"{len(self.lines)}.{len(self.lines[-1])}"

    def tag_configure(self, tag_name, **kwargs):
        self.bindings.setdefault(tag_name, {})

    def tag_bind(self, tag_name, sequence, func):
        self.bindings.setdefault(tag_name, {})[sequence] = func

    def insert(self, index, text, tags=()):
        first = self._end()
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        last = self._end()
        self.spans.setdefault((first, last), set()).update(tags)

    def index(self, spec):
        if spec.startswith("@"):
            x_s, y_s = spec[1:].split(",")
            return f"{int(y_s)}.{int(x_s)}"
        return self._end()

    def image_create(self, index, image=None):
        self.lines[-1] += " "

    def tag_add(self, tag_name, first, last):
        self.tag_ops.append(("add", tag_name, first, last))
        self.spans.setdefault((first, last), set()).add(tag_name)

    def tag_remove(self, tag_name, first, last):
        self.tag_ops.append(("remove", tag_name, first, last))
        if first == "1.0" and last == END:
            for bucket in self.spans.values():
                bucket.discard(tag_name)
            return
        bucket = self.spans.get((first, last))
        if bucket is not None:
            bucket.discard(tag_name)

    def tags_at(self, span):
        return set(self.spans[span])


class FakeTooltip:
    def __init__(self):
        self.events = []

    def schedule(self, text, coords):
        self.events.append(("schedule", text, coords))

    def move(self, coords):
        self.events.append(("move", coords))

    def hide(self):
        self.events.append(("hide",))


def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)


def ev(span, x_root=10, y_root=20):
    line_s, col_s = span[0].split(".")
    return NS(x=int(col_s), y=int(line_s), x_root=x_root, y_root=y_root)


text = FakeText()
tooltip = FakeTooltip()
renderer = Renderer(NS(textbox=text), tooltip, lambda cid: None)
btn_bind = text.bindings[BUTTON_TAG]

# 1. 空按钮集调用 clear_buttons(None) 不触发任何 Tcl 标签调用或提示隐藏
text.tag_ops.clear()
tooltip.events.clear()
renderer.clear_buttons(None)
check(
    "clear_buttons on empty emits zero tag calls",
    text.tag_ops == [] and tooltip.events == [],
    (text.tag_ops, tooltip.events),
)

# 2. 60 个标准文本/图片按钮且无悬停时，全量清理仅发 1 次整窗移除 BUTTON_TAG
std_spans = []
img_spans = []
for i in range(50):
    renderer.render(
        ButtonOp(f"[{i}]", f"s_{i}", ("standard",), ("yellow",), f"tip_{i}")
    )
    std_spans.append(renderer.button_span(f"s_{i}"))
for i in range(10):
    renderer.render(ImageButtonOp("icon_a", f"i_{i}", f"itip_{i}"))
    img_spans.append(renderer.button_span(f"i_{i}"))

text.tag_ops.clear()
tooltip.events.clear()
renderer.render(ClearButtonsOp(None))
check(
    "full clear 60 standard+image buttons unhovered uses 1 Tcl tag call",
    len(text.tag_ops) == 1
    and text.tag_ops == [("remove", BUTTON_TAG, "1.0", END)]
    and renderer.button_spans() == {}
    and tooltip.events == []
    and all(text.tags_at(sp) == {"standard"} for sp in std_spans)
    and all(text.tags_at(sp) == set() for sp in img_spans),
    (len(text.tag_ops), text.tag_ops[:5], tooltip.events),
)

# 3. 60 个标准文本/图片按钮中悬停 1 个时，全量清理保持 O(1) 调用并取消悬停与提示
std_spans2 = []
for i in range(50):
    renderer.render(
        ButtonOp(f"<{i}>", f"h_{i}", ("standard",), ("yellow",), f"htip_{i}")
    )
    std_spans2.append(renderer.button_span(f"h_{i}"))
for i in range(10):
    renderer.render(ImageButtonOp("icon_a", f"hi_{i}"))
btn_bind["<Enter>"](ev(std_spans2[7]))
check(
    "hovered standard button has hover tag before clear",
    text.tags_at(std_spans2[7]) == {BUTTON_TAG, "yellow"},
    text.tags_at(std_spans2[7]),
)
text.tag_ops.clear()
tooltip.events.clear()
renderer.clear_buttons(None)
check(
    "full clear 60 buttons with 1 hovered stays O(1) and restores tags",
    len(text.tag_ops) <= 4
    and renderer.button_spans() == {}
    and tooltip.events == [("hide",)]
    and all(text.tags_at(sp) == {"standard"} for sp in std_spans2),
    (len(text.tag_ops), text.tag_ops, tooltip.events),
)

# 4. 自定义 normal_tags、多标签、含 standard 多标签、空样式与悬停自定义/图片按钮
renderer.render(ButtonOp("[c1]", "c1", ("red",), ("yellow",)))
renderer.render(
    ButtonOp(
        "[c2]",
        "c2",
        ("light gray", "base"),
        ("bright yellow", "accent"),
        "tip_c2",
    )
)
renderer.render(ButtonOp("[c3]", "c3", ("standard", "bold"), ("yellow",)))
renderer.render(ButtonOp("[c4]", "c4", (), ("yellow",)))
c1 = renderer.button_span("c1")
c2 = renderer.button_span("c2")
c3 = renderer.button_span("c3")
c4 = renderer.button_span("c4")
btn_bind["<Enter>"](ev(c2))
tooltip.events.clear()
renderer.clear_buttons(None)
check(
    "full clear custom, hovered multi-tag, mixed-standard, and empty-style buttons",
    text.tags_at(c1) == {"standard"}
    and text.tags_at(c2) == {"standard"}
    and text.tags_at(c3) == {"standard"}
    and text.tags_at(c4) == {"standard"}
    and tooltip.events == [("hide",)]
    and renderer.button_spans() == {},
    (
        text.tags_at(c1),
        text.tags_at(c2),
        text.tags_at(c3),
        text.tags_at(c4),
        tooltip.events,
    ),
)

# 5. 悬停图片按钮在全量清理时移除 BUTTON_TAG、不补 standard 且隐藏提示
renderer.render(ImageButtonOp("icon_b", "img_hov", "img_tip"))
sp_ih = renderer.button_span("img_hov")
btn_bind["<Enter>"](ev(sp_ih))
tooltip.events.clear()
text.tag_ops.clear()
renderer.clear_buttons(None)
check(
    "full clear hovered image button removes BUTTON_TAG and hides tooltip",
    text.tags_at(sp_ih) == set()
    and tooltip.events == [("hide",)]
    and text.tag_ops == [("remove", BUTTON_TAG, "1.0", END)],
    (text.tags_at(sp_ih), tooltip.events, text.tag_ops),
)

# 6. 局部清理保留未清除按钮及其悬停状态，再清理被悬停按钮时取消悬停并隐藏提示
renderer.render(ButtonOp("[pa]", "pa", ("red",), ("yellow",)))
renderer.render(ButtonOp("[pb]", "pb", ("standard",), ("yellow",), "tip_pb"))
renderer.render(ImageButtonOp("icon_a", "pimg"))
sp_pa = renderer.button_span("pa")
sp_pb = renderer.button_span("pb")
sp_pimg = renderer.button_span("pimg")
btn_bind["<Enter>"](ev(sp_pb))
tooltip.events.clear()
renderer.clear_buttons(("pa",))
check(
    "partial clear non-hovered preserves hovered sibling and image button",
    text.tags_at(sp_pa) == {"standard"}
    and text.tags_at(sp_pb) == {BUTTON_TAG, "yellow"}
    and text.tags_at(sp_pimg) == {BUTTON_TAG}
    and set(renderer.button_spans()) == {"pb", "pimg"}
    and tooltip.events == [],
    (text.tags_at(sp_pa), text.tags_at(sp_pb), text.tags_at(sp_pimg), tooltip.events),
)

renderer.clear_buttons(("pb",))
check(
    "partial clear hovered button unhovers and hides tooltip while keeping image",
    text.tags_at(sp_pb) == {"standard"}
    and text.tags_at(sp_pimg) == {BUTTON_TAG}
    and set(renderer.button_spans()) == {"pimg"}
    and tooltip.events == [("hide",)],
    (text.tags_at(sp_pb), text.tags_at(sp_pimg), tooltip.events),
)

renderer.clear_buttons(("pimg",))
check(
    "partial clear image button removes BUTTON_TAG without adding standard",
    text.tags_at(sp_pimg) == set() and renderer.button_spans() == {},
    (text.tags_at(sp_pimg), renderer.button_spans()),
)

# 7. 同命令编号按钮重复渲染替换旧按钮（含悬停旧按钮与图片按钮）
renderer.render(ButtonOp("[old]", "dup", ("red",), ("yellow",), "dup_tip"))
sp_old = renderer.button_span("dup")
btn_bind["<Enter>"](ev(sp_old))
tooltip.events.clear()
renderer.render(ButtonOp("[new]", "dup", ("standard",), ("yellow",)))
sp_new = renderer.button_span("dup")
check(
    "duplicate ButtonOp clears old hovered span and activates new span",
    text.tags_at(sp_old) == {"standard"}
    and text.tags_at(sp_new) == {BUTTON_TAG, "standard"}
    and tooltip.events == [("hide",)],
    (text.tags_at(sp_old), text.tags_at(sp_new), tooltip.events),
)

renderer.render(ImageButtonOp("icon_a", "dup_img", "old_itip"))
sp_iold = renderer.button_span("dup_img")
renderer.render(ImageButtonOp("icon_b", "dup_img", "new_itip"))
sp_inew = renderer.button_span("dup_img")
check(
    "duplicate ImageButtonOp clears old BUTTON_TAG and activates new image",
    text.tags_at(sp_iold) == set()
    and text.tags_at(sp_inew) == {BUTTON_TAG},
    (text.tags_at(sp_iold), text.tags_at(sp_inew)),
)
# 8. 带 .tk 句柄的真实文本框路径将彩色按钮、标准按钮、图片按钮与悬停按钮合并为单次 Tcl apply 调用
class FakeTkText(FakeText):
    def __init__(self):
        super().__init__()
        self.tk_calls = []
        self.tk = NS(call=self._tk_call)

    def __str__(self):
        return ".!fake_text"

    def _tk_call(self, *args):
        self.tk_calls.append(args)
        _, _, _, ops = args
        for kind, tag, *idx in ops:
            fn = self.tag_remove if kind == "remove" else self.tag_add
            for i in range(0, len(idx), 2):
                fn(tag, idx[i], idx[i + 1])


tk_text = FakeTkText()
tk_tip = FakeTooltip()
tk_ren = Renderer(NS(textbox=tk_text), tk_tip, lambda cid: None)
tk_bind = tk_text.bindings[BUTTON_TAG]
tk_std, tk_col, tk_img = [], [], []
for i in range(20):
    tk_ren.render(ButtonOp(f"[s{i}]", f"ts_{i}", ("standard",), ("yellow",)))
    tk_std.append(tk_ren.button_span(f"ts_{i}"))
for i in range(15):
    color = ("green", "cyan", "deep_gray")[i % 3]
    tk_ren.render(ButtonOp(f"[c{i}]", f"tc_{i}", (color,), ("yellow",), "ctip"))
    tk_col.append(tk_ren.button_span(f"tc_{i}"))
for i in range(5):
    tk_ren.render(ImageButtonOp("icon_a", f"ti_{i}"))
    tk_img.append(tk_ren.button_span(f"ti_{i}"))
tk_bind["<Enter>"](ev(tk_col[0]))
tk_text.tk_calls.clear()
tk_tip.events.clear()
tk_ren.clear_buttons(None)
check(
    "tk batch path clears 40 mixed+colored+hovered buttons in 1 Tcl call",
    len(tk_text.tk_calls) == 1
    and tk_text.tk_calls[0][0] == "apply"
    and tk_text.tk_calls[0][2] == ".!fake_text"
    and tk_ren.button_spans() == {}
    and tk_tip.events == [("hide",)]
    and all(tk_text.tags_at(sp) == {"standard"} for sp in (*tk_std, *tk_col))
    and all(tk_text.tags_at(sp) == set() for sp in tk_img),
    (len(tk_text.tk_calls), tk_tip.events),
)
"""
"""在无窗口子进程中验证 Renderer.clear_buttons 的全量批清、局部清理、悬停处理、重复替换与单次 Tcl 批调用行为的脚本。"""


class TkClearButtonsTest(FastTestCase):
    """验证 `Renderer.clear_buttons` 标签状态正确性与全量清理 O(1) Tcl 调用数的单元测试类。"""

    def test_clear_buttons_batch_partial_hover_and_duplicate_replacement(
        self,
    ) -> None:
        """断言子进程中全量 O(1) 批清、自定义样式、局部清理、悬停、重复替换与单次 Tcl 批调用共 12 项检查全部通过。"""
        result = subprocess.run(
            [sys.executable, "-c", CHILD],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        checks = [
            line
            for line in result.stdout.splitlines()
            if line.startswith(("ok ", "BAD "))
        ]
        self.assertEqual([c for c in checks if c.startswith("BAD ")], [])
        self.assertEqual(len(checks), 12, result.stdout)
