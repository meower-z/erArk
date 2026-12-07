"""
Tk 前端面板退场叙事隔断空白与同帧收起回归单元测试。
覆盖面板转叙事、面板切面板、多停顿与超页分页、跳过暂停、视口缩放与隐藏窗口、清屏、滚动裁剪、
中段删除后悬停/提示/图片/比例条坐标同步，以及重连快照回放。
"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

SPACER_CHILD = """
import sys, tempfile, time
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from PIL import Image
from Script.Config import normal_config
normal_config.config_normal.text_hight = 6
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.bar_render import BarImageCache
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.image_loader import AsyncImageLoader
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import PANEL_START, UNREAD
from Script.Protocol import (
    AttachmentSnapshot, BarOp, ButtonOp, Choose, ImageOp, PanelChunk,
    Pause, SkipPauses, StoryPacket, SummaryPacket, TextOp,
)
from Script.Protocol._projection import Projection

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

class BufferText:
    def __init__(self, viewable=True):
        self.lines, self.marks, self.tags = [""], {}, {}
        self.viewable, self.yscrollcommand = viewable, ""
        self.images, self.configured, self._img_seq = {}, [], 0
    def _end(self):
        return (len(self.lines), len(self.lines[-1]))
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"):
            return self._end()
        if spec == "end-2c":
            r, c = self._end()
            return (r, c - 1) if c > 0 else ((r - 1, len(self.lines[r - 2])) if r > 1 else (1, 0))
        if spec in self.marks:
            return self.marks[spec]
        r_s, c_s = spec.split(".")
        r = int(r_s)
        return (r, len(self.lines[r - 1]) if c_s == "end" else int(c_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def compare(self, a, op, b):
        pa, pb = self._parse(a), self._parse(b)
        return pa >= pb if op == ">=" else (pa < pb if op == "<" else pa == pb)
    def mark_set(self, name, spec):
        self.marks[name] = self._parse(spec)
    def mark_gravity(self, name, side): pass
    def mark_unset(self, *names):
        for name in names:
            self.marks.pop(name, None)
    def mark_names(self): return tuple(self.marks.keys())
    def winfo_viewable(self): return 1 if self.viewable else 0
    def cget(self, key): return self.yscrollcommand if key == "yscrollcommand" else ""
    def configure(self, **kwargs):
        if "yscrollcommand" in kwargs:
            self.yscrollcommand = kwargs["yscrollcommand"]
    def after_idle(self, fn, *args): pass
    def tag_names(self, index=None): return tuple(self.tags.keys())
    def tag_configure(self, tag, **kwargs): self.tags.setdefault(tag, True)
    def tag_bind(self, tag, seq, fn): pass
    def tag_add(self, tag, first, last): self.tags.setdefault(tag, True)
    def tag_remove(self, tag, first, last): pass
    def tag_delete(self, *tags):
        for t in tags:
            self.tags.pop(t, None)
    def insert(self, index, text, tags=()):
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        for t in tags:
            self.tags.setdefault(t, True)
    def image_create(self, index, image=None):
        self._img_seq += 1
        slot = f"img{self._img_seq}"
        self.lines[-1] += "\\x00"
        self.images[slot] = image
        return slot
    def image_configure(self, slot, image=None):
        self.images[slot] = image
        self.configured.append((slot, image))
    def delete(self, first, last):
        if first == "1.0" and last == "end":
            self.lines = [""]
            return
        r1, c1 = self._parse(first)
        if last in ("end-1c", "end"):
            self.lines = self.lines[:r1]
            self.lines[r1 - 1] = self.lines[r1 - 1][:c1]
            for name, pos in list(self.marks.items()):
                if pos > (r1, c1):
                    self.marks[name] = (r1, c1)
            return
        r2, c2 = self._parse(last)
        self.lines[r1 - 1 : r2] = [self.lines[r1 - 1][:c1] + self.lines[r2 - 1][c2:]]
        delta = r2 - r1
        for name, pos in list(self.marks.items()):
            if (r1, c1) < pos <= (r2, c2):
                self.marks[name] = (r1, c1)
            elif pos > (r2, c2):
                self.marks[name] = (r1, c1 + pos[1] - c2) if pos[0] == r2 else (pos[0] - delta, pos[1])
    def get(self, first, last=None):
        r1, c1 = self._parse(first)
        if last is None:
            line = self.lines[r1 - 1]
            return line[c1 : c1 + 1] if c1 < len(line) else "\\n"
        r2, c2 = self._parse(last)
        if r1 == r2:
            return self.lines[r1 - 1][c1:c2]
        return "\\n".join([self.lines[r1 - 1][c1:], *self.lines[r1 : r2 - 1], self.lines[r2 - 1][:c2]])
    def dump(self, first, last, image=False):
        return [("image", "x", first)] if image and "\\x00" in self.get(first, last) else []
    def content(self):
        return "\\n".join(self.lines)

class FakeWin:
    def __init__(self, tb, height=100, line_px=10):
        self.textbox, self.view, self.top = tb, "follow", None
        self.height_px, self.line_px = height, line_px
        self.order = NS(set=lambda v: None)
        self.root = NS(after_idle=lambda fn, *a: fn(*a))
        self.viewport_calls = 0
    def inner(self):
        return self.height_px
    def end(self):
        return "end-1c" if self.textbox.get("end-2c") == "\\n" else "end"
    def pixels(self, first, last):
        return max(0, self.textbox._parse(last)[0] - self.textbox._parse(first)[0]) * self.line_px
    def set_view(self, mode):
        self.view = mode
    def show_cue(self, on):
        pass
    def apply_viewport(self):
        self.viewport_calls += 1

def make_stack(height=100, line_px=10, viewable=True, loader=None):
    tb = BufferText(viewable=viewable)
    win = FakeWin(tb, height=height, line_px=line_px)
    tip = Tooltip.__new__(Tooltip)
    tip._textbox = tb
    tip.hidden = 0
    tip.hide = lambda: setattr(tip, "hidden", tip.hidden + 1)
    tip.schedule = lambda *a: None
    tip.move = lambda *a: None
    bars = BarImageCache(10, 12, photo_factory=lambda im: ("bar", im.size))
    ren = Renderer(win, tip, lambda cid: None, bar_cache=bars, image_loader=loader)
    holder = []
    surf = TextSurface(win, ren, lambda gen: holder[0].settled(gen))
    port = NS(submit=lambda r: True, controls=lambda e: True)
    pager = Pager(InputGate(1), surf, port, lambda: None)
    holder.append(pager)
    return tb, win, tip, bars, ren, surf, pager

tb, win, tip, bars, ren, surf, pager = make_stack(height=105, line_px=10)
pager.receive((
    PanelChunk("s", 1, (TextOp("title\\n"), ButtonOp("[0]\\n", "0")), replace=True),
    Choose("s", 2, 1, 1, ("0",)),
))
pager.answer("0", "button")
pager.receive((
    StoryPacket("s", 3, story=(TextOp("intro\\n"),)),
    PanelChunk("s", 4, (ButtonOp("[1]\\n", "1"),), replace=True),
    Choose("s", 5, 1, 2, ("1",)),
))
check("empty history skips spacer on first panel dismiss", tb.content() == "intro\\n", repr(tb.content()))
pager.proceed()
check("first narrative followed directly by panel without leading blank", tb.content() == "intro\\n[1]\\n", repr(tb.content()))

pager.answer("1", "button")
pager.receive((StoryPacket("s", 6, story=(TextOp("round2 a\\n"),)), Pause("s", 7, 1, 3)))
check("panel->narrative inserts ceil(105/10)=11 blank spacer lines", tb.content() == "intro\\n" + "\\n" * 11 + "round2 a\\n", repr(tb.content()))
check("unread span excludes spacer height", surf.span() == 10 and surf.body() == 10, (surf.span(), surf.body()))
pager.proceed()
pager.receive((
    StoryPacket("s", 8, story=(TextOp("round2 b\\n"),)),
    SummaryPacket("s", 9, (TextOp("stat +1\\n"),)),
    PanelChunk("s", 10, (ButtonOp("[2]\\n", "2"),), replace=True),
    Choose("s", 11, 1, 4, ("2",)),
))
pager.proceed()
win.viewport_calls = 0
pager.proceed()
check("multi-pause collapses spacer to 1 blank line on next panel same frame", tb.content() == "intro\\n\\nround2 a\\nround2 b\\nstat +1\\n[2]\\n" and win.viewport_calls == 1, (repr(tb.content()), win.viewport_calls))

pager.answer("2", "button")
pager.receive((PanelChunk("s", 12, (ButtonOp("[3]\\n", "3"),), replace=True), Choose("s", 13, 1, 5, ("3",))))
check("panel->panel switch never inserts spacer", tb.content() == "intro\\n\\nround2 a\\nround2 b\\nstat +1\\n[3]\\n", repr(tb.content()))

pager.answer("3", "button")
pager.receive((
    StoryPacket("s", 14, story=(TextOp("".join(f"big {i}\\n" for i in range(25))),)),
    PanelChunk("s", 15, (ButtonOp("[4]\\n", "4"),), replace=True),
    Choose("s", 16, 1, 6, ("4",)),
))
tops = []
while pager.gate.holding:
    tops.append(win.top)
    pager.proceed()
check("overflow pagination steps cleanly with spacer active", tops == [0, 89, None] and "stat +1\\n\\nbig 0\\n" in tb.content() and tb.content().endswith("big 24\\n[4]\\n"), (tops, repr(tb.content()[-30:])))

pager.answer("4", "button")
pager.receive((
    SkipPauses("s", 17, True),
    StoryPacket("s", 18, story=(TextOp("fast\\n"),)),
    PanelChunk("s", 19, (ButtonOp("[5]\\n", "5"),), replace=True),
    Choose("s", 20, 1, 7, ("5",)),
))
check("skip pauses collapses spacer to 1 blank line", tb.content().endswith("big 24\\n\\nfast\\n[5]\\n"), repr(tb.content()[-30:]))

tb2, _, _, _, _, surf2, _ = make_stack(height=100, line_px=10)
surf2.draw((TextOp("no_nl"),))
surf2.confirm()
surf2.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf2.dismiss_panel()
surf2.draw((TextOp("after\\n"),))
surf2.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("mid-line history col>0 still collapses to 1 visible blank line", tb2.content() == "no_nl\\n\\nafter\\n[1]\\n", repr(tb2.content()))

tb_empty, _, _, _, _, surf_empty, _ = make_stack(height=100, line_px=10)
surf_empty.draw((TextOp("old\\n"),))
surf_empty.confirm()
surf_empty.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf_empty.dismiss_panel()
surf_empty.draw((ImageOp("missing_asset"),))
surf_empty.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("zero-char narrative collapses spacer to 0 blank lines", tb_empty.content() == "old\\n[1]\\n", repr(tb_empty.content()))

tb3, win3, _, _, _, surf3, _ = make_stack(height=60, line_px=10)
surf3.draw((TextOp("h1\\n"),))
surf3.confirm()
surf3.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf3.dismiss_panel()
lines_60 = tb3.content().count("\\n") - 1
surf3.draw((TextOp("n1\\n"),))
win3.height_px = 140
surf3.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
surf3.dismiss_panel()
lines_140 = tb3.content().split("n1\\n", 1)[1].count("\\n")
surf3.draw((TextOp("n2\\n"),))
surf3.draw_panel((ButtonOp("[2]\\n", "2"),), replace=True)
check("viewport resize updates spacer height dynamically and collapses cleanly", lines_60 == 6 and lines_140 == 14 and tb3.content() == "h1\\n\\nn1\\n\\nn2\\n[2]\\n", (lines_60, lines_140, repr(tb3.content())))

tb4, _, _, _, _, surf4, _ = make_stack(height=100, line_px=10, viewable=False)
surf4.draw((TextOp("h1\\n"),))
surf4.confirm()
surf4.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf4.dismiss_panel()
hidden_mid = tb4.content()
surf4.draw((TextOp("hid\\n"),))
tb4.viewable = True
surf4.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("hidden window falls back to 1 blank line without stalling and collapses cleanly", hidden_mid == "h1\\n\\n" and tb4.content() == "h1\\n\\nhid\\n[1]\\n", (repr(hidden_mid), repr(tb4.content())))

tb5, _, _, _, _, surf5, _ = make_stack(height=100, line_px=10)
surf5.draw((TextOp("h1\\n"),))
surf5.confirm()
surf5.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf5.dismiss_panel()
surf5.clear("screen")
surf5.draw((TextOp("fresh\\n"),))
surf5.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("clear screen resets spacer state and leaves clean buffer", tb5.content() == "fresh\\n[1]\\n" and set(tb5.marks) == {UNREAD, PANEL_START}, (repr(tb5.content()), tb5.marks))

normal_config.config_normal.text_hight = 4
tb6, _, _, _, ren6, surf6, _ = make_stack(height=60, line_px=10)
for i in range(36):
    surf6.draw((TextOp(f"h{i}\\n", tooltip=f"ht{i}"),))
surf6.confirm()
surf6.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf6.dismiss_panel()
surf6.draw((TextOp("after_trim\\n", tooltip="st_after"),))
surf6.confirm()
bias_after_partial = ren6._bar_bias
surf6.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
after_idx = next(i + 1 for i, ln in enumerate(tb6.lines) if ln == "after_trim")
tip_after = ren6._spans.tooltip_at(f"{after_idx}.1")
check("partial history trim above spacer keeps 1 blank line and shifts spans with nonzero bias", bias_after_partial > 0 and tb6.lines[after_idx - 2] == "" and tb6.lines[after_idx - 3].startswith("h") and tip_after is not None and tip_after.text == "st_after", (bias_after_partial, after_idx, tb6.lines[after_idx - 3 : after_idx], tip_after))

normal_config.config_normal.text_hight = 3
tb6b, _, _, _, ren6b, surf6b, _ = make_stack(height=150, line_px=10)
for i in range(10):
    surf6b.draw((TextOp(f"h{i}\\n"),))
surf6b.confirm()
surf6b.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf6b.dismiss_panel()
for i in range(10):
    surf6b.draw((TextOp(f"n{i}\\n"),))
clamped_marks = (tb6b.marks.get("spacer_start"), tb6b.marks.get("spacer_end"))
surf6b.confirm()
surf6b.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("trim clamping spacer to 1.0 collapses remaining spacer to 0 leading blanks", clamped_marks[0] == (1, 0) and clamped_marks[1][0] > 1 and tb6b.lines[0] == "n0" and tb6b.content().endswith("n9\\n[1]\\n"), (clamped_marks, tb6b.lines[:3]))

tb7, _, _, _, ren7, surf7, _ = make_stack(height=40, line_px=10)
for i in range(6):
    surf7.draw((TextOp(f"h{i}\\n"),))
surf7.confirm()
surf7.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
surf7.dismiss_panel()
for i in range(40):
    surf7.draw((TextOp(f"m{i}\\n"),))
    surf7.confirm()
ren7.trim()
gone_marks = (tb7.marks.get("spacer_start"), tb7.marks.get("spacer_end"))
before_panel_7 = tb7.content()
surf7.draw_panel((ButtonOp("[1]\\n", "1"),), replace=True)
check("trim deleting entire spacer keeps surviving narrative intact on next panel", gone_marks == ((1, 0), (1, 0)) and tb7.content() == before_panel_7 + "[1]\\n", (gone_marks, len(before_panel_7), len(tb7.content())))
normal_config.config_normal.text_hight = 6

with tempfile.TemporaryDirectory() as tmp:
    p_hist, p_story = str(Path(tmp) / "hist.png"), str(Path(tmp) / "story.png")
    Image.new("RGB", (8, 8), (10, 20, 30)).save(p_hist)
    Image.new("RGB", (8, 8), (40, 50, 60)).save(p_story)
    loader = AsyncImageLoader({"img_hist": p_hist, "img_story": p_story}.get, photo_factory=lambda im: ("photo", im.size, im.getpixel((0, 0))))
    try:
        tb8, _, tip8, bars8, ren8, surf8, _ = make_stack(height=80, line_px=10, loader=loader)
        surf8.draw((TextOp("hist", tooltip="hist_tip"), BarOp("f", "t", 5, 1, 2), ImageOp("img_hist"), TextOp("\\n")))
        surf8.confirm()
        surf8.draw_panel((ButtonOp("[0]\\n", "0"),), replace=True)
        surf8.dismiss_panel()
        surf8.draw((TextOp("new", tooltip="story_tip"), BarOp("f", "t", 5, 2, 2), ImageOp("img_story"), TextOp("\\n")))
        ren8._hover_tooltip("10.1", (10, 10))
        hovered_before = ren8._hovered_tooltip is not None
        surf8.draw_panel((ButtonOp("[1]\\n", "1", tooltip="btn_tip"),), replace=True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (loader.pending_count() > 0 or ren8._image_slots.pending_count() > 0):
            ren8.poll_images()
            time.sleep(0.005)
        ren8.poll_images()
        story_tip, hist_tip, old_tip = ren8._spans.tooltip_at("3.1"), ren8._spans.tooltip_at("1.1"), ren8._spans.tooltip_at("10.1")
        bar_lines, img_lines, btn_span = sorted(bars8._pins.keys()), sorted(ren8._image_slots._rows.keys()), ren8.button_span("1")
        check(
            "mid-buffer collapse keeps tooltips, hover, bars, async images, and buttons aligned",
            hovered_before and ren8._hovered_tooltip is None and tip8.hidden >= 1
            and hist_tip is not None and hist_tip.text == "hist_tip"
            and story_tip is not None and story_tip.text == "story_tip"
            and old_tip is None and bar_lines == [1, 3] and img_lines == [1, 3]
            and btn_span == ("4.0", "5.0") and len(tb8.configured) == 2,
            (hovered_before, ren8._hovered_tooltip, hist_tip, story_tip, bar_lines, img_lines, btn_span, len(tb8.configured)),
        )
    finally:
        loader.shutdown()

proj = Projection("s")
for ev in (
    PanelChunk("s", 1, (ButtonOp("[0]\\n", "0"),), replace=True),
    StoryPacket("s", 2, story=(TextOp("replayed\\n"),)),
    PanelChunk("s", 3, (ButtonOp("[1]\\n", "1"),), replace=True),
):
    proj.record(ev)
tb9, _, _, _, _, _, pager9 = make_stack(height=100, line_px=10)
pager9.attach(AttachmentSnapshot("s", 1, 3, proj.snapshot(), Choose("s", 4, 1, 1, ("1",))))
check("reconnect attach replays history+panel without stale spacer", tb9.content() == "replayed\\n[1]\\n" and tb9.marks[PANEL_START] == (2, 0), (repr(tb9.content()), tb9.marks))
"""
"""在无窗口子进程中验证 Tk 前端叙事隔断空白与同帧收起全部边界条件的测试脚本。"""


class TkNarrativeSpacerTest(FastTestCase):
    """验证面板转叙事的视口等高隔断空白、同帧收起为单空行及各边界不变量。"""

    def test_narrative_spacer_lifecycle_and_invariants(self) -> None:
        """运行无窗口子进程脚本，断言全部 18 项隔断空白与坐标同步回归检查通过。"""
        result = subprocess.run(
            [sys.executable, "-c", SPACER_CHILD],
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
        self.assertEqual(len(checks), 18, result.stdout)
