"""选中立绘无交互提示、缺失资源跳过及立绘差分解析缓存单元测试。"""

import os
import subprocess
import sys

from Script.Core import io_init
from Script.Protocol import (
    BackendEvent,
    ImageOp,
    NarrativeChunk,
    PanelChunk,
    ScriptedUiPort,
    default_first_option,
)
from Script.UI.Moudle import draw
from tests.fast.base import FastTestCase
from tests.world import ROOT

TK_IMAGE_CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS
from Script.Config import normal_config
normal_config.config_normal.text_hight = 2
image_cache = ModuleType("Script.Frontend.Tk.image_cache")
image_cache.image_data = {"ok_img": object(), "other_img": object()}
sys.modules["Script.Frontend.Tk.image_cache"] = image_cache

from Script.Frontend.Tk.render import BUTTON_TAG, TOOLTIP_TAG, Renderer
from Script.Frontend.Tk.surface import _ops_visible
from Script.Protocol import ImageBatchOp, ImageOp, TextOp

def check(label, ok, detail=""): print("ok" if ok else "BAD", label, detail)

class FakeTooltip:
    def __init__(self):
        self.scheduled, self.moved, self.hidden = [], [], 0
    def schedule(self, text, coords): self.scheduled.append((text, coords))
    def move(self, coords): self.moved.append(coords)
    def hide(self): self.hidden += 1

class FakeText:
    def __init__(self):
        self.lines, self.images, self.marks = [""], [], {"unread": (1, 0)}
        self.tag_ranges, self.bindings, self.idle = {}, {}, []
        self.pointer, self.at_index = (10, 10), "1.0"
    def _end(self): return (len(self.lines), len(self.lines[-1]))
    def _parse(self, spec):
        if spec in ("end-1c", "end", "end -1c"): return self._end()
        if spec.startswith("@"): return self._parse(self.at_index)
        if spec in self.marks: return self.marks[spec]
        r_s, c_s = spec.split(".")
        r = int(r_s)
        return (r, len(self.lines[r - 1]) if c_s == "end" else int(c_s))
    def index(self, spec):
        r, c = self._parse(spec)
        return f"{r}.{c}"
    def mark_names(self): return tuple(self.marks.keys())
    def tag_configure(self, tag, **kwargs): pass
    def tag_bind(self, tag, seq, fn): self.bindings[(tag, seq)] = fn
    def tag_add(self, tag, first, last): self.tag_ranges.setdefault(tag, []).append((self._parse(first), self._parse(last)))
    def tag_remove(self, tag, first, last): self.tag_ranges.pop(tag, None)
    def tag_names(self, index=None):
        if index is None: return tuple(self.tag_ranges.keys())
        pos = self._parse(index)
        return tuple(tag for tag, spans in self.tag_ranges.items() if any(a <= pos < b for a, b in spans))
    def tag_delete(self, *tags):
        for tag in tags: self.tag_ranges.pop(tag, None)
    def insert(self, index, text, tags=()):
        start, parts = self._end(), text.split("\\n")
        self.lines[-1] += parts[0]
        self.lines.extend(parts[1:])
        end = self._end()
        for tag in tags: self.tag_ranges.setdefault(tag, []).append((start, end))
    def image_create(self, index, image=None):
        self.images.append((self.index("end-1c"), image))
        self.lines[-1] += " "
    def delete(self, first, last):
        if first == "1.0" and last == "end":
            self.lines, self.images, self.tag_ranges = [""], [], {}
            return
        r1, c1 = self._parse(first)
        r2, c2 = self._parse(last)
        if first == "1.0" and c2 == 0:
            drop = r2 - 1
            self.lines = self.lines[drop:] or [""]
            self.tag_ranges = {
                tag: kept for tag, spans in self.tag_ranges.items()
                if (kept := [((a[0] - drop, a[1]), (b[0] - drop, b[1])) for a, b in spans if b[0] > drop])
            }
            return
        self.lines = [*self.lines[: r1 - 1], self.lines[r1 - 1][:c1] + self.lines[r2 - 1][c2:], *self.lines[r2:]] or [""]
        self.tag_ranges = {tag: [(a, b) for a, b in spans if b <= (r1, c1)] for tag, spans in self.tag_ranges.items()}
    def winfo_exists(self): return True
    def winfo_pointerxy(self): return self.pointer
    def winfo_rootx(self): return 0
    def winfo_rooty(self): return 0
    def winfo_width(self): return 200
    def winfo_height(self): return 200
    def after_idle(self, fn): self.idle.append(fn)

