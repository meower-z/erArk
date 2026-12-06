"""异步图片解码预热、等尺寸黑底占位图、有界 LRU 缓存及 Tk `Renderer` 回填保活单元测试。"""

import gc
import os
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from tkinter import TclError
from typing import Any

from PIL import Image

from Script.Core import io_init
from Script.Frontend.Tk.image_loader import AsyncImageLoader, ImageSlotTracker
from Script.Protocol import (
    BackendEvent,
    PanelChunk,
    PreloadImagesOp,
    ScriptedUiPort,
    TextOp,
    ThreadedUiPort,
    default_first_option,
)
from tests.fast.base import FastTestCase
from tests.world import ROOT


class _PhotoStub:
    """支持弱引用的轻量图片替身，记录模式、尺寸与首个像素以供无头校验。"""

    def __init__(self, image: Image.Image) -> None:
        self.mode = image.mode
        self.size = image.size
        self.pixel = image.getpixel((0, 0))
        self.thread_id = threading.get_ident()


def _make_pngs(
    root: Path, specs: dict[str, tuple[tuple[int, int], tuple[int, int, int]]]
) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, (size, color) in specs.items():
        path = root / f"{name}.png"
        Image.new("RGB", size, color).save(path)
        out[name] = str(path)
    return out


def _wait_drain(
    loader: AsyncImageLoader, expected: set[str], timeout: float = 5.0
) -> dict[str, _PhotoStub]:
    deadline = time.monotonic() + timeout
    found: dict[str, _PhotoStub] = {}
    while time.monotonic() < deadline:
        found.update(loader.drain_ready(32))
        if expected <= found.keys():
            return found
        time.sleep(0.005)
    return found


