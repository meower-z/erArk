"""Tk 前端平滑比例条 PIL 绘制、资源主色采样、有界 LRU 缓存与按行列常驻引用管理模块。"""

from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Literal, Protocol

from PIL import Image
from PIL.ImageTk import PhotoImage

from Script.Protocol import BarOp

type Rgb = tuple[int, int, int]
type BarKey = tuple[Rgb, Rgb, int, int, int]

DEFAULT_CHAR_WIDTH = 11
"""无法读取字体度量时回退使用的单字符像素宽度。"""
DEFAULT_BAR_HEIGHT = 18
"""无法读取字体度量时回退使用的比例条像素高度。"""
DEFAULT_CACHE_MAXSIZE = 512
"""比例条渲染结果 LRU 缓存的默认最大条目数。"""
DEFAULT_FILL_RGB: Rgb = (120, 170, 220)
"""资源缺失或无法采样时回退使用的进度条填充 RGB 颜色。"""
DEFAULT_TRACK_RGB: Rgb = (32, 48, 48)
"""资源缺失或无法采样时回退使用的进度条底轨 RGB 颜色。"""


class FontMetrics(Protocol):
    """提供等宽字符像素宽与行距度量的字体协议。"""

    def measure(self, text: str, /) -> int:
        """测量指定文本在当前字体下的像素宽度。参数：text (str)；返回：int。"""
        ...

    def metrics(self, option: Literal["linespace"], /) -> int:
        """读取指定字体行距度量的像素值。参数：option (Literal["linespace"])；返回：int。"""
        ...