tb = FakeText()
tip = FakeTooltip()
pressed = []
win = NS(textbox=tb, view="follow", normal_font=None)
ren = Renderer(win, tip, pressed.append)

ren.render(ImageOp("missing_img", tooltip="不应显示"))
check("missing image skipped without error", len(tb.images) == 0 and ren._spans.tooltip_count() == 0)

ren.render(ImageOp("ok_img"))
check("plain ImageOp draws image without tooltip", len(tb.images) == 1 and ren._spans.tooltip_count() == 0 and TOOLTIP_TAG not in tb.tag_ranges)

ren.render(ImageOp("ok_img", tooltip="阿米娅"))
check(
    "tooltip ImageOp tags image and registers TooltipSpan",
    len(tb.images) == 2
    and ren._spans.tooltip_count() == 1
    and TOOLTIP_TAG in tb.tag_ranges
    and BUTTON_TAG not in tb.tag_ranges
    and len(tb.idle) == 1,
    (len(tb.images), ren._spans.tooltip_count(), tb.tag_ranges, len(tb.idle)),
)

tb.at_index = "1.1"
check("tooltip image does not hit button", not ren.hits_button(10, 10) and pressed == [])
tb.idle.pop()()
check("sync_hover schedules image tooltip", tip.scheduled == [("阿米娅", (10, 10))], tip.scheduled)

ren.clear_range("1.1", "end-1c")
check("clear_range drops image tooltip and hides", ren._spans.tooltip_count() == 0 and tip.hidden >= 1)

ren.render(ImageOp("ok_img", tooltip="凯尔希"))
tb.at_index = "1.1"
tb.idle.pop()()
ren.clear_screen()
check("clear_screen drops image tooltip and hides", ren._spans.tooltip_count() == 0 and tip.hidden >= 2)

for i in range(25):
    ren.render_batch((ImageOp("ok_img", tooltip=f"t{i}"), TextOp("\\n")))
tb.marks["unread"] = (24, 0)
tb.at_index = "1.0"
ren.sync_hover()
before_tips = ren._spans.tooltip_count()
ren.trim()
after_tips = ren._spans.tooltip_count()
check("trim prunes trimmed image tooltips", before_tips == 25 and 0 < after_tips < before_tips, (before_tips, after_tips))

ren.clear_screen()
tb.tag_ranges.clear()
with ren.sketch((ImageOp("ok_img", tooltip="试绘提示"), ImageOp("missing_img", tooltip="缺失"))):
    in_sketch_tips = ren._spans.tooltip_count()
    in_sketch_tags = TOOLTIP_TAG in tb.tag_ranges
check("sketch ignores missing images and never registers tooltips", in_sketch_tips == 0 and not in_sketch_tags and ren._spans.tooltip_count() == 0)

tb.images.clear()
ren.render(ImageBatchOp(("missing_a", "ok_img", "missing_b", "other_img")))
check("ImageBatchOp skips missing assets", len(tb.images) == 2, len(tb.images))

