"""UI 文本换行截断与 Tk 前端测量及标签清理线性化单元测试。"""

from __future__ import annotations

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

DRAW_CHILD = """
from unittest.mock import patch
from Script.Config import normal_config
normal_config.config_normal.text_width = 100
normal_config.config_normal.text_hight = 40
from Script.Core import flow_handle, io_init, py_cmd, text_handle
from Script.UI.Moudle import draw

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

printed, cmds, waits, calls = [], [], [], []
real_width = text_handle.get_text_index
def counting_width(value):
    calls.append(value)
    return real_width(value)

with (
    patch.object(io_init, "era_print", side_effect=lambda text, *a, **k: printed.append(text)),
    patch.object(py_cmd, "pcmd", side_effect=lambda text, *a, **k: cmds.append(text)),
    patch.object(flow_handle, "askfor_wait", side_effect=lambda: waits.append(1)),
    patch.object(text_handle, "get_text_index", side_effect=counting_width),
):
    d = draw.NormalDraw()
    d.width, d.text = 5, "A中文BC一二"
    d.draw()
    check("normal mixed CJK wrap", printed == ["A中文", "BC一", "二"], printed)

    printed.clear()
    d = draw.NormalDraw()
    d.width, d.text = 1, "中文"
    d.draw()
    check("narrow width single wide char progress", printed == ["中", "文"], printed)

    printed.clear()
    d = draw.WaitDraw()
    d.width, d.text = 4, "测试换行"
    d.draw()
    check("wait draw wraps and waits once", printed == ["测试", "换行"] and len(waits) == 1, (printed, waits))

    printed.clear()
    d = draw.LeftDraw()
    d.width, d.text = 6, "中文ABC"
    d.draw()
    check("left draw aligns only final line", printed == ["中文AB", "C     "], printed)

    printed.clear()
    d = draw.RightDraw()
    d.width, d.text = 6, "中文AB"
    d.draw()
    check("right draw single line", printed == ["中文AB"], printed)

    printed.clear()
    d = draw.CenterDraw()
    d.width, d.text = 6, "中文"
    d.draw()
    check("center draw pads both sides", printed == [" 中文 "], printed)

    cmds.clear()
    btn = draw.Button("测试长按钮标题ABCD", "1")
    btn.width = 8
    btn.draw()
    check("button truncates with tilde", cmds == ["测~"], cmds)

    cmds.clear()
    draw.CenterButton("测试", "2", 0).draw()
    check("zero-width button truncates to empty", cmds == [""], cmds)

    calls.clear()
    printed.clear()
    d = draw.NormalDraw()
    d.width, d.text = 20, "中文测试ABC123" * 40
    d.draw()
    check(
        "long wrap linear single-char width calls",
        "".join(printed) == d.text and len(calls) <= len(d.text) * 2 and all(len(arg) == 1 for arg in calls),
        (len(calls), len(d.text)),
    )

    calls.clear()
    cmds.clear()
    draw.LeftButton("长按钮文本XYZ" * 40, "3", 30).draw()
    check("long button truncation linear calls", cmds[0].endswith("~") and len(calls) <= 40, (cmds[0], len(calls)))
"""
"""在无静音子进程中验证 draw 文本换行与按钮截断边界及线性宽度测量的脚本。"""

TK_CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS
from Script.Config import normal_config
normal_config.config_normal.text_hight = 40
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {"icon_ok": object()}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.render import Renderer, SKETCH_TAG
from Script.Frontend.Tk.spans import SpanIndex
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.window import UNREAD
from Script.Protocol import ImageBatchOp, ImageButtonOp, ImageOp, StyleDefOp, TextOp

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

class SketchText:
    def __init__(self, initial_tags):
        self.tags = set(initial_tags)
        self.tag_names_calls = 0
        self.raised, self.deleted_tags = [], []
    def index(self, spec): return "1.0"
    def tag_names(self, index=None):
        self.tag_names_calls += 1
        return tuple(self.tags)
    def tag_configure(self, tag, **kwargs): self.tags.add(tag)
    def tag_bind(self, tag, seq, fn): pass
    def tag_raise(self, tag, above): self.raised.append((tag, above))
    def insert(self, index, text, tags=()): pass
    def delete(self, first, last): pass
    def tag_delete(self, *tags):
        self.deleted_tags.append(tags)
        for tag in tags: self.tags.discard(tag)

