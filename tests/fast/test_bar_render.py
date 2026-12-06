"""比例条协议指令 `BarOp`、资源主色采样、PIL 平滑绘制、有界 LRU 缓存及 Tk `Renderer` 生命周期单元测试。"""

import gc
import os
import subprocess
import sys
import tempfile
import weakref
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from Script.Core import io_init
from Script.Frontend.Tk.bar_render import (
    DEFAULT_BAR_HEIGHT,
    DEFAULT_CHAR_WIDTH,
    DEFAULT_FILL_RGB,
    BarImageCache,
    bar_dimensions,
    bar_metrics,
    render_bar_pil,
    sample_asset_rgb,
)
from Script.Frontend.Tk.paging import Line, blank, units
from Script.Protocol import (
    BackendEvent,
    BarOp,
    NarrativeChunk,
    PanelChunk,
    ScriptedUiPort,
    StoryPacket,
    SummaryPacket,
    TextOp,
    ThreadedUiPort,
    default_first_option,
)
from tests.fast.base import FastTestCase
from tests.world import ROOT


class _PhotoStub:
    """支持弱引用的轻量图片替身，用于无头验证 LRU 淘汰与常驻引用回收。"""

    def __init__(self, size: tuple[int, int], tag: int) -> None:
        self.size = size
        self.tag = tag


DRAW_CHILD = """
from types import SimpleNamespace as NS
from Script.Config import game_config, normal_config
normal_config.config_normal.text_width = 100
normal_config.config_normal.text_hight = 40
game_config.config_bar = {
    0: NS(cid=0, name="HitPointbar", ture_bar="hpbar_true", null_bar="hpbar_null", width=1),
    1: NS(cid=1, name="ManaPointbar", ture_bar="mpbar_true", null_bar="mpbar_null", width=1),
    4: NS(cid=4, name="SanityPointbar", ture_bar="spbar_true", null_bar="spbar_null", width=1),
}
game_config.config_bar_data = {
    "HitPointbar": 0,
    "ManaPointbar": 1,
    "SanityPointbar": 4,
}
from Script.Core import io_init
from Script.Protocol import BarOp, ImageBatchOp, PanelChunk, ScriptedUiPort, default_first_option
from Script.UI.Moudle import draw

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

seen = []
io_init.configure(ScriptedUiPort(default_first_option(), session_id="s", listener=seen.append))

bar = draw.BarDraw()
len_before = len(bar)
bar.width = 14
bar.set("HitPointbar", 100, 45)
bar.draw()
check("BarDraw len before and after set", len_before == 0 and len(bar) == 14)

unknown_raised = False
try:
    bad = draw.BarDraw()
    bad.width = 10
    bad.set("NoSuchBarId", 100, 50)
except KeyError:
    unknown_raised = True
check("BarDraw rejects unknown bar_id via BarConfig", unknown_raised)

zero_w, neg_w = draw.BarDraw(), draw.BarDraw()
zero_w.width, neg_w.width = 0, -4
zero_w.set("HitPointbar", 100, 50)
neg_w.set("HitPointbar", 100, 50)
zero_w.draw()
neg_w.draw()
check("BarDraw non-positive width has len 0", len(zero_w) == 0 and len(neg_w) == 0)

edge = draw.BarDraw()
edge.width = 8
for max_v, val in ((0, 5), (100, -10), (100, 250)):
    edge.set("ManaPointbar", max_v, val)
    assert len(edge) == 8
    edge.draw()

with io_init.channel("panel"):
    info = draw.InfoBarDraw()
    info.width = 30
    info.set("SanityPointbar", 100, 50, "理智")
    info.draw()

ops = [op for ev in seen if hasattr(ev, "ops") for op in ev.ops]
bar_ops = [op for op in ops if isinstance(op, BarOp)]
check("BarDraw emits no ImageBatchOp", not any(isinstance(op, ImageBatchOp) for op in ops))
check(
    "BarDraw emits single BarOp with config assets per active draw",
    bar_ops[:4] == [
        BarOp("hpbar_true", "hpbar_null", 14, 45, 100),
        BarOp("mpbar_true", "mpbar_null", 8, 5, 0),
        BarOp("mpbar_true", "mpbar_null", 8, -10, 100),
        BarOp("mpbar_true", "mpbar_null", 8, 250, 100),
    ],
    bar_ops[:4],
)
check(
    "InfoBarDraw emits 1 panel BarOp with config assets",
    len(bar_ops) == 5
    and bar_ops[4].fill_asset == "spbar_true"
    and bar_ops[4].track_asset == "spbar_null"
    and bar_ops[4].width > 0
    and isinstance(seen[-1], PanelChunk),
    (bar_ops[4:], type(seen[-1])),
)
"""
"""在无静音子进程中验证 `BarDraw` 与 `InfoBarDraw` 按 `BarConfig` 发出单条 `BarOp` 及长度计算的脚本。"""