check(
    "surface _ops_visible checks image_cache for ImageOp and ImageBatchOp",
    not _ops_visible((ImageOp("missing_img"),))
    and _ops_visible((ImageOp("ok_img"),))
    and not _ops_visible((ImageBatchOp(()),))
    and not _ops_visible((ImageBatchOp(("missing_a", "missing_b")),))
    and _ops_visible((ImageBatchOp(("missing_a", "ok_img")),)),
)
"""
"""在无窗口子进程中验证 Renderer._image 缺失跳过、悬停提示生命周期、sketch 与 surface._ops_visible 的脚本。"""

PORTRAIT_PANEL_AND_CACHE_CHILD = """
import sys
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

image_catalog = ModuleType("Script.Core.image_catalog")
image_catalog.image_path_data = {
    "阿米娅": "p/amiya.png",
    "阿米娅_愉快": "p/amiya_happy.png",
    "阿米娅_半裸": "p/amiya_half.png",
    "阿米娅_巨乳_半身": "p/amiya_big_half.png",
    "阿米娅_大膨腹": "p/amiya_belly.png",
    "凯尔希_半身": "p/kal_half.png",
    "女儿_丰蹄": "p/d_forte.png",
    "女儿_鲁珀_半身": "p/d_lupo.png",
}
image_catalog.image_data_index_by_chara = {"阿米娅": ["阿米娅_愉快"], "凯尔希": ["凯尔希_半身"], "女儿": ["女儿_丰蹄"]}
sys.modules["Script.Core.image_catalog"] = image_catalog

from Script.Config import game_config, normal_config
normal_config.config_normal.text_width = 100
normal_config.config_normal.text_hight = 40
game_config.config_race = {10: NS(name="丰蹄"), 11: NS(name="鲁珀")}

from Script.Core import get_text, io_init
from Script.Design import character_image, handle_premise
from Script.Modules.domains import activity, identity, relations
from Script.Protocol import ImageButtonOp, ImageOp, ScriptedUiPort, default_first_option
from Script.UI.Moudle import draw
from Script.UI.Panel import chara_image_list_panel

def check(label, ok, detail=""): print("ok" if ok else "BAD", label, detail)

identities = {1: NS(name="阿米娅", race=10), 2: NS(name="凯尔希", race=10), 3: NS(name="小女儿", race=10)}
fathers = {1: -1, 2: -1, 3: 0}
state = {"good": False, "cloth_off": False, "big_chest": False, "parturient": False}