sketch_text = SketchText({"existing0", "existing1", "other"})
renderer = Renderer(NS(textbox=sketch_text), NS(), lambda cid: None)
style_ops = (
    [StyleDefOp(f"existing{i}", "#fff", "#000", "TkDefaultFont", 12, False, False, False) for i in range(2)]
    + [StyleDefOp(f"fresh{i}", "#fff", "#000", "TkDefaultFont", 12, False, False, False) for i in range(10)]
    + [TextOp("hi", ("existing0",))]
)
with renderer.sketch(style_ops):
    inside_tags = set(sketch_text.tags)
check("sketch queries tag_names once", sketch_text.tag_names_calls == 1, sketch_text.tag_names_calls)
check(
    "sketch raises only existing styles",
    len(sketch_text.raised) == 2 and {a for _, a in sketch_text.raised} == {"existing0", "existing1"},
    sketch_text.raised,
)
check(
    "sketch cleans up temporary tags on exit",
    not any(t.startswith(SKETCH_TAG) for t in sketch_text.tags)
    and any(t.startswith(SKETCH_TAG) for t in inside_tags)
    and len(sketch_text.deleted_tags) == 1
    and len(sketch_text.deleted_tags[0]) == 12,
    (sketch_text.deleted_tags, sketch_text.tags),
)

idx = SpanIndex()
for line in range(1, 501):
    idx.add_tooltip(f"{line}.0", f"{line}.5", f"tip_{line}")
    idx.add_button(f"b{line}", f"{line}.6", f"{line}.10", ("standard",), ("yellow",))
rem_btns, rem_tips = idx.trim_top(200)
check(
    "trim_top prunes deleted lines and offsets surviving lines",
    len(rem_btns) == 200
    and len(rem_tips) == 200
    and idx.tooltip_count() == 300
    and idx.tooltip_at("1.0") is not None
    and idx.tooltip_at("1.0").text == "tip_201"
    and idx.button_span("b201") == ("1.6", "1.10"),
    (len(rem_btns), len(rem_tips), idx.tooltip_count(), idx.button_span("b201")),
)
for line in range(301, 351):
    idx.add_tooltip(f"{line}.0", f"{line}.4", f"panel_{line}")
    idx.add_button(f"p{line}", f"{line}.5", f"{line}.9", ("standard",), ("yellow",))
p_btns, p_tips = idx.delete_range("301.0", "351.0")
check(
    "delete_range tail prunes panel spans while preserving history",
    len(p_btns) == 50
    and len(p_tips) == 50
    and idx.tooltip_count() == 300
    and idx.button_span("b500") == ("300.6", "300.10"),
    (len(p_btns), len(p_tips), idx.tooltip_count(), idx.button_span("b500")),
)
check(
    "trim_top zero is a no-op",
    idx.trim_top(0) == (set(), set()) and idx.tooltip_count() == 300,
    idx.tooltip_count(),
)