RENDERER_CHILD = """
import gc, sys, weakref
from types import ModuleType, SimpleNamespace as NS
from Script.Config import normal_config
normal_config.config_normal.text_hight = 2
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.bar_render import BarImageCache
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import _ops_visible
from Script.Protocol import BarOp, TextOp

class PhotoBox:
    def __init__(self, image): self.size = image.size

class FakeText:
    def __init__(self):
        self.lines, self.images, self.marks = [""], [], {"unread": (1, 0)}
    def _end(self): return (len(self.lines), len(self.lines[-1]))
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"): return self._end()
        if spec in self.marks: return self.marks[spec]
        r_s, c_s = spec.split(".")
        r = int(r_s)
        return (r, len(self.lines[r - 1]) if c_s == "end" else int(c_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def mark_names(self): return tuple(self.marks.keys())
    def tag_configure(self, tag, **kwargs): pass
    def tag_bind(self, tag, seq, fn): pass
    def tag_names(self, index=None): return ()
    def tag_delete(self, *tags): pass
    def insert(self, index, text, tags=()):
        parts = text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
    def image_create(self, index, image=None):
        self.images.append((self.index("end-1c"), image))
        self.lines[-1] += " "
    def delete(self, first, last):
        if first == "1.0" and last == "end":
            self.lines = [""]
            return
        r1, c1 = self._parse(first)
        r2, c2 = self._parse(last)
        self.lines = [*self.lines[: r1 - 1], self.lines[r1 - 1][:c1] + self.lines[r2 - 1][c2:], *self.lines[r2:]] or [""]

def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)

tb = FakeText()
win = NS(textbox=tb, view="follow", normal_font=None)
cache = BarImageCache(
    10, 16, maxsize=2, photo_factory=PhotoBox, path_lookup=lambda _name: None
)
ren = Renderer(win, NS(hide=lambda: None), lambda cid: None, bar_cache=cache)

ren.render_batch((BarOp("hpbar_true", "hpbar_null", 10, 5, 10), BarOp("hpbar_true", "hpbar_null", 0, 5, 10), BarOp("hpbar_true", "hpbar_null", -3, 5, 10), TextOp("\\n")))
check("render_batch creates 1 image for positive width", len(tb.images) == 1 and cache.pinned_count() == 1)

tb.images.clear()
with ren.sketch((BarOp("mpbar_true", "mpbar_null", 8, 4, 8), BarOp("mpbar_true", "mpbar_null", 0, 4, 8))):
    inside = len(tb.images)
check("sketch creates 1 image and does not pin", inside == 1 and cache.pinned_count() == 1)

first_ref = weakref.ref(ren._bars._pins[1][0][1])
ren.render_batch((BarOp("mpbar_true", "mpbar_null", 10, 1, 10), TextOp("\\n"), BarOp("spbar_true", "spbar_null", 10, 2, 10), TextOp("\\n"), BarOp("statbar_true", "statbar_null", 10, 3, 10)))
tb.images.clear()
gc.collect()
check("lru-evicted pinned image stays alive while visible", first_ref() is not None and len(cache) == 2 and cache.pinned_count() == 4)

ren.clear_range("3.0", "end-1c")
check("clear_range tail releases panel bar pins", cache.pinned_count() == 2)

ren.clear_screen()
gc.collect()
check("clear_screen releases all pins for GC", cache.pinned_count() == 0 and first_ref() is None)

ren.render_batch((TextOp("pre"), BarOp("hpbar_true", "hpbar_null", 10, 5, 10)))
ren.clear_range("1.3", "end-1c")
check("mid-line tail clear_range releases bar on start_vline", cache.pinned_count() == 0)

ren.clear_screen()
for i in range(25):
    ren.render_batch((BarOp("hpbar_true", "hpbar_null", 10, i % 10 + 1, 10), TextOp("\\n")))
tb.marks["unread"] = (24, 0)
before = cache.pinned_count()
ren.trim()
after = cache.pinned_count()
check("trim releases top-trimmed bar pins", before == 25 and 0 < after < before, (before, after))

check(
    "surface _ops_visible respects BarOp width",
    _ops_visible((BarOp("hpbar_true", "hpbar_null", 4, 2, 4),))
    and not _ops_visible((BarOp("hpbar_true", "hpbar_null", 0, 2, 4),))
    and not _ops_visible((BarOp("hpbar_true", "hpbar_null", -1, 2, 4),)),
)
"""
"""在无窗口子进程中验证 Renderer 渲染与试绘 `BarOp` 及行列 pin 生命周期回收的脚本。"""