with (
    patch.object(identity, "of", side_effect=lambda cid: identities[cid]),
    patch.object(relations, "father_id", side_effect=lambda cid: fathers[cid]),
    patch.object(activity, "target", side_effect=lambda cid: 1),
    patch.object(handle_premise, "handle_is_h", return_value=False),
    patch.object(handle_premise, "handle_good_mood", side_effect=lambda cid: cid == 1 and state["good"]),
    patch.object(handle_premise, "handle_bad_mood", return_value=False),
    patch.object(handle_premise, "handle_angry_mood", return_value=False),
    patch.object(handle_premise, "handle_cloth_off", side_effect=lambda cid: cid == 1 and state["cloth_off"]),
    patch.object(handle_premise, "handle_cloth_most_off", return_value=False),
    patch.object(handle_premise, "handle_not_wear_in_up", return_value=False),
    patch.object(handle_premise, "handle_not_wear_bra", return_value=False),
    patch.object(handle_premise, "handle_self_chest_is_cliff", return_value=False),
    patch.object(handle_premise, "handle_self_chest_is_small", return_value=False),
    patch.object(handle_premise, "handle_self_chest_is_normal", return_value=False),
    patch.object(handle_premise, "handle_self_chest_is_big", side_effect=lambda cid: cid == 1 and state["big_chest"]),
    patch.object(handle_premise, "handle_self_chest_is_super", return_value=False),
    patch.object(handle_premise, "handle_parturient_1", side_effect=lambda cid: cid == 1 and state["parturient"]),
    patch.object(handle_premise, "handle_inflation_1", return_value=False),
    patch.object(handle_premise, "handle_cumflation_1", return_value=False),
):
    seen = []
    io_init.configure(ScriptedUiPort(default_first_option(), session_id="s", listener=seen.append))
    with io_init.channel("panel"):
        draw.ImageDraw("p_plain").draw()
        draw.ImageDraw("p_tip", tooltip="提示文本").draw()
    draw_ops = [op for ev in seen if hasattr(ev, "ops") for op in ev.ops]
    check(
        "ImageDraw forwards default and explicit tooltip via io_init",
        draw_ops == [ImageOp("p_plain", ""), ImageOp("p_tip", "提示文本")],
        draw_ops,
    )

    seen.clear()
    with io_init.channel("panel"):
        panel = chara_image_list_panel.CharacterImageListDraw(100, [1, 2])
        panel.draw()
    ops = [op for ev in seen if hasattr(ev, "ops") for op in ev.ops]
    img_ops = [op for op in ops if isinstance(op, ImageOp)]
    btn_ops = [op for op in ops if isinstance(op, ImageButtonOp)]
    check(
        "selected portrait emits non-interactive ImageOp with tooltip and not in return_list",
        img_ops == [ImageOp("阿米娅", "阿米娅")]
        and btn_ops == [ImageButtonOp("凯尔希_半身", "凯尔希头像", "凯尔希")]
        and panel.return_list == ["凯尔希头像"],
        (img_ops, btn_ops, panel.return_list),
    )

    character_image.clear_cache()
    uncached_calls = [0]
    real_uncached = character_image._resolve_portrait_uncached
    def counting_uncached(*args):
        uncached_calls[0] += 1
        return real_uncached(*args)

    with patch.object(character_image, "_resolve_portrait_uncached", side_effect=counting_uncached):
        r1 = character_image.find_character_image_name(1)
        r2 = character_image.find_character_image_name(1)
        r3 = character_image.find_character_image_name(1)
        info = character_image._resolve_portrait_cached.cache_info()
        check("repeated lookup hits portrait diff cache", r1 == r2 == r3 == "阿米娅" and uncached_calls[0] == 1 and info.hits >= 2, (r1, uncached_calls[0], info))

        state["good"] = True
        r_happy = character_image.find_character_image_name(1)
        state["good"] = False
        state["cloth_off"] = True
        r_naked_swap = character_image.find_character_image_name(1)
        state["cloth_off"] = False
        state["big_chest"] = True
        r_chest = character_image.find_character_image_name(1)
        state["big_chest"] = False
        state["parturient"] = True
        r_belly = character_image.find_character_image_name(1)
        state["parturient"] = False
        check(
            "dynamic state changes reflect immediately without staleness",
            (r_happy, r_naked_swap, r_chest, r_belly) == ("阿米娅_愉快", "阿米娅_半裸", "阿米娅_巨乳_半身", "阿米娅_大膨腹"),
            (r_happy, r_naked_swap, r_chest, r_belly),
        )

        d1 = character_image.find_character_image_name(3)
        identities[3] = NS(name="小女儿", race=11)
        d2 = character_image.find_character_image_name(3)
        check("daughter race change reflects immediately", (d1, d2) == ("女儿_丰蹄", "女儿_鲁珀_半身"), (d1, d2))

        state["good"] = True
        before_mut = character_image.find_character_image_name(1)
        image_catalog.image_path_data["阿米娅_愉快_半身"] = "p/amiya_happy_half.png"
        del image_catalog.image_path_data["阿米娅_愉快"]
        image_catalog.image_path_data["新增占位"] = "p/extra.png"
        after_mut = character_image.find_character_image_name(1)
        check("catalog mutation invalidates cache", (before_mut, after_mut) == ("阿米娅_愉快", "阿米娅_愉快_半身"), (before_mut, after_mut))

        image_catalog.image_path_data = {"阿米娅": "p/amiya.png"}
        after_replace = character_image.find_character_image_name(1)
        check("catalog replacement invalidates cache", after_replace == "阿米娅", after_replace)

        before_clear = uncached_calls[0]
        character_image.clear_cache()
        character_image.find_character_image_name(1)
        check("clear_cache forces recomputation", uncached_calls[0] == before_clear + 1, (before_clear, uncached_calls[0]))

    maxsize = character_image._resolve_portrait_cached.cache_info().maxsize
    for i in range(maxsize + 20):
        character_image._resolve_portrait(f"虚拟_{i}", "", "", "", "")
    curr = character_image._resolve_portrait_cached.cache_info().currsize
    check("portrait cache size stays bounded", maxsize is not None and curr <= maxsize, (curr, maxsize))

    rev_calls = [0]
    def fake_translator(msg, skip_translation=False, revert_translation=False):
        rev_calls[0] += 1
        if revert_translation:
            for orig, tr in get_text.translation_dict.items():
                if tr == msg: return orig
        return msg

    character_image.clear_cache()
    orig_dict = get_text.translation_dict
    get_text.translation_dict = {"阿米娅": "Amiya"}
    with patch.object(get_text, "_", fake_translator):
        v1 = character_image._revert_translation("Amiya")
        v2 = character_image._revert_translation("Amiya")
        get_text.translation_dict["凯尔希"] = "Kaltsit"
        v3 = character_image._revert_translation("Kaltsit")
    get_text.translation_dict = orig_dict
    check("revert translation caches hits and invalidates on dict growth", (v1, v2, v3) == ("阿米娅", "阿米娅", "凯尔希") and rev_calls[0] == 2, ((v1, v2, v3), rev_calls[0]))
