"""
Tk 前端尾部活跃面板槽位、单次布局与批渲染裁剪单元测试。
验证 Pager 对 PanelChunk(replace=True/False)、普通 RenderChunk、叙事撤除与快照回放的调度，
并在无窗口子进程中验证 TextSurface 与 Renderer.render_batch 的标记、按钮、提示清理与单次视口应用。
"""

import os
import subprocess
import sys

from Script.Protocol import (
    AttachmentSnapshot,
    BgColorOp,
    PanelChunk,
    RenderChunk,
    SkipPauses,
    StoryPacket,
    StoryPreview,
    StorySegment,
    SummaryPacket,
    TextOp,
)
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import CHOOSE, Rig, panel, story
from tests.world import ROOT

SURFACE_CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS
from Script.Config import normal_config
normal_config.config_normal.text_hight = 5
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.render import BUTTON_TAG, TOOLTIP_TAG, Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Frontend.Tk.window import PANEL_START, UNREAD
from Script.Protocol import (
    ButtonOp, Choose, NarrativeChunk, PanelChunk, SkipPauses, TextOp
)

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

class SlotText:
    def __init__(self):
        self.lines = [""]
        self.marks = {}
        self.tags = {}
        self.deleted_tags = []
    def _end(self):
        return (len(self.lines), len(self.lines[-1]))
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"):
            return self._end()
        if spec in self.marks:
            return self.marks[spec]
        row_s, col_s = spec.split(".")
        row = int(row_s)
        return (row, len(self.lines[row - 1]) if col_s == "end" else int(col_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def compare(self, a, op, b):
        pa, pb = self._parse(a), self._parse(b)
        return pa >= pb if op == ">=" else pa < pb
    def mark_set(self, name, spec):
        self.marks[name] = self._parse(spec)
    def mark_gravity(self, name, side):
        pass
    def mark_unset(self, name):
        self.marks.pop(name, None)
    def mark_names(self):
        return tuple(self.marks.keys())
    def winfo_viewable(self):
        return 1
    def tag_names(self, index=None):
        if index is None:
            return tuple(self.tags.keys())
        pos = self._parse(index)
        return tuple(
            t for t, rng in self.tags.items()
            if rng and rng[0] <= pos < rng[1]
        )
    def tag_configure(self, tag, **kwargs):
        self.tags.setdefault(tag, ())
    def tag_bind(self, tag, seq, fn):
        pass
    def tag_add(self, tag, first, last):
        self.tags[tag] = (self._parse(first), self._parse(last))
    def tag_remove(self, tag, first, last):
        self.tags[tag] = ()
    def tag_ranges(self, tag):
        rng = self.tags.get(tag, ())
        if not rng:
            return ()
        return (f"{rng[0][0]}.{rng[0][1]}", f"{rng[1][0]}.{rng[1][1]}")
    def tag_delete(self, *tags):
        self.deleted_tags.extend(tags)
        for t in tags:
            self.tags.pop(t, None)
    def insert(self, index, text, tags=()):
        start = self._end()
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        end = self._end()
        for t in tags:
            self.tags[t] = (start, end)
    def delete(self, first, last):
        if first == "1.0" and last == "end":
            self.lines = [""]
            for t in list(self.tags):
                self.tags[t] = ()
            return
        r1, c1 = self._parse(first)
        if last in ("end-1c", "end"):
            self.lines = self.lines[:r1]
            self.lines[r1 - 1] = self.lines[r1 - 1][:c1]
            for name, pos in list(self.marks.items()):
                if pos > (r1, c1):
                    self.marks[name] = (r1, c1)
            for t, rng in list(self.tags.items()):
                if rng and rng[0] >= (r1, c1):
                    self.tags[t] = ()
            return
        r2, c2 = self._parse(last)
        self.lines[r1 - 1 : r2] = [
            self.lines[r1 - 1][:c1] + self.lines[r2 - 1][c2:]
        ]
        delta = r2 - r1
        for name, pos in list(self.marks.items()):
            if (r1, c1) < pos <= (r2, c2):
                self.marks[name] = (r1, c1)
            elif pos > (r2, c2):
                self.marks[name] = (
                    (r1, c1 + pos[1] - c2)
                    if pos[0] == r2
                    else (pos[0] - delta, pos[1])
                )
    def get(self, first, last):
        r1, c1 = self._parse(first)
        r2, c2 = self._parse(last)
        if r1 == r2:
            return self.lines[r1 - 1][c1:c2]
        return "\\n".join([
            self.lines[r1 - 1][c1:],
            *self.lines[r1 : r2 - 1],
            self.lines[r2 - 1][:c2],
        ])
    def dump(self, first, last, image=False):
        return []
    def content(self):
        return "\\n".join(self.lines)

class FakeWindow:
    def __init__(self, textbox):
        self.textbox, self.view, self.top = textbox, "follow", None
        self.order = NS(set=lambda v: None)
        self.root = NS(after_idle=lambda fn, *a: fn(*a))
        self.viewport_calls = 0
    def inner(self):
        return 200
    def end(self):
        return "end-1c"
    def pixels(self, first, last):
        return max(0, self.textbox._parse(last)[0] - self.textbox._parse(first)[0]) * 10
    def set_view(self, mode):
        self.view = mode
    def show_cue(self, on):
        pass
    def apply_viewport(self):
        self.viewport_calls += 1

text = SlotText()
win = FakeWindow(text)
tip = Tooltip.__new__(Tooltip)
tip._textbox = text
tip.hide = lambda: None
tip.schedule = lambda *a: None
tip.move = lambda *a: None
renderer = Renderer(win, tip, lambda cid: None)
trim_calls = 0
real_trim = renderer.trim
def counting_trim():
    global trim_calls
    trim_calls += 1
    real_trim()
renderer.trim = counting_trim
surface = TextSurface(win, renderer, lambda gen: None)

surface.draw((TextOp("hist 1\\n", tooltip="hist_tip"), TextOp("hist 2\\n")))
surface.confirm()
trim_calls = 0
surface.draw_panel(
    (
        TextOp("menu 1\\n", tooltip="tip1"),
        ButtonOp("[0]\\n", "0"),
        ButtonOp("[1]\\n", "1"),
    ),
    replace=True,
)
check("render_batch trims once across many newlines", trim_calls == 1, trim_calls)
check("panel_start marks panel tail", PANEL_START in text.marks and text.marks[PANEL_START] == (3, 0), text.marks)
check("panel content appended after history", text.content() == "hist 1\\nhist 2\\nmenu 1\\n[0]\\n[1]\\n", repr(text.content()))

surface.draw_panel((TextOp("invalid\\n"),), replace=False)
check("replace=False appends inside active slot", text.content().endswith("[1]\\ninvalid\\n"), repr(text.content()))

surface.draw_panel((TextOp("menu 2\\n"), ButtonOp("[2]\\n", "2")), replace=True)
check(
    "replace=True overwrites active slot and preserves history",
    text.content() == "hist 1\\nhist 2\\nmenu 2\\n[2]\\n" and list(renderer.button_spans()) == ["2"],
    (repr(text.content()), list(renderer.button_spans())),
)
check(
    "replace=True prunes panel tooltips and keeps history tooltips",
    renderer._spans.tooltip_count() == 1
    and renderer._spans.tooltip_at("3.0") is None
    and renderer._spans.tooltip_at("1.0") is not None
    and renderer._spans.tooltip_at("1.0").text == "hist_tip",
    (renderer._spans.tooltip_count(), renderer._spans.tooltip_at("1.0"), renderer._spans.tooltip_at("3.0")),
)
check(
    "shared button and tooltip tags keep constant tag set",
    set(text.tags) <= {BUTTON_TAG, TOOLTIP_TAG, "standard"},
    sorted(text.tags),
)

surface.dismiss_panel()
check(
    "dismiss_panel removes panel, inserts viewport spacer, and unsets PANEL_START",
    text.content() == "hist 1\\nhist 2\\n" + "\\n" * 20
    and PANEL_START not in text.marks
    and text.marks[UNREAD] == (23, 0)
    and renderer.button_spans() == {},
    (repr(text.content()), text.marks, renderer.button_spans()),
)

text2 = SlotText()
win2 = FakeWindow(text2)
tip2 = Tooltip.__new__(Tooltip)
tip2._textbox = text2
tip2.hide = lambda: None
ren2 = Renderer(win2, tip2, lambda cid: None)
surf2 = TextSurface(win2, ren2, lambda gen: None)
for i in range(60):
    surf2.draw((TextOp(f"h{i}\\n"),))
surf2.confirm()
surf2.draw_panel(
    tuple(TextOp(f"p{i}\\n") for i in range(35)),
    replace=True,
)
ren2.trim()
check(
    "trim protects PANEL_START and never slices active panel top",
    "p0" in text2.lines and text2.lines[text2.marks[PANEL_START][0] - 1] == "p0",
    (text2.marks, text2.lines[:3]),
)

text3 = SlotText()
win3 = FakeWindow(text3)
tip3 = Tooltip.__new__(Tooltip)
tip3._textbox = text3
tip3.hide = lambda: None
ren3 = Renderer(win3, tip3, lambda cid: None)
surf3 = TextSurface(win3, ren3, lambda gen: None)
port3 = NS(submit=lambda r: True, controls=lambda e: True)
pager3 = Pager(InputGate(1), surf3, port3, lambda: None)
win3.viewport_calls = 0
pager3.receive(
    (
        SkipPauses("s", 1, False),
        PanelChunk("s", 2, (TextOp("scene\\n"), ButtonOp("[0]\\n", "0")), replace=True),
        Choose("s", 3, 1, 1, ("0",)),
    )
)
check(
    "single apply_viewport per atomic panel frame + Choose",
    win3.viewport_calls == 1,
    win3.viewport_calls,
)
"""
"""在无窗口子进程中验证 TextSurface 与 Renderer 活跃面板槽位、裁剪保护与单次视口应用的脚本。"""


class PagerPanelSlotTest(FastTestCase):
    """验证 Pager 对尾部活跃面板槽位的覆写、追加、叙事撤除、重连回放与单次 show。"""

    def test_replace_overwrites_active_slot_while_keeping_history(self) -> None:
        """验证 replace=True 覆写活跃面板并保留历史，replace=False 追加至活跃面板，普通 RenderChunk 不入槽。"""
        rig = Rig().send(story(2))
        rig.pager.receive((panel(2, first=0, replace=True),))
        rig.settle()
        rig.pager.proceed()
        self.assertEqual(
            rig.surface.shown(), ["line 0\n", "line 1\n", "header\n[0]\n[1]\n"]
        )
        rig.send(PanelChunk("s", 2, (TextOp("err\n"),), replace=False))
        self.assertEqual(
            rig.surface.shown(),
            ["line 0\n", "line 1\n", "header\n[0]\n[1]\n", "err\n"],
        )
        rig.send(panel(1, first=5, replace=True))
        self.assertEqual(
            rig.surface.shown(), ["line 0\n", "line 1\n", "header\n[5]\n"]
        )
        rig.send(RenderChunk("s", 4, (TextOp("flat\n"),)))
        self.assertIn("draw flat\n", rig.surface.log)

    def test_narrative_dismisses_active_panel_and_previewed_block_skips(
        self,
    ) -> None:
        """验证叙事行、实时预览、非预览剧情包与摘要包先撤除活跃面板，而 previewed=True 闭合包不再重复撤除。"""
        rig = Rig().send(panel(2, replace=True))
        self.assertEqual(rig.surface.panel_start, 0)
        rig.send(story(1))
        self.assertIsNone(rig.surface.panel_start)
        self.assertEqual(rig.surface.shown(), ["line 0\n"])
        self.assertIn("dismiss_panel", rig.surface.log)

        for pkt, text in (
            (StoryPacket("s", 2, story=(TextOp("tale\n"),)), "tale\n"),
            (SummaryPacket("s", 2, (TextOp("sum\n"),)), "sum\n"),
        ):
            r = Rig().send(panel(1, replace=True))
            r.send(pkt)
            self.assertIsNone(r.surface.panel_start)
            self.assertEqual(r.surface.shown(), [text])

        live = Rig().send(panel(1, replace=True))
        live.send(
            StoryPreview("s", 2, (StorySegment("story", (TextOp("a\n"),)),))
        )
        dismisses_before = live.surface.log.count("dismiss_panel")
        self.assertEqual(dismisses_before, 1)
        live.send(
            StoryPacket(
                "s",
                3,
                segments=(StorySegment("story", (TextOp("a\n"),)),),
                previewed=True,
            )
        )
        self.assertEqual(
            live.surface.log.count("dismiss_panel"), dismisses_before
        )

        looks_only = Rig().send(panel(1, replace=True))
        looks_only.send(SummaryPacket("s", 2, (BgColorOp("#111"),)))
        self.assertEqual(looks_only.surface.panel_start, 0)
        self.assertNotIn("dismiss_panel", looks_only.surface.log)

    def test_attach_replays_panel_into_slot_and_single_show_per_frame(
        self,
    ) -> None:
        """验证 attach 通过 draw_panel 重放面板槽位，单帧面板加 Choose 只触发一次 show。"""
        rig = Rig()
        snap = AttachmentSnapshot(
            "s", 1, 2, (story(1), panel(1, replace=True)), None
        )
        rig.pager.attach(snap)
        self.assertEqual(rig.surface.panel_start, 1)
        rig.surface.show_calls.clear()
        rig.send(
            SkipPauses("s", 3, False), panel(2, first=10, replace=True), CHOOSE
        )
        self.assertEqual(len(rig.surface.show_calls), 1)
        self.assertEqual(
            rig.surface.shown(), ["line 0\n", "header\n[10]\n[11]\n"]
        )


class TkSurfacePanelSlotTest(FastTestCase):
    """在无窗口子进程中验证 TextSurface 与 Renderer 的活跃面板槽位、批裁剪与单次布局。"""

    def test_text_surface_active_slot_trim_and_single_viewport(self) -> None:
        """断言子进程中的 10 项 TextSurface 与 Renderer 活跃面板槽位检查全部通过。"""
        result = subprocess.run(
            [sys.executable, "-c", SURFACE_CHILD],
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
        self.assertEqual(len(checks), 10, result.stdout)