class BarProtocolAndBackendTest(FastTestCase):
    """验证 `BarOp` 协议通道、投影重连、`io_init.bar_print` 与 `BarDraw` 后端输出。"""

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

    def test_bar_op_in_channels_packets_and_projection(self) -> None:
        """验证 `BarOp` 可经叙事块、面板块、剧情包、摘要包及 `Projection` 重连快照无损传输。"""
        op = BarOp("hpbar_true", "hpbar_null", 12, 60, 100)
        port = ThreadedUiPort("tok", session_id="s")
        port.emit_narrative(op)
        port.flush()
        port.emit_panel(op)
        port.flush()
        snap = port.attach("tok")
        self.assertEqual(
            snap.projection,
            (NarrativeChunk("s", 1, (op,)), PanelChunk("s", 2, (op,))),
        )
        self.assertEqual(StoryPacket("s", 3, notice=(op,)).ops, (op,))
        self.assertEqual(SummaryPacket("s", 4, (op,)).ops, (op,))

    def test_io_init_bar_print_routes_channel_and_skips_non_positive(
        self,
    ) -> None:
        """验证 `io_init.bar_print` 忽略非正宽度并遵循叙事与面板通道路由。"""
        seen: list[BackendEvent] = []
        port = ScriptedUiPort(
            default_first_option(), session_id="s", listener=seen.append
        )
        prev = io_init._port
        io_init.configure(port)
        try:
            io_init.bar_print("hpbar_true", "hpbar_null", 0, 10, 100)
            io_init.bar_print("hpbar_true", "hpbar_null", -2, 10, 100)
            io_init.bar_print("hpbar_true", "hpbar_null", 10, 30, 100)
            with io_init.channel("panel"):
                io_init.bar_print("mpbar_true", "mpbar_null", 6, 4, 8)
        finally:
            io_init.configure(prev)
        self.assertEqual(
            seen,
            [
                NarrativeChunk(
                    "s", 1, (BarOp("hpbar_true", "hpbar_null", 10, 30, 100),)
                ),
                PanelChunk(
                    "s", 2, (BarOp("mpbar_true", "mpbar_null", 6, 4, 8),)
                ),
            ],
        )

    def test_bar_draw_emits_single_bar_op_and_exact_len(self) -> None:
        """断言无静音子进程中 `BarDraw` 与 `InfoBarDraw` 按 `BarConfig` 发射单条 `BarOp` 的 6 项检查全部通过。"""
        self._run_child(DRAW_CHILD, 6)


