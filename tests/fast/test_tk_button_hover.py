"""Tk 按钮悬停高亮与点击行为单元测试：验证悬停切样式、提示联动、点击回调且不重复配置文本框。"""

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

from Script.Frontend.Tk.render import Renderer
from Script.Protocol import ButtonOp, ImageButtonOp


class FakeText:
    def __init__(self):
        self.offset = 0
        self.spans = {}
        self.tag_span = {}
        self.bindings = {}
        self.images = []
        self.reconfigures = []

    def configure(self, *args, **kwargs):
        self.reconfigures.append(("configure", args, kwargs))

    def config(self, *args, **kwargs):
        self.reconfigures.append(("config", args, kwargs))

    def __setitem__(self, key, value):
        self.reconfigures.append(("setitem", key, value))

    def tag_configure(self, tag_name, **kwargs):
        self.bindings.setdefault(tag_name, {})

    def tag_bind(self, tag_name, sequence, func):
        self.bindings.setdefault(tag_name, {})[sequence] = func

    def insert(self, index, text, tags=()):
        first = f"1.{self.offset}"
        self.offset += len(text)
        last = f"1.{self.offset}"
        span = (first, last)
        bucket = self.spans.setdefault(span, set())
        for tag in tags:
            bucket.add(tag)
            self.tag_span[tag] = span

    def index(self, spec):
        return f"1.{self.offset}"

    def image_create(self, index, image=None):
        self.images.append((index, image))
        self.offset += 1

    def tag_ranges(self, tag_name):
        span = self.tag_span.get(tag_name)
        return span if span is not None else ()

    def tag_add(self, tag_name, first, last):
        span = (first, last)
        self.spans.setdefault(span, set()).add(tag_name)
        self.tag_span[tag_name] = span

    def tag_remove(self, tag_name, first, last):
        span = (first, last)
        bucket = self.spans.get(span)
        if bucket is not None:
            bucket.discard(tag_name)
        if self.tag_span.get(tag_name) == span:
            del self.tag_span[tag_name]

    def tags_for(self, tag_name):
        span = self.tag_span[tag_name]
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


text = FakeText()
tooltip = FakeTooltip()
pressed = []
renderer = Renderer(NS(textbox=text), tooltip, pressed.append)

renderer.render(
    ButtonOp(
        label="[1] 行动",
        command_id="1",
        normal_style=("standard",),
        hover_style=("yellow",),
        tooltip="提示",
    )
)
tag1 = renderer.cmd_tag_map["1"]
bind1 = text.bindings[tag1]
check(
    "button initial tags",
    text.tags_for(tag1) == {tag1, "standard"} and not text.reconfigures,
    (text.tags_for(tag1), text.reconfigures),
)

bind1["<Enter>"](NS(x_root=10, y_root=20))
check(
    "button enter hover and tooltip",
    text.tags_for(tag1) == {tag1, "yellow"}
    and tooltip.events == [("schedule", "提示", (10, 20))]
    and not text.reconfigures,
    (text.tags_for(tag1), tooltip.events, text.reconfigures),
)

bind1["<Motion>"](NS(x_root=15, y_root=25))
check(
    "button motion moves tooltip",
    tooltip.events[-1] == ("move", (15, 25)) and not text.reconfigures,
    (tooltip.events, text.reconfigures),
)

bind1["<Leave>"](NS(x_root=15, y_root=25))
check(
    "button leave restores tags without reconfigure",
    text.tags_for(tag1) == {tag1, "standard"}
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (text.tags_for(tag1), tooltip.events, text.reconfigures),
)

text.reconfigures.clear()
bind1["<1>"](NS(x_root=10, y_root=20))
check(
    "button click presses without reconfigure",
    pressed == ["1"]
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (pressed, tooltip.events, text.reconfigures),
)

tooltip.events.clear()
text.reconfigures.clear()
renderer.render(
    ButtonOp(
        label="[2] 多标签",
        command_id="2",
        normal_style=("light gray", "base"),
        hover_style=("bright yellow", "accent"),
    )
)
tag2 = renderer.cmd_tag_map["2"]
bind2 = text.bindings[tag2]
bind2["<Enter>"](NS(x_root=1, y_root=2))
bind2["<Motion>"](NS(x_root=3, y_root=4))
check(
    "multi-tag enter without tooltip",
    text.tags_for(tag2) == {tag2, "brightyellow", "accent"}
    and tooltip.events == []
    and not text.reconfigures,
    (text.tags_for(tag2), tooltip.events, text.reconfigures),
)
bind2["<Leave>"](NS(x_root=3, y_root=4))
check(
    "multi-tag leave restores normal tags",
    text.tags_for(tag2) == {tag2, "lightgray", "base"}
    and tooltip.events == [("hide",)]
    and not text.reconfigures,
    (text.tags_for(tag2), tooltip.events, text.reconfigures),
)

tooltip.events.clear()
text.reconfigures.clear()
image_cache.image_data = {"icon_hover_test": object()}
renderer.render(
    ImageButtonOp(
        asset_id="icon_hover_test",
        command_id="img1",
        tooltip="图提示",
    )
)
tag_img = renderer.cmd_tag_map["img1"]
bind_img = text.bindings[tag_img]
bind_img["<Enter>"](NS(x_root=30, y_root=40))
bind_img["<Motion>"](NS(x_root=35, y_root=45))
bind_img["<Leave>"](NS(x_root=35, y_root=45))
check(
    "image button hover tooltip without reconfigure",
    tooltip.events
    == [("schedule", "图提示", (30, 40)), ("move", (35, 45)), ("hide",)]
    and not text.reconfigures,
    (tooltip.events, text.reconfigures),
)
bind_img["<1>"](NS(x_root=30, y_root=40))
check(
    "image button click presses without reconfigure",
    pressed == ["1", "img1"]
    and tooltip.events[-1] == ("hide",)
    and not text.reconfigures,
    (pressed, tooltip.events, text.reconfigures),
)
"""
"""在无窗口子进程中驱动 `Renderer` 验证文本与图片按钮的悬停、提示与点击行为且不触发文本框重配置的脚本。"""


class TkButtonHoverTest(FastTestCase):
    """验证 Tk 按钮悬停高亮切换、悬停提示联动与点击回调不触发文本框重配置的单元测试类。"""

    def test_button_hover_and_click_do_not_reconfigure_textbox(self) -> None:
        """断言子进程中文本按钮与图片按钮的 9 项悬停高亮、提示与点击检查全部通过且无文本框重配置。"""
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
        self.assertEqual(len(checks), 9, result.stdout)