class SurfaceText:
    def __init__(self):
        self.lines, self.images, self.marks = [""], set(), {}
        self.yscrollcommand = "cb"
        self.full_get_calls = self.row_get_calls = 0
    def _end(self): return (len(self.lines), len(self.lines[-1]))
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"): return self._end()
        if spec in self.marks: return self.marks[spec]
        row_s, col_s = spec.split(".")
        row = int(row_s)
        return (row, len(self.lines[row - 1]) if col_s == "end" else int(col_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def compare(self, a, op, b):
        pa, pb = self._parse(a), self._parse(b)
        return pa >= pb if op == ">=" else pa < pb
    def mark_set(self, name, spec): self.marks[name] = self._parse(spec)
    def mark_gravity(self, name, side): pass
    def cget(self, key): return self.yscrollcommand
    def configure(self, **kwargs):
        if "yscrollcommand" in kwargs: self.yscrollcommand = kwargs["yscrollcommand"]
    def tag_names(self, index=None): return ()
    def tag_configure(self, tag, **kwargs): pass
    def tag_bind(self, tag, seq, fn): pass
    def tag_add(self, tag, first, last): pass
    def tag_delete(self, *tags): pass
    def insert(self, index, text, tags=()):
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
    def image_create(self, index, image=None):
        self.images.add(self._end())
        self.lines[-1] += " "
    def delete(self, first, last):
        if first == "1.0" and last == "end":
            self.lines, self.images = [""], set()
            return
        r1, c1 = self._parse(first)
        self.lines = self.lines[:r1]
        self.lines[r1 - 1] = self.lines[r1 - 1][:c1]
        self.images = {(r, c) for (r, c) in self.images if (r, c) < (r1, c1)}
    def get(self, first, last):
        if first == UNREAD and last == "end-1c": self.full_get_calls += 1
        self.row_get_calls += 1
        r1, c1 = self._parse(first)
        r2, c2 = self._parse(last)
        if r1 == r2: return self.lines[r1 - 1][c1:c2]
        return "\\n".join([self.lines[r1 - 1][c1:], *self.lines[r1 : r2 - 1], self.lines[r2 - 1][:c2]])
    def dump(self, first, last, image=False):
        r1, c1 = self._parse(first)
        r2, c2 = self._parse(last)
        return [("image", "img", f"{r}.{c}") for (r, c) in sorted(self.images) if (r1, c1) <= (r, c) < (r2, c2)]

class FakeWindow:
    def __init__(self, textbox):
        self.textbox, self.view, self.top = textbox, "follow", None
        self.order = NS(set=lambda v: None)
        self.root = NS(after_idle=lambda fn, *a: fn(*a))
    def end(self): return self.textbox.index("end-1c")
    def pixels(self, first, last): return (self.textbox._parse(last)[0] - self.textbox._parse(first)[0] + 1) * 20
    def set_view(self, mode): self.view = mode
    def show_cue(self, on): pass
    def apply_viewport(self): pass

stext = SurfaceText()
swin = FakeWindow(stext)
sren = Renderer(swin, NS(hide=lambda: None), lambda cid: None)
surface = TextSurface(swin, sren, lambda gen: None)
surface.draw((TextOp("   \\n\\n"), ImageBatchOp(()), ImageButtonOp("missing", "c0")))
check("blank and missing-image ops not visible", not surface.visible() and surface.body() == 0)
for i in range(100):
    surface.draw((TextOp(f"line {i}\\n"),))
    assert surface.visible()
check("visible never copies unread buffer across 100 lines", stext.full_get_calls == 0, stext.full_get_calls)
body_before = surface.body()
stext.row_get_calls = 0
for _ in range(30):
    surface.draw((TextOp("\\n"),))
    assert surface.body() == body_before
check("repeated trailing blank lines reuse cached body without rescanning", stext.row_get_calls == 0, stext.row_get_calls)
fit_blank = surface.fit((TextOp("  \\n\\n"),))
fit_vis = surface.fit((TextOp("candidate\\n\\n"),))
check("fit preserves cached body and measures visible candidates", fit_blank == body_before and fit_vis > body_before and surface.body() == body_before, (fit_blank, fit_vis, body_before))
surface.confirm()
check("confirm clears visible state", not surface.visible() and surface.body() == 0)
surface.draw((ImageOp("icon_ok"), TextOp("\\n\\n")))
check("embedded image counts as visible", surface.visible() and surface.body() > 0)
surface.clear("screen")
check("clear screen resets visible state", not surface.visible() and surface.body() == 0)
"""
"""在无窗口子进程中验证 Renderer.sketch、SpanIndex 线性裁剪与 TextSurface 线性化行为的脚本。"""


class UiTkLinearLoopsTest(FastTestCase):
    """验证 UI 文本换行/截断线性宽度累加与 Tk 前端测量及标签清理线性化行为。"""

    def _run_child(self, script: str, expected: int) -> None:
        result = subprocess.run(
            [sys.executable, "-c", script],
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
        self.assertEqual(len(checks), expected, result.stdout)

    def test_draw_wrap_and_truncate_preserve_boundaries_linearly(self) -> None:
        """断言子进程中 draw 文本换行、窄宽边界、按钮截断与线性宽度测量的 10 项检查全部通过。"""
        self._run_child(DRAW_CHILD, 10)

    def test_tk_sketch_tooltip_and_surface_linear_paths(self) -> None:
        """断言子进程中 Renderer.sketch、SpanIndex 与 TextSurface 的 13 项线性化检查全部通过。"""
        self._run_child(TK_CHILD, 13)
