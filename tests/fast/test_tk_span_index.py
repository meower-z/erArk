"""纯 Python `SpanIndex` 虚拟行跨度索引与 Tk 共享标签常量数单元测试。"""

import os
import subprocess
import sys

from Script.Frontend.Tk.spans import SpanIndex, parse_index
from tests.fast.base import FastTestCase
from tests.world import ROOT

CONSTANT_TAG_CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS
from Script.Config import normal_config
normal_config.config_normal.text_hight = 4
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.render import BUTTON_TAG, TOOLTIP_TAG, Renderer
from Script.Frontend.Tk.surface import TextSurface
from Script.Protocol import ButtonOp, TextOp


class CountingText:
    def __init__(self):
        self.lines = [""]
        self.marks = {}
        self.known_tags = set()
        self.bindings = {}

    def _end(self):
        return (len(self.lines), len(self.lines[-1]))

    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"):
            return self._end()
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

    def tag_configure(self, tag, **kwargs):
        self.known_tags.add(tag)

    def tag_bind(self, tag, seq, fn):
        self.known_tags.add(tag)
        self.bindings.setdefault(tag, {})[seq] = fn

    def tag_add(self, tag, first, last):
        self.known_tags.add(tag)

    def tag_remove(self, tag, first, last):
        pass

    def insert(self, index, text, tags=()):
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        self.known_tags.update(tags)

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


tb = CountingText()
win = NS(
    textbox=tb,
    view="follow",
    top=None,
    order=NS(set=lambda v: None),
    root=NS(after_idle=lambda fn, *a: fn(*a)),
    inner=lambda: 60,
    pixels=lambda a, b: max(0, tb._parse(b)[0] - tb._parse(a)[0]) * 10,
    set_view=lambda m: None,
    show_cue=lambda on: None,
    apply_viewport=lambda: None,
)
ren = Renderer(win, NS(hide=lambda: None), lambda cid: None)
surf = TextSurface(win, ren, lambda gen: None)
for round_i in range(25):
    surf.dismiss_panel()
    surf.draw(
        (
            TextOp(f"story {round_i}a\\n", tooltip=f"st_{round_i}_a"),
            TextOp(f"story {round_i}b\\n", tooltip=f"st_{round_i}_b"),
        )
    )
    surf.confirm()
    ops = tuple(
        ButtonOp(f"[{j}]\\n", f"c{j}", tooltip=f"bt_{round_i}_{j}")
        for j in range(10)
    ) + (TextOp(f"note {round_i}\\n", tooltip=f"pt_{round_i}"),)
    surf.draw_panel(ops, replace=True)