def bar_metrics(font: FontMetrics | None) -> tuple[int, int]:
    """根据等宽字体计算 `(char_width, height_px)`，空字体时回退默认度量。参数：font (FontMetrics | None)；返回：tuple[int, int]。"""
    if font is None:
        return (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
    try:
        char_width = max(1, font.measure("A"))
        height_px = max(6, round(font.metrics("linespace") * 0.78))
    except Exception:
        return (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
    return (char_width, height_px)


def bar_dimensions(
    width: int,
    value: int,
    max_value: int,
    char_width: int,
    height_px: int,
) -> tuple[int, int, int]:
    """按字符列宽计算 `(width_px, height_px, fill_px)` 像素几何，正值极小时至少保留 1px。参数：width/value/max_value/char_width/height_px；返回：tuple[int, int, int]。"""
    width_px = max(1, width * char_width)
    if max_value <= 0 or value <= 0:
        fill_px = 0
    elif value >= max_value:
        fill_px = width_px
    else:
        fill_px = max(1, min(width_px, round(value / max_value * width_px)))
    return (width_px, height_px, fill_px)


def _default_path_lookup(asset_id: str) -> str | None:
    from Script.Frontend.Tk import image_cache

    lookup = getattr(image_cache, "lookup_path", None)
    return None if lookup is None else lookup(asset_id)


def sample_asset_rgb(path: str | None, fallback: Rgb) -> Rgb:
    """从图片路径采样代表 RGB 颜色，优先取中心非透明像素，缺失或全透明时返回 fallback。参数：path/fallback；返回：Rgb。"""
    if not path:
        return fallback
    try:
        with Image.open(path) as img:
            rgba = img.convert("RGBA")
            w, h = rgba.size
            if w <= 0 or h <= 0:
                return fallback
            center = rgba.getpixel((w // 2, h // 2))
            if isinstance(center, tuple) and len(center) == 4 and center[3] > 0:
                return (center[0], center[1], center[2])
            opaque = [
                (n, px)
                for n, px in (rgba.getcolors(w * h) or ())
                if isinstance(px, tuple) and len(px) == 4 and px[3] > 0
            ]
            if not opaque:
                return fallback
            total = sum(n for n, _ in opaque)
            return (
                sum(n * px[0] for n, px in opaque) // total,
                sum(n * px[1] for n, px in opaque) // total,
                sum(n * px[2] for n, px in opaque) // total,
            )
    except Exception:
        return fallback


def render_bar_pil(
    fill_rgb: Rgb, track_rgb: Rgb, width_px: int, height_px: int, fill_px: int
) -> Image.Image:
    """用纯 PIL 绘制平滑双色 RGB 比例条，`[0, fill_px)` 着填充色余部着底轨色。参数：fill_rgb/track_rgb/width_px/height_px/fill_px；返回：Image.Image。"""
    clamped_w = max(1, width_px)
    clamped_h = max(1, height_px)
    clamped_fill = max(0, min(clamped_w, fill_px))
    if clamped_fill >= clamped_w:
        return Image.new("RGB", (clamped_w, clamped_h), fill_rgb)
    image = Image.new("RGB", (clamped_w, clamped_h), track_rgb)
    if clamped_fill > 0:
        image.paste(fill_rgb, (0, 0, clamped_fill, clamped_h))
    return image


class BarImageCache:
    """比例条图片有界 LRU 缓存与按行列常驻引用管理器，防止仍在屏显示的 `PhotoImage` 被回收变白。"""

    def __init__(
        self,
        char_width: int,
        height_px: int,
        maxsize: int = DEFAULT_CACHE_MAXSIZE,
        photo_factory: Callable[[Image.Image], Any] | None = None,
        path_lookup: Callable[[str], str | None] | None = None,
    ) -> None:
        """初始化有界 LRU 缓存、资源主色缓存与按虚拟行分桶的行列常驻引用表。参数：char_width/height_px/maxsize/photo_factory/path_lookup；返回：None。"""
        self._char_width = max(1, char_width)
        self._height_px = max(1, height_px)
        self._maxsize = max(0, maxsize)
        self._photo_factory: Callable[[Image.Image], Any] = (
            photo_factory if photo_factory is not None else PhotoImage
        )
        self._path_lookup: Callable[[str], str | None] = (
            path_lookup if path_lookup is not None else _default_path_lookup
        )
        self._cache: OrderedDict[BarKey, Any] = OrderedDict()
        self._rgb_cache: dict[tuple[str, str], Rgb] = {}
        self._pins: dict[int, list[tuple[int, Any]]] = {}

    def __len__(self) -> int:
        """返回当前 LRU 缓存条目数。参数：无；返回值类型：int。"""
        return len(self._cache)

    def _asset_rgb(self, asset_id: str, fallback: Rgb) -> Rgb:
        path = self._path_lookup(asset_id)
        if not path:
            return fallback
        cache_key = (asset_id, path)
        cached = self._rgb_cache.get(cache_key)
        if cached is not None:
            return cached
        rgb = sample_asset_rgb(path, fallback)
        self._rgb_cache[cache_key] = rgb
        return rgb

    def get(self, op: BarOp) -> Any | None:
        """按 `BarOp` 采样资源主色并查取或渲染比例条图片，`op.width <= 0` 返回 None。参数：op (BarOp)；返回：Any | None。"""
        if op.width <= 0:
            return None
        fill_rgb = self._asset_rgb(op.fill_asset, DEFAULT_FILL_RGB)
        track_rgb = self._asset_rgb(op.track_asset, DEFAULT_TRACK_RGB)
        width_px, height_px, fill_px = bar_dimensions(
            op.width,
            op.value,
            op.max_value,
            self._char_width,
            self._height_px,
        )
        key: BarKey = (fill_rgb, track_rgb, width_px, height_px, fill_px)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        pil_image = render_bar_pil(
            fill_rgb, track_rgb, width_px, height_px, fill_px
        )
        photo = self._photo_factory(pil_image)
        if self._maxsize > 0:
            self._cache[key] = photo
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)
        return photo

    def pin(self, vline: int, col: int, img: Any) -> None:
        """将已绘比例条图片绑定到虚拟坐标 `(vline, col)` 保活。参数：vline/col/img；返回：None。"""
        self._pins.setdefault(vline, []).append((col, img))

    def pinned_count(self) -> int:
        """返回常驻引用表当前持有的图片总数。参数：无；返回值类型：int。"""
        return sum(len(entries) for entries in self._pins.values())

    def drop_top_lines(self, cutoff: int) -> None:
        """释放所有虚拟行号严格小于 `cutoff` 的常驻图片引用。参数：cutoff (int)；返回：None。"""
        for v in [v for v in self._pins if v < cutoff]:
            del self._pins[v]

    def drop_from(self, start_vline: int) -> None:
        """释放所有虚拟行号不小于 `start_vline` 的常驻图片引用。参数：start_vline (int)；返回：None。"""
        for v in [v for v in self._pins if v >= start_vline]:
            del self._pins[v]

    def drop_range(
        self,
        start_vline: int,
        end_vline: int,
        *,
        start_col: int = 0,
        end_col: int = 0,
        to_end: bool = False,
    ) -> None:
        """同步范围删除按行列精确释放或平移常驻图片引用。参数：起止行列与 to_end；返回：None。"""
        if not self._pins or (start_vline, start_col) >= (end_vline, end_col):
            return
        if to_end:
            for v in [v for v in self._pins if v > start_vline]:
                del self._pins[v]
            head = self._pins.get(start_vline)
            if head is not None:
                kept = [(c, img) for c, img in head if c < start_col]
                if kept:
                    self._pins[start_vline] = kept
                else:
                    del self._pins[start_vline]
            return
        if start_vline == end_vline:
            row = self._pins.get(start_vline)
            if row is None:
                return
            shift = end_col - start_col
            kept = [
                (c if c < start_col else c - shift, img)
                for c, img in row
                if c < start_col or c >= end_col
            ]
            if kept:
                self._pins[start_vline] = kept
            else:
                del self._pins[start_vline]
            return
        delta = end_vline - start_vline
        updated: dict[int, list[tuple[int, Any]]] = {}
        for vline, entries in self._pins.items():
            if vline < start_vline:
                updated[vline] = entries
            elif vline == start_vline:
                kept = [(c, img) for c, img in entries if c < start_col]
                if kept:
                    updated.setdefault(start_vline, []).extend(kept)
            elif vline < end_vline:
                continue
            elif vline == end_vline:
                moved = [
                    (start_col + c - end_col, img)
                    for c, img in entries
                    if c >= end_col
                ]
                if moved:
                    updated.setdefault(start_vline, []).extend(moved)
            else:
                updated.setdefault(vline - delta, []).extend(entries)
        self._pins = updated

    def clear_pins(self) -> None:
        """清空全部常驻图片引用表。参数：无；返回值类型：None。"""
        self._pins.clear()