from Script.Frontend.Tk import image_cache
image_cache.image_data["paging-tall"] = object()
check("lazy image cache __contains__ sees injected keys", "paging-tall" in image_cache.image_data and "missing-key" not in image_cache.image_data)
"""
"""在子进程中验证选中立绘无交互提示以及立绘差分与反向翻译缓存命中与失效的脚本。"""


class PortraitSelectAndCacheTest(FastTestCase):
    """验证 `ImageOp` 提示、Tk 渲染跳过缺失图与悬停提示、选中立绘非按钮化及立绘差分缓存。"""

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

    def test_image_op_io_init_and_image_draw_tooltip(self) -> None:
        """验证 `ImageOp` 默认空提示、`io_init.image_print` 及 `draw.ImageDraw` 提示属性。"""
        self.assertEqual(ImageOp("p"), ImageOp("p", ""))
        self.assertEqual(ImageOp("p", "阿米娅").tooltip, "阿米娅")
        self.assertEqual(draw.ImageDraw("p2").tooltip, "")
        self.assertEqual(
            draw.ImageDraw("p3", tooltip="凯尔希").tooltip, "凯尔希"
        )
        seen: list[BackendEvent] = []
        port = ScriptedUiPort(
            default_first_option(), session_id="s", listener=seen.append
        )
        prev = io_init._port
        io_init.configure(port)
        try:
            io_init.image_print("p0")
            with io_init.channel("panel"):
                io_init.image_print("p1", tooltip="阿米娅")
        finally:
            io_init.configure(prev)
        self.assertEqual(
            seen,
            [
                NarrativeChunk("s", 1, (ImageOp("p0", ""),)),
                PanelChunk("s", 2, (ImageOp("p1", "阿米娅"),)),
            ],
        )

    def test_tk_renderer_image_tooltip_missing_skip_and_surface_visible(
        self,
    ) -> None:
        """断言子进程中 Tk `Renderer._image` 缺失跳过、提示生命周期、`sketch` 与 `_ops_visible` 的 11 项检查全部通过。"""
        self._run_child(TK_IMAGE_CHILD, 11)

    def test_portrait_select_non_interactive_and_diff_cache(self) -> None:
        """断言子进程中 `ImageDraw` 提示、选中立绘非按钮化、差分缓存命中失效与图片缓存含键检查的 11 项检查全部通过。"""
        self._run_child(PORTRAIT_PANEL_AND_CACHE_CHILD, 11)