ok = (
    set(tb.bindings) == {BUTTON_TAG, TOOLTIP_TAG}
    and " " in BUTTON_TAG
    and " " in TOOLTIP_TAG
    and tb.known_tags <= {BUTTON_TAG, TOOLTIP_TAG, "standard"}
    and len(ren.button_spans()) == 10
    and ren._spans._line_bias > 0
)
print(
    "ok" if ok else "BAD",
    sorted(tb.known_tags),
    len(ren.button_spans()),
    ren._spans._line_bias,
)
"""
"""在无窗口子进程中验证多轮面板重绘与裁剪后 Tk 文本框标签集合保持常量的脚本。"""


class TkSpanIndexTest(FastTestCase):
    """验证 `SpanIndex` 单多行查询、顶部裁剪偏移、尾部与中段删除、替换清空及常量标签数。"""

    def _btn_id(self, idx: SpanIndex, tk_index: str) -> str:
        span = idx.button_at(tk_index)
        assert span is not None, f"expected button at {tk_index}"
        return span.command_id

    def _tip_text(self, idx: SpanIndex, tk_index: str) -> str:
        span = idx.tooltip_at(tk_index)
        assert span is not None, f"expected tooltip at {tk_index}"
        return span.text

    def test_single_and_multiline_lookup_and_overlap(self) -> None:
        """验证索引解析、单行与多行跨度、换行结尾边界、空范围忽略及同位后登记优先。"""
        self.assertEqual(parse_index("12.34"), (12, 34))
        idx = SpanIndex()
        self.assertIsNone(
            idx.add_button("empty", "1.3", "1.3", ("standard",), ("yellow",))
        )
        self.assertIsNone(idx.add_tooltip("1.0", "1.4", ""))
        self.assertIsNone(idx.add_tooltip("1.4", "1.4", "tip"))

        idx.add_button("b1", "1.0", "1.5", ("standard",), ("yellow",), "t1")
        idx.add_button("b2", "2.2", "4.0", ("standard",), ("yellow",), "t2")
        idx.add_button("b3", "1.2", "1.6", ("standard",), ("yellow",), "t3")
        idx.add_tooltip("5.1", "6.3", "multi")

        self.assertEqual(self._btn_id(idx, "1.0"), "b1")
        self.assertEqual(self._btn_id(idx, "1.3"), "b3")
        self.assertIsNone(idx.button_at("1.6"))
        self.assertEqual(self._btn_id(idx, "2.5"), "b2")
        self.assertEqual(self._btn_id(idx, "3.99"), "b2")
        self.assertIsNone(idx.button_at("4.0"))
        self.assertEqual(self._tip_text(idx, "5.2"), "multi")
        self.assertEqual(self._tip_text(idx, "6.2"), "multi")
        self.assertIsNone(idx.tooltip_at("6.3"))
        self.assertEqual(idx.tooltip_count(), 1)

    def test_trim_top_virtual_offset_and_straddling_clamp(self) -> None:
        """验证多次顶部裁剪保持虚拟行偏移正确，跨切点多行按钮与提示被截断至 1.0 且不被误删。"""
        idx = SpanIndex()
        idx.add_button("gone", "1.0", "3.0", ("standard",), ("yellow",))
        idx.add_button("straddle", "2.3", "5.4", ("standard",), ("yellow",))
        idx.add_button("keep", "6.1", "6.8", ("standard",), ("yellow",))
        idx.add_tooltip("1.0", "2.5", "gone_tip")
        idx.add_tooltip("2.0", "5.2", "straddle_tip")
        idx.add_tooltip("7.0", "7.5", "keep_tip")

        self.assertEqual(idx.trim_top(0), (set(), set()))
        self.assertEqual(idx.trim_top(-2), (set(), set()))

        rem_btns, rem_tips = idx.trim_top(3)
        self.assertEqual(rem_btns, {"gone"})
        self.assertEqual(
            {t.text for t in rem_tips}, {"gone_tip", "straddle_tip"}
        )
        self.assertIsNone(idx.get_button("gone"))
        self.assertEqual(idx.button_span("straddle"), ("1.0", "2.4"))
        self.assertEqual(idx.button_span("keep"), ("3.1", "3.8"))
        self.assertEqual(self._btn_id(idx, "1.0"), "straddle")
        self.assertEqual(self._btn_id(idx, "2.3"), "straddle")
        self.assertEqual(self._btn_id(idx, "3.2"), "keep")
        self.assertEqual(self._tip_text(idx, "1.0"), "straddle_tip")
        self.assertEqual(self._tip_text(idx, "2.1"), "straddle_tip")
        self.assertEqual(self._tip_text(idx, "4.2"), "keep_tip")
        self.assertEqual(idx.tooltip_count(), 2)

        rem_btns2, rem_tips2 = idx.trim_top(2)
        self.assertEqual(rem_btns2, {"straddle"})
        self.assertEqual({t.text for t in rem_tips2}, {"straddle_tip"})
        self.assertEqual(idx.button_spans(), {"keep": ("1.1", "1.8")})
        self.assertEqual(self._tip_text(idx, "2.0"), "keep_tip")
        self.assertEqual(idx.tooltip_count(), 1)

    def test_delete_range_tail_preserves_history_and_truncates_straddle(
        self,
    ) -> None:
        """验证尾部删除保留历史跨度、清理面板跨度、截断跨越起点的跨度，且在非零行偏移后同样准确。"""
        idx = SpanIndex()
        idx.add_tooltip("1.0", "1.4", "trimmed")
        idx.add_tooltip("3.0", "3.5", "hist_tip")
        idx.add_button("hist", "4.0", "4.4", ("standard",), ("yellow",))
        idx.add_button("cross", "4.5", "6.2", ("standard",), ("yellow",))
        idx.add_button("panel1", "6.3", "6.9", ("standard",), ("yellow",))
        idx.add_tooltip("7.0", "8.0", "panel_tip")
        idx.trim_top(2)

        rem_btns, rem_tips = idx.delete_range("3.2", "7.0")
        self.assertEqual(rem_btns, {"panel1"})
        self.assertEqual({t.text for t in rem_tips}, {"panel_tip"})
        self.assertEqual(idx.button_span("hist"), ("2.0", "2.4"))
        self.assertEqual(idx.button_span("cross"), ("2.5", "3.2"))
        self.assertEqual(self._btn_id(idx, "3.1"), "cross")
        self.assertIsNone(idx.button_at("3.2"))
        self.assertEqual(self._tip_text(idx, "1.2"), "hist_tip")
        self.assertEqual(idx.tooltip_count(), 1)

    def test_delete_range_mid_shifts_following_lines_and_columns(self) -> None:
        """验证中段删除精确平移后续跨度的行号与拼接行列号，并处理完全包含与跨界跨度。"""
        idx = SpanIndex()
        idx.add_button("before", "1.0", "1.3", ("standard",), ("yellow",))
        idx.add_button("inside", "2.4", "3.2", ("standard",), ("yellow",))
        idx.add_button("enclose", "1.5", "5.2", ("standard",), ("yellow",))
        idx.add_button("join_after", "4.5", "4.9", ("standard",), ("yellow",))
        idx.add_button("below", "6.1", "6.5", ("standard",), ("yellow",))
        idx.add_tooltip("4.1", "4.8", "cross_end_tip")
        idx.add_tooltip("7.0", "7.4", "below_tip")

        rem_btns, rem_tips = idx.delete_range("2.2", "4.3")
        self.assertEqual(rem_btns, {"inside"})
        self.assertEqual(
            {t.text for t in rem_tips}, {"cross_end_tip", "below_tip"}
        )
        self.assertEqual(idx.button_span("before"), ("1.0", "1.3"))
        self.assertEqual(idx.button_span("enclose"), ("1.5", "3.2"))
        self.assertEqual(idx.button_span("join_after"), ("2.4", "2.8"))
        self.assertEqual(idx.button_span("below"), ("4.1", "4.5"))
        self.assertEqual(self._btn_id(idx, "2.5"), "join_after")
        tip = idx.tooltip_at("2.3")
        assert tip is not None
        self.assertEqual(tip.text, "cross_end_tip")
        self.assertEqual(idx.tk_range(tip), ("2.2", "2.7"))
        self.assertEqual(self._tip_text(idx, "5.2"), "below_tip")

    def test_duplicate_replacement_remove_and_clear(self) -> None:
        """验证同命令编号按钮替换清理旧行桶、`remove_button` 与 `clear` 行为。"""
        idx = SpanIndex()
        idx.add_button("dup", "1.0", "1.4", ("standard",), ("yellow",))
        idx.add_button("dup", "3.2", "3.6", ("standard",), ("yellow",))
        self.assertIsNone(idx.button_at("1.1"))
        self.assertEqual(self._btn_id(idx, "3.3"), "dup")
        self.assertEqual(idx.button_ids(), ("dup",))

        removed = idx.remove_button("dup")
        self.assertIsNotNone(removed)
        self.assertIsNone(idx.remove_button("dup"))
        self.assertIsNone(idx.button_at("3.3"))

        idx.add_button("x", "2.0", "2.3", ("standard",), ("yellow",))
        idx.add_tooltip("2.4", "2.8", "tip")
        idx.trim_top(1)
        idx.clear()
        self.assertEqual(idx.button_spans(), {})
        self.assertEqual(idx.tooltip_count(), 0)
        idx.add_button("fresh", "1.0", "1.2", ("standard",), ("yellow",))
        self.assertEqual(idx.button_span("fresh"), ("1.0", "1.2"))

        idx.add_button("a", "2.0", "2.3", ("standard",), ("yellow",))
        idx.add_button("b", "2.4", "2.7", ("standard",), ("yellow",))
        idx.add_button("c", "2.8", "2.11", ("standard",), ("yellow",))
        batch = idx.remove_buttons(("a", "c"))
        self.assertEqual([b.command_id for b in batch], ["a", "c"])
        self.assertEqual(idx.button_ids(), ("fresh", "b"))
        all_popped = idx.pop_all_buttons()
        self.assertEqual({b.command_id for b in all_popped}, {"fresh", "b"})
        self.assertEqual(idx.button_spans(), {})

    def test_constant_tk_tag_count_across_repeated_redraws_and_trims(
        self,
    ) -> None:
        """验证连续 25 轮面板重绘与裁剪后，文本框标签集合始终仅包含常量共享标签与样式标签。"""
        result = subprocess.run(
            [sys.executable, "-c", CONSTANT_TAG_CHILD],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        lines = [
            line
            for line in result.stdout.splitlines()
            if line.startswith(("ok ", "BAD "))
        ]
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertTrue(lines[0].startswith("ok "), lines[0])
