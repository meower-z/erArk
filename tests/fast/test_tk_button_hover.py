"""Tk 共享标签按钮与纯文本悬停提示单元测试：验证高亮、相邻切换、提示联动、点击与 O(1) 标签数。"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS

image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.render import BUTTON_TAG, TOOLTIP_TAG, Renderer
from Script.Frontend.Tk.tooltip import Tooltip
from Script.Protocol import ButtonOp, ImageButtonOp, TextOp


class FakeText:
    def __init__(self):
        self.lines = [""]
        self.spans = {}
        self.known_tags = set()
        self.bindings = {}
        self.images = []
        self.reconfigures = []

    def _end(self):
        return f"{len(self.lines)}.{len(self.lines[-1])}"

    def configure(self, *args, **kwargs):
        self.reconfigures.append(("configure", args, kwargs))

    def config(self, *args, **kwargs):
        self.reconfigures.append(("config", args, kwargs))

    def __setitem__(self, key, value):
        self.reconfigures.append(("setitem", key, value))

    def tag_configure(self, tag_name, **kwargs):
        self.known_tags.add(tag_name)
        self.bindings.setdefault(tag_name, {})

    def tag_bind(self, tag_name, sequence, func):
        self.known_tags.add(tag_name)
        self.bindings.setdefault(tag_name, {})[sequence] = func

    def insert(self, index, text, tags=()):
        first = self._end()
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        last = self._end()
        bucket = self.spans.setdefault((first, last), set())
        for tag in tags:
            bucket.add(tag)
            self.known_tags.add(tag)

    def index(self, spec):
        if spec.startswith("@"):
            x_s, y_s = spec[1:].split(",")
            return f"{int(y_s)}.{int(x_s)}"
        return self._end()

    def image_create(self, index, image=None):
        self.images.append((index, image))
        self.lines[-1] += " "

    def tag_add(self, tag_name, first, last):
        self.known_tags.add(tag_name)
        self.spans.setdefault((first, last), set()).add(tag_name)

    def tag_remove(self, tag_name, first, last):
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


def ev(span, x_root=10, y_root=20, col_offset=0):
    line_s, col_s = span[0].split(".")
    return NS(x=int(col_s) + col_offset, y=int(line_s), x_root=x_root, y_root=y_root)


text = FakeText()
tooltip = FakeTooltip()
pressed = []
renderer = Renderer(NS(textbox=text), tooltip, pressed.append)
btn_bind = text.bindings[BUTTON_TAG]
tip_bind = text.bindings[TOOLTIP_TAG]

renderer.render(
    ButtonOp(
        label="[1] 行动",
        command_id="1",
        normal_style=("standard",),
        hover_style=("yellow",),
        tooltip="提示",
    )
)
span1 = renderer.button_span("1")
check(
    "button initial tags",
    text.tags_at(span1) == {BUTTON_TAG, "standard"} and not text.reconfigures,
    (text.tags_at(span1), text.reconfigures),
)

btn_bind["<Enter>"](ev(span1, 10, 20))
check(
    "button enter hover and tooltip",
    text.tags_at(span1) == {BUTTON_TAG, "yellow"}
    and tooltip.events == [("schedule", "提示", (10, 20))]
    and not text.reconfigures,
    (text.tags_at(span1), tooltip.events, text.reconfigures),
)

btn_bind["<Motion>"](ev(span1, 15, 25, 1))
check(
    "button motion moves tooltip",
    tooltip.events[-1] == ("move", (15, 25)) and not text.reconfigures,
    (tooltip.events, text.reconfigures),
)

btn_bind["<Leave>"](ev(span1, 15, 25))
check(
    "button leave restores tags without reconfigure",
    text.tags_at(span1) == {BUTTON_TAG, "standard"}
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (text.tags_at(span1), tooltip.events, text.reconfigures),
)

btn_bind["<1>"](ev(span1, 10, 20))
check(
    "button click presses without reconfigure",
    pressed == ["1"]
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (pressed, tooltip.events, text.reconfigures),
)

tooltip.events.clear()
renderer.render(
    ButtonOp(
        label="[2] 多标签",
        command_id="2",
        normal_style=("light gray", "base"),
        hover_style=("bright yellow", "accent"),
    )
)
span2 = renderer.button_span("2")
btn_bind["<Enter>"](ev(span2, 1, 2))
btn_bind["<Motion>"](ev(span2, 3, 4, 1))
check(
    "multi-tag enter without tooltip emits no hide",
    text.tags_at(span2) == {BUTTON_TAG, "brightyellow", "accent"}
    and tooltip.events == []
    and not text.reconfigures,
    (text.tags_at(span2), tooltip.events, text.reconfigures),
)
btn_bind["<Leave>"](ev(span2, 3, 4))
check(
    "multi-tag leave restores normal tags",
    text.tags_at(span2) == {BUTTON_TAG, "lightgray", "base"}
    and tooltip.events == [("hide",)]
    and not text.reconfigures,
    (text.tags_at(span2), tooltip.events, text.reconfigures),
)

tooltip.events.clear()
renderer.render(
    ButtonOp(
        label="[3] 邻接",
        command_id="3",
        normal_style=("standard",),
        hover_style=("yellow",),
        tooltip="提示3",
    )
)
span3 = renderer.button_span("3")
btn_bind["<Enter>"](ev(span1, 10, 10))
btn_bind["<Motion>"](ev(span3, 20, 20))
btn_bind["<Motion>"](ev(span2, 30, 30))
check(
    "adjacent button direct motion switches hover and hides stale tooltip",
    text.tags_at(span1) == {BUTTON_TAG, "standard"}
    and text.tags_at(span3) == {BUTTON_TAG, "standard"}
    and text.tags_at(span2) == {BUTTON_TAG, "brightyellow", "accent"}
    and tooltip.events
    == [
        ("schedule", "提示", (10, 10)),
        ("schedule", "提示3", (20, 20)),
        ("hide",),
    ]
    and not text.reconfigures,
    (text.tags_at(span1), text.tags_at(span2), text.tags_at(span3), tooltip.events),
)
btn_bind["<Leave>"](ev(span2, 30, 30))

tooltip.events.clear()
image_cache.image_data = {"icon_hover_test": object()}
renderer.render(
    ImageButtonOp(
        asset_id="icon_hover_test",
        command_id="img1",
        tooltip="图提示",
    )
)
span_img = renderer.button_span("img1")
btn_bind["<Enter>"](ev(span_img, 30, 40))
btn_bind["<Motion>"](ev(span_img, 35, 45))
btn_bind["<Leave>"](ev(span_img, 35, 45))
check(
    "image button hover tooltip without reconfigure",
    tooltip.events
    == [("schedule", "图提示", (30, 40)), ("move", (35, 45)), ("hide",)]
    and not text.reconfigures,
    (tooltip.events, text.reconfigures),
)
btn_bind["<1>"](ev(span_img, 30, 40))
check(
    "image button click presses without reconfigure",
    pressed == ["1", "img1"]
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (pressed, tooltip.events, text.reconfigures),
)

tooltip.events.clear()
renderer.render(TextOp("说明甲", style=("standard",), tooltip="文1"))
renderer.render(TextOp("说明乙", style=("standard",), tooltip="文2"))
tip1 = renderer._spans.tooltip_at(f"1.{len(text.lines[0]) - 6}")
tip2 = renderer._spans.tooltip_at(f"1.{len(text.lines[0]) - 3}")
tip1_s = renderer._spans.tk_range(tip1)
tip2_s = renderer._spans.tk_range(tip2)
tip_bind["<Enter>"](ev(tip1_s, 50, 60))
tip_bind["<Motion>"](ev(tip1_s, 52, 62, 1))
tip_bind["<Motion>"](ev(tip2_s, 55, 65))
tip_bind["<Leave>"](ev(tip2_s, 55, 65))
check(
    "plain text tooltip enter motion switch and leave",
    tooltip.events
    == [
        ("schedule", "文1", (50, 60)),
        ("move", (52, 62)),
        ("schedule", "文2", (55, 65)),
        ("hide",),
    ]
    and not text.reconfigures,
    tooltip.events,
)

for i in range(120):
    renderer.render(
        ButtonOp(
            label=f"[{i}]",
            command_id=f"bulk_{i}",
            normal_style=("standard",),
            hover_style=("yellow",),
            tooltip=f"btip_{i}",
        )
    )
    renderer.render(TextOp(f"t{i}", style=("standard",), tooltip=f"ttip_{i}"))
check(
    "constant O(1) tag count across 120 buttons and tooltips",
    set(text.bindings) == {BUTTON_TAG, TOOLTIP_TAG}
    and len(text.known_tags) <= 8
    and not text.reconfigures,
    (sorted(text.bindings), sorted(text.known_tags)),
)

destroyed = []
real_tip = Tooltip.__new__(Tooltip)
real_tip._textbox = NS(
    winfo_exists=lambda: True,
    after_cancel=lambda aid: None,
    after=lambda ms, fn: "aid2",
)
real_tip._window = NS(destroy=lambda: destroyed.append(True))
real_tip._after_id = "aid1"
real_tip._text = "old"
real_tip._coords = (0, 0)
real_tip.schedule("new", (10, 20))
check(
    "tooltip schedule destroys open window before delay",
    destroyed == [True] and real_tip._window is None and real_tip._after_id == "aid2",
    (destroyed, real_tip._window, real_tip._after_id),
)

tooltip.events.clear()
text.winfo_pointerxy = lambda: (5, 0)
text.winfo_rootx = lambda: 0
text.winfo_rooty = lambda: 0
text.winfo_width = lambda: 200
text.winfo_height = lambda: 200
text.winfo_exists = lambda: True
text.tag_names = lambda spec=None: (BUTTON_TAG,)
text.delete = lambda a, b: None
text.lines = [""]
text.spans.clear()
renderer.clear_range("1.0", "1.0")
renderer.render_batch(
    (
        ButtonOp(
            label="[9] 新按钮",
            command_id="9",
            normal_style=("standard",),
            hover_style=("yellow",),
            tooltip="新提示",
        ),
    )
)
text.winfo_pointerxy = lambda: (1, 1)
renderer.sync_hover()
span9 = renderer.button_span("9")
check(
    "sync_hover re-highlights replacement button under stationary pointer",
    text.tags_at(span9) == {BUTTON_TAG, "yellow"}
    and tooltip.events[-1] == ("schedule", "新提示", (1, 1)),
    (text.tags_at(span9), tooltip.events),
)
"""
"""在无窗口子进程中驱动共享标签 `Renderer` 验证按钮/纯文本悬停、相邻切换、点击与 O(1) 标签数的脚本。"""


class TkButtonHoverTest(FastTestCase):
    """验证共享标签下 Tk 按钮与纯文本悬停、相邻切换、点击回调及常量标签数的单元测试类。"""

    def test_button_hover_and_click_do_not_reconfigure_textbox(self) -> None:
        """断言子进程中文本按钮、图片按钮、纯文本提示、窗口销毁与静止悬停同步的 14 项检查全部通过。"""
        result = subprocess.run(
            [sys.executable, "-c", CHILD],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=300,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        checks = [
            line
            for line in result.stdout.splitlines()
            if line.startswith(("ok ", "BAD "))
        ]
        self.assertEqual([c for c in checks if c.startswith("BAD ")], [])
        self.assertEqual(len(checks), 14, result.stdout)