class BarPilRenderAndCacheTest(FastTestCase):
    """验证资源主色采样、PIL 平滑比例条绘制、有界 LRU 淘汰与行列常驻引用生命周期。"""

    def test_metrics_and_dimensions_geometry(self) -> None:
        """验证 `bar_metrics` 字体回退与 `bar_dimensions` 按字符列宽及边界填充计算。"""
        self.assertEqual(
            bar_metrics(None), (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
        )
        fake_font = SimpleNamespace(measure=lambda s: 12, metrics=lambda k: 25)
        self.assertEqual(bar_metrics(fake_font), (12, 20))
        cases = (
            ((10, 0, 100, 10, 16), (100, 16, 0)),
            ((10, -5, 100, 10, 16), (100, 16, 0)),
            ((10, 50, 0, 10, 16), (100, 16, 0)),
            ((10, 1, 10000, 10, 16), (100, 16, 1)),
            ((10, 50, 100, 10, 16), (100, 16, 50)),
            ((10, 150, 100, 10, 16), (100, 16, 100)),
            ((5, 1, 2, 10, 16), (50, 16, 25)),
        )
        for args, expected in cases:
            self.assertEqual(bar_dimensions(*args), expected)

    def test_sample_asset_rgb_and_render_bar_pil(self) -> None:
        """验证从真实状态条 PNG 采样 RGB、缺失回退以及空条/1px/半满/满条的精确像素绘制。"""
        expected_assets = {
            "hpbar_true": (225, 90, 90),
            "hpbar_null": (56, 0, 13),
            "mpbar_true": (112, 192, 112),
            "mpbar_null": (3, 47, 56),
            "epbar_true": (237, 252, 237),
            "epbar_null": (32, 48, 48),
            "spbar_true": (112, 112, 192),
            "spbar_null": (32, 48, 48),
            "statbar_true": (65, 76, 125),
            "statbar_null": (32, 48, 48),
            "engravingemptybar_true": (252, 255, 17),
            "engravingemptybar_null": (116, 116, 116),
        }
        bar_dir = Path(ROOT) / "image" / "状态条"
        for name, rgb in expected_assets.items():
            self.assertEqual(
                sample_asset_rgb(str(bar_dir / f"{name}.png"), (0, 0, 0)), rgb
            )
        self.assertEqual(
            sample_asset_rgb(None, DEFAULT_FILL_RGB),
            DEFAULT_FILL_RGB,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ring_path = Path(tmp) / "ring.png"
            ring = Image.new("RGBA", (3, 3), (0, 0, 0, 0))
            ring.putpixel((0, 0), (10, 20, 30, 255))
            ring.putpixel((2, 2), (30, 40, 50, 255))
            ring.save(ring_path)
            self.assertEqual(
                sample_asset_rgb(str(ring_path), (0, 0, 0)), (20, 30, 40)
            )

        fill_rgb, track_rgb = (225, 90, 90), (56, 0, 13)
        empty = render_bar_pil(fill_rgb, track_rgb, 20, 8, 0)
        self.assertEqual((empty.mode, empty.size), ("RGB", (20, 8)))
        self.assertEqual(empty.getpixel((0, 0)), track_rgb)
        self.assertEqual(empty.getpixel((19, 7)), track_rgb)
        sliver = render_bar_pil(fill_rgb, track_rgb, 20, 8, 1)
        self.assertEqual(sliver.getpixel((0, 4)), fill_rgb)
        self.assertEqual(sliver.getpixel((1, 4)), track_rgb)
        partial = render_bar_pil(fill_rgb, track_rgb, 20, 8, 7)
        self.assertEqual(partial.getpixel((6, 0)), fill_rgb)
        self.assertEqual(partial.getpixel((7, 0)), track_rgb)
        full = render_bar_pil(fill_rgb, track_rgb, 20, 8, 20)
        self.assertEqual(full.getpixel((0, 0)), fill_rgb)
        self.assertEqual(full.getpixel((19, 7)), fill_rgb)

    def test_bar_image_cache_lru_and_column_pin_lifecycle(self) -> None:
        """验证 `BarImageCache` 命中、LRU 淘汰顺序、淘汰后保活及同行/中段/尾部清理。"""
        created = 0

        def factory(image: Image.Image) -> _PhotoStub:
            nonlocal created
            created += 1
            return _PhotoStub(image.size, created)

        cache = BarImageCache(
            10, 16, maxsize=2, photo_factory=factory, path_lookup=lambda _: None
        )
        self.assertIsNone(
            cache.get(BarOp("hpbar_true", "hpbar_null", 0, 5, 10))
        )
        self.assertEqual(created, 0)

        op_a = BarOp("hpbar_true", "hpbar_null", 10, 1, 10)
        op_b = BarOp("hpbar_true", "hpbar_null", 10, 2, 10)
        op_c = BarOp("hpbar_true", "hpbar_null", 10, 3, 10)
        img_a = cache.get(op_a)
        img_b = cache.get(op_b)
        self.assertIs(cache.get(op_a), img_a)
        self.assertEqual((created, len(cache)), (2, 2))

        ref_b = weakref.ref(img_b)
        cache.pin(1, 0, img_b)
        del img_b
        img_c = cache.get(op_c)
        self.assertIsNotNone(img_c)
        self.assertEqual((len(cache), created), (2, 3))
        self.assertIs(cache.get(op_a), img_a)

        gc.collect()
        self.assertIsNotNone(ref_b())

        cache.pin(2, 2, img_a)
        cache.pin(2, 8, img_c)
        cache.drop_range(2, 2, start_col=4, end_col=10, to_end=False)
        self.assertEqual(cache.pinned_count(), 2)
        cache.pin(3, 5, img_c)
        cache.drop_range(3, 4, start_col=5, end_col=0, to_end=True)
        self.assertEqual(cache.pinned_count(), 2)
        cache.drop_top_lines(2)
        gc.collect()
        self.assertIsNone(ref_b())
        self.assertEqual(cache.pinned_count(), 1)
        cache.drop_from(2)
        self.assertEqual(cache.pinned_count(), 0)
        cache.pin(5, 0, img_a)
        cache.clear_pins()
        self.assertEqual(cache.pinned_count(), 0)

    def test_paging_handles_bar_op_visibility(self) -> None:
        """验证 `paging.units` 与 `paging.blank` 正确把 `BarOp` 归入当前行并按宽度判定可见性。"""
        vis = BarOp("hpbar_true", "hpbar_null", 6, 3, 6)
        zero = BarOp("hpbar_true", "hpbar_null", 0, 3, 6)
        self.assertEqual(
            units((TextOp("HP:"), vis, TextOp("\n"))),
            [Line((TextOp("HP:"), vis, TextOp("\n")))],
        )
        self.assertFalse(blank((vis,)))
        self.assertTrue(blank((zero, TextOp("  \n"))))

    def test_renderer_bar_op_and_pin_cleanup_in_subprocess(self) -> None:
        """断言子进程中 `Renderer` 的 `render_batch`、`sketch` 与各类清理的 8 项检查全部通过。"""
        result = subprocess.run(
            [sys.executable, "-c", RENDERER_CHILD],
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
        self.assertEqual(len(checks), 8, result.stdout)