RENDERER_AND_PANEL_CHILD = """
import gc, sys, tempfile, time, weakref
from pathlib import Path
from contextlib import ExitStack
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch
from PIL import Image

from Script.Config import game_config, normal_config
normal_config.config_normal.text_hight = 2
normal_config.config_normal.text_width = 100
game_config.config_race = {10: NS(name="丰蹄")}

image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.image_loader import AsyncImageLoader
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.surface import _ops_visible
from Script.Protocol import ImageButtonOp, ImageOp, PreloadImagesOp, TextOp

def check(label, ok, detail=""): print("ok" if ok else "BAD", label, detail)

class PhotoStub:
    def __init__(self, img):
        self.size, self.pixel = img.size, img.getpixel((0, 0))

class FakeText:
    def __init__(self):
        self.lines, self.marks, self.created, self.configured, self.seq = [""], {"unread": (1, 0)}, [], [], 0
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"): return (len(self.lines), len(self.lines[-1]))
        if spec in self.marks: return self.marks[spec]
        r_s, c_s = spec.split(".")
        r = int(r_s)
        return (r, len(self.lines[r - 1]) if c_s == "end" else int(c_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def mark_names(self): return tuple(self.marks)
    tag_configure = tag_bind = tag_add = tag_remove = tag_delete = lambda self, *a, **kw: None
    def tag_names(self, index=None): return ()
    def insert(self, index, text, tags=()):
        parts = text.split("\\n")
        self.lines[-1] += parts[0]; self.lines.extend(parts[1:])
    def image_create(self, index, image=None):
        self.seq += 1; slot = f"img#{self.seq}"
        self.created.append((slot, image)); self.lines[-1] += " "
        return slot
    def image_configure(self, slot, image=None): self.configured.append((slot, image))
    def delete(self, first, last):
        if first == "1.0" and last == "end": self.lines = [""]; return
        (r1, c1), (r2, c2) = self._parse(first), self._parse(last)
        if first == "1.0" and c2 == 0: self.lines = self.lines[r2 - 1:] or [""]; return
        self.lines = [*self.lines[: r1 - 1], self.lines[r1 - 1][:c1] + self.lines[r2 - 1][c2:], *self.lines[r2:]] or [""]

def wait_poll(ren, loader):
    deadline, total = time.monotonic() + 5.0, 0
    while time.monotonic() < deadline:
        total += ren.poll_images()
        if loader.pending_count() == 0 and not loader._ready:
            return total + ren.poll_images()
        time.sleep(0.005)
    return total

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    paths = {}
    for name, color in (("a", (200, 10, 10)), ("b", (10, 200, 10)), ("c", (10, 10, 200)), ("d", (200, 200, 10)), ("e", (10, 200, 200))):
        p = root / f"{name}.png"
        Image.new("RGB", (20, 10), color).save(p)
        paths[name] = str(p)
    tb = FakeText()
    win = NS(textbox=tb, view="follow", normal_font=None)
    loader = AsyncImageLoader(paths.get, PhotoStub, maxsize=2, scaling=1.5)
    ren = Renderer(win, NS(hide=lambda: None), lambda cid: None, image_loader=loader)
    with ren.sketch((ImageOp("d"),)):
        sketched = tb.created[-1][1]
    check("sketch uses equal-size placeholder without registering slot", sketched.size == (30, 15) and sketched.pixel == (0, 0, 0) and ren._image_slots.pinned_count() == 0 and ren._image_slots.pending_count() == 0)
    wait_poll(ren, loader)
    tb.created.clear(); tb.configured.clear()
    ren.render_batch((ImageOp("a"), TextOp("\\n"), ImageButtonOp("b", "cmd-b"), TextOp("\\n")))
    check("cold miss inserts black placeholders", len(tb.created) == 2 and all(img.pixel == (0, 0, 0) and img.size == (30, 15) for _, img in tb.created) and ren._image_slots.pending_count() == 2)
    filled = wait_poll(ren, loader)
    check("poll_images backfills live slots with real decoded photos", filled == 2 and len(tb.configured) == 2 and {img.pixel for _, img in tb.configured} == {(200, 10, 10), (10, 200, 10)} and ren._image_slots.pending_count() == 0)
    a_ref = weakref.ref(tb.configured[0][1])
    tb.created.clear(); tb.configured.clear()
    ren.render(PreloadImagesOp(("c", "e")))
    wait_poll(ren, loader)
    gc.collect()
    check("PreloadImagesOp preheats and LRU eviction keeps pinned photo alive", len(loader) == 2 and a_ref() is not None and not _ops_visible((PreloadImagesOp(("c",)),)))
    ren.clear_range("2.0", "end-1c")
    ren.render(ImageOp("b"))
    ren.clear_range("2.0", "end-1c")
    wait_poll(ren, loader)
    check("clear_range drops panel pins and discards stale backfill", ren._image_slots.pinned_count() == 1 and tb.configured == [])
    ren.clear_screen()
    gc.collect()
    check("clear_screen releases all pins for GC", ren._image_slots.pinned_count() == 0 and a_ref() is None)
    for _ in range(25):
        ren.render_batch((ImageOp("a"), TextOp("\\n")))
    tb.marks["unread"] = (24, 0)
    before = ren._image_slots.pinned_count()
    ren.trim()
    after = ren._image_slots.pinned_count()
    check("trim drops top-trimmed image pins", before == 25 and 0 < after < before, (before, after))
    loader.set_font_scaling(2.0)
    tb.configured.clear()
    ren.clear_screen()
    ren.render(ImageOp("a"))
    ren.close()
    check("close discards pending slots cleanly", ren._image_slots.pinned_count() == 0 and ren._image_slots.pending_count() == 0 and tb.configured == [])

image_catalog = ModuleType("Script.Core.image_catalog")
image_catalog.image_path_data = {f"干员{i}_半身": f"p/{i}.png" for i in range(1, 15)}
image_catalog.image_data_index_by_chara = {f"干员{i}": [f"干员{i}_半身"] for i in range(1, 15)}
sys.modules["Script.Core.image_catalog"] = image_catalog

from Script.Core import io_init
from Script.Design import character_image, handle_premise
from Script.Modules.domains import activity, identity, relations
from Script.Protocol import ScriptedUiPort, default_first_option
from Script.UI.Moudle import view
from Script.UI.Panel import chara_image_list_panel

ids = list(range(1, 15))
identities = {i: NS(name=f"干员{i}", race=10) for i in ids}
with ExitStack() as stack:
    stack.enter_context(patch.object(identity, "of", side_effect=lambda cid: identities[cid]))
    stack.enter_context(patch.object(relations, "father_id", return_value=-1))
    stack.enter_context(patch.object(activity, "target", return_value=1))
    for fn_name in dir(handle_premise):
        if fn_name.startswith("handle_"):
            stack.enter_context(patch.object(handle_premise, fn_name, return_value=False))
    character_image.clear_cache()
    seen = []
    io_init.configure(ScriptedUiPort(default_first_option(), session_id="s", listener=seen.append))
    def draw_at(idx):
        seen.clear(); view.npc_image_index = idx
        with io_init.channel("panel"):
            chara_image_list_panel.CharacterImageListDraw(100, ids).draw()
        return [op for ev in seen if hasattr(ev, "ops") for op in ev.ops if isinstance(op, PreloadImagesOp)]
    pre0, pre1 = draw_at(0), draw_at(10)
    check("CharacterImageListDraw preloads next portrait page with wrap-around", pre0 == [PreloadImagesOp(tuple(f"干员{i}_半身" for i in range(11, 15)))] and pre1 == [PreloadImagesOp(tuple(f"干员{i}_半身" for i in range(1, 11)))], (pre0, pre1))
"""
"""在无窗口子进程中验证 Renderer 异步占位回填、在屏保活、清理丢弃及下一页立绘预热的脚本。"""


class AsyncImageLoaderTest(FastTestCase):
    """验证异步图片加载器的有界 LRU、等尺寸黑底占位图、优先晋升、主线程回填与优雅重启。"""

    def test_lru_eviction_and_touch_order(self) -> None:
        """验证有界 LRU 在超过 maxsize 时淘汰最久未使用项，命中刷新顺序且直注覆盖不受淘汰。"""
        with tempfile.TemporaryDirectory() as tmp:
            paths = _make_pngs(
                Path(tmp),
                {
                    k: ((10, 10), (i * 40, 10, 10))
                    for i, k in enumerate(("a", "b", "c", "d"), 1)
                },
            )
            loader = AsyncImageLoader(paths.get, _PhotoStub, maxsize=3)
            self.addCleanup(loader.shutdown)
            a, b, c = (loader.get_sync(k) for k in ("a", "b", "c"))
            self.assertIs(loader.get_sync("a"), a)
            ref_b = weakref.ref(b)
            del b
            d = loader.get_sync("d")
            gc.collect()
            self.assertEqual((len(loader), ref_b()), (3, None))
            self.assertEqual(
                [loader.get_sync(k) for k in ("a", "c", "d")], [a, c, d]
            )
            override = object()
            loader.set_cached("custom", override)
            self.assertEqual(loader.acquire("custom"), (override, False))

    def test_placeholder_reuse_corrupt_fallback_and_async_decode(self) -> None:
        """验证等尺寸黑底占位图按尺寸复用、损坏图回退 1x1 透明、后台线程解码缩放与主线程回填。"""
        main_tid = threading.get_ident()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            specs = {
                "p1": ((20, 12), (120, 60, 30)),
                "p2": ((20, 12), (30, 180, 90)),
            }
            paths = _make_pngs(root, specs)
            bad = root / "bad.png"
            bad.write_bytes(b"not-a-png")
            paths["bad"] = str(bad)
            loader = AsyncImageLoader(
                paths.get, _PhotoStub, maxsize=8, scaling=1.5
            )
            self.addCleanup(loader.shutdown)
            ph1, is_ph1 = loader.acquire("p1")
            ph2, is_ph2 = loader.acquire("p2")
            self.assertTrue(is_ph1 and is_ph2 and ph1 is ph2)
            self.assertEqual(
                (ph1.mode, ph1.size, ph1.pixel), ("RGB", (30, 18), (0, 0, 0))
            )
            corrupt, is_bad_ph = loader.acquire("bad")
            self.assertFalse(is_bad_ph)
            self.assertEqual(
                (corrupt.mode, corrupt.size, corrupt.pixel),
                ("RGBA", (1, 1), (0, 0, 0, 0)),
            )
            self.assertEqual(loader.acquire("bad"), (corrupt, False))
            ready = _wait_drain(loader, {"p1", "p2"})
            for aid, rgb in (("p1", (120, 60, 30)), ("p2", (30, 180, 90))):
                item = ready[aid]
                self.assertEqual(
                    (item.size, item.pixel, item.thread_id),
                    ((30, 18), rgb, main_tid),
                )
            self.assertEqual(loader.acquire("p1"), (ready["p1"], False))

    def test_priority_promotion_dedup_preheat_cap_and_restart(self) -> None:
        """验证预热任务可被冷未命中晋升优先解码、重复提交去重、预热上限生效且 shutdown 后可惰性重启。"""
        main_tid = threading.get_ident()
        with tempfile.TemporaryDirectory() as tmp:
            paths = _make_pngs(
                Path(tmp),
                {
                    k: ((8, 8), (i * 30, 20, 20))
                    for i, k in enumerate(("gate", "p1", "p2", "p3"), 1)
                },
            )
            gate_started, release_gate = threading.Event(), threading.Event()
            order: list[tuple[str, int]] = []

            def lookup(aid: str) -> str | None:
                if threading.get_ident() != main_tid:
                    if aid == "gate":
                        gate_started.set()
                        release_gate.wait(timeout=5.0)
                    order.append((aid, threading.get_ident()))
                return paths.get(aid)

            loader = AsyncImageLoader(
                lookup, _PhotoStub, maxsize=8, preheat_cap=2
            )
            self.addCleanup(loader.shutdown)
            loader.preheat(("gate",))
            self.assertTrue(gate_started.wait(timeout=5.0))
            loader.preheat(("p1", "p2", "p3"))
            loader.acquire("p3")
            loader.acquire("p3")
            release_gate.set()
            self.assertIn("p3", _wait_drain(loader, {"gate", "p3", "p2"}))
            ids = [aid for aid, _ in order]
            self.assertEqual(ids.count("p3"), 1)
            self.assertNotIn("p1", ids)
            self.assertLess(ids.index("p3"), ids.index("p2"))
            self.assertTrue(all(tid != main_tid for _, tid in order))
            loader.shutdown()
            loader.preheat(("p2",))
            self.assertIn("p2", _wait_drain(loader, {"p2"}))

    def test_slot_tracker_backfill_tcl_error_and_projection_omission(
        self,
    ) -> None:
        """验证槽位追踪器处理 TclError，且 `PreloadImagesOp` 不入重连快照、不清空活跃面板。"""
        tracker = ImageSlotTracker()
        tracker.register(1, 0, "s1", object(), pending_asset="a")
        tracker.register(1, 1, "s2", object(), pending_asset="a")
        applied: list[str] = []

        def cfg(slot: str, _photo: object) -> None:
            if slot == "s1":
                raise TclError("gone")
            applied.append(slot)

        self.assertEqual(tracker.backfill({"a": object()}, cfg), 1)
        self.assertEqual(applied, ["s2"])
        self.assertEqual(
            (tracker.pinned_count(), tracker.pending_count()), (1, 0)
        )

        port = ThreadedUiPort("tok", session_id="s")
        port.emit_panel(TextOp("panel"))
        port.emit_panel(PreloadImagesOp(("a", "b")))
        port.flush()
        port.emit_panel(PreloadImagesOp(("c",)))
        port.flush()
        port.emit_op(PreloadImagesOp(("d",)))
        port.flush()
        snap = port.attach("tok")
        self.assertEqual(
            snap.projection, (PanelChunk("s", 1, (TextOp("panel"),)),)
        )
        loose: Any = port
        with self.assertRaises(TypeError):
            loose.emit_narrative(PreloadImagesOp(("a",)))

        seen: list[BackendEvent] = []
        scripted = ScriptedUiPort(
            default_first_option(), session_id="s", listener=seen.append
        )
        prev = io_init._port
        io_init.configure(scripted)
        try:
            io_init.preload_images(("", "a", "b", "a", ""))
            io_init.preload_images(("",))
        finally:
            io_init.configure(prev)
        self.assertEqual(
            seen, [PanelChunk("s", 1, (PreloadImagesOp(("a", "b")),))]
        )

    def test_renderer_async_backfill_and_panel_preheat_in_subprocess(
        self,
    ) -> None:
        """断言子进程中 `Renderer` 异步回填、保活清理及下一页立绘预热的 9 项检查全部通过。"""
        result = subprocess.run(
            [sys.executable, "-c", RENDERER_AND_PANEL_CHILD],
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
        self.assertEqual(len(checks), 9, result.stdout)
