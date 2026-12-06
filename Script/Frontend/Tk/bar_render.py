"""Tk 前端平滑比例条 PIL 绘制、有界 LRU 缓存与按虚拟行常驻引用管理模块。"""

from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from PIL import Image
from PIL.ImageTk import PhotoImage

from Script.Protocol import BarOp

type Rgb = tuple[int, int, int]
type BarStyle = tuple[Rgb, Rgb, int]
type BarKey = tuple[str, int, int, int]

DEFAULT_CHAR_WIDTH = 11
"""无法读取字体度量时回退使用的单字符像素宽度。"""
DEFAULT_BAR_HEIGHT = 18
"""无法读取字体度量时回退使用的比例条像素高度。"""
DEFAULT_CACHE_MAXSIZE = 512
"""比例条渲染结果 LRU 缓存的默认最大条目数。"""
DEFAULT_BAR_STYLE: BarStyle = ((120, 170, 220), (32, 48, 48), 1)
"""未知比例条类型回退使用的 `(填充RGB, 底轨RGB, 单格列宽)` 样式。"""
BAR_STYLES: dict[str, BarStyle] = {
    "HitPointbar": ((225, 90, 90), (56, 0, 13), 1),
    "ManaPointbar": ((112, 192, 112), (3, 47, 56), 1),
    "SemenPointBar": ((237, 252, 237), (32, 48, 48), 1),
    "SanityPointbar": ((112, 112, 192), (32, 48, 48), 1),
    "StatusPointbar": ((65, 76, 125), (32, 48, 48), 1),
    "engravingemptybar": ((252, 255, 17), (116, 116, 116), 2),
}
"""对应 `BarConfig.csv` 全部比例条类型的 `(填充RGB, 底轨RGB, 单格列宽)` 配色表。"""


def bar_metrics(font: Any) -> tuple[int, int]:
    """根据等宽字体计算 `(char_width, height_px)`，不可用时回退 `(11, 18)`。参数：font (Any)；返回：tuple[int, int]。"""
    if font is None:
        return (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
    measure = getattr(font, "measure", None)
    metrics = getattr(font, "metrics", None)
    if not callable(measure) or not callable(metrics):
        return (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
    try:
        char_width = max(1, int(measure("A")))
        height_px = max(6, int(round(metrics("linespace") * 0.78)))
    except Exception:
        return (DEFAULT_CHAR_WIDTH, DEFAULT_BAR_HEIGHT)
    return (char_width, height_px)


def bar_dimensions(
    bar_id: str,
    width: int,
    value: int,
    max_value: int,
    char_width: int,
    height_px: int,
) -> tuple[int, int, int]:
    """计算比例条 `(width_px, height_px, fill_px)` 像素几何，正值极小时至少保留 1px。参数：bar_id/width/value/max_value/char_width/height_px；返回：tuple[int, int, int]。"""
    _, _, cell_cols = BAR_STYLES.get(bar_id, DEFAULT_BAR_STYLE)
    width_px = max(1, width * cell_cols * char_width)
    if max_value <= 0 or value <= 0:
        fill_px = 0
    elif value >= max_value:
        fill_px = width_px
    else:
        fill_px = max(1, min(width_px, round(value / max_value * width_px)))
    return (width_px, height_px, fill_px)


def render_bar_pil(
    bar_id: str, width_px: int, height_px: int, fill_px: int
) -> Image.Image:
    """用纯 PIL 绘制平滑双色 RGB 比例条，`[0, fill_px)` 着填充色余部着底轨色。参数：bar_id/width_px/height_px/fill_px；返回：Image.Image。"""
    fill_rgb, track_rgb, _ = BAR_STYLES.get(bar_id, DEFAULT_BAR_STYLE)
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
    """比例条图片有界 LRU 缓存与虚拟行常驻引用管理器，防止仍在屏显示的 `PhotoImage` 被回收变白。"""

    def __init__(
        self,
        char_width: int,
        height_px: int,
        maxsize: int = DEFAULT_CACHE_MAXSIZE,
        photo_factory: Callable[[Image.Image], Any] | None = None,
    ) -> None:
        """初始化有界 LRU 缓存与按虚拟行分桶的常驻引用表。参数：char_width/height_px/maxsize/photo_factory；返回：None。"""
        self._char_width = max(1, char_width)
        self._height_px = max(1, height_px)
        self._maxsize = max(0, maxsize)
        self._photo_factory: Callable[[Image.Image], Any] = (
            photo_factory if photo_factory is not None else PhotoImage
        )
        self._cache: OrderedDict[BarKey, Any] = OrderedDict()
        self._pins: dict[int, list[Any]] = {}

    def __len__(self) -> int:
        """返回当前 LRU 缓存条目数。参数：无；返回值类型：int。"""
        return len(self._cache)

    def get(self, op: BarOp) -> Any | None:
        """按 `BarOp` 查取或渲染比例条图片并更新 LRU 顺序，`op.width <= 0` 返回 None。参数：op (BarOp)；返回：Any | None。"""
        if op.width <= 0:
            return None
        width_px, height_px, fill_px = bar_dimensions(
            op.bar_id,
            op.width,
            op.value,
            op.max_value,
            self._char_width,
            self._height_px,
        )
        key: BarKey = (op.bar_id, width_px, height_px, fill_px)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        pil_image = render_bar_pil(op.bar_id, width_px, height_px, fill_px)
        photo = self._photo_factory(pil_image)
        if self._maxsize > 0:
            self._cache[key] = photo
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)
        return photo

    def pin(self, vline: int, img: Any) -> None:
        """将已绘比例条图片绑定到虚拟行 `vline` 保活。参数：vline (int), img (Any)；返回：None。"""
        self._pins.setdefault(vline, []).append(img)

    def pinned_count(self) -> int:
        """返回常驻引用表当前持有的图片总数。参数：无；返回值类型：int。"""
        return sum(len(imgs) for imgs in self._pins.values())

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
        """同步范围删除释放或平移常驻图片引用，尾部删除直接截断，中段删除上移后续行。参数：起止行列与 to_end；返回：None。"""
        if not self._pins or (start_vline, start_col) >= (end_vline, end_col):
            return
        if to_end:
            self.drop_from(start_vline if start_col == 0 else start_vline + 1)
            return
        if start_vline == end_vline:
            return
        delta = end_vline - start_vline
        updated: dict[int, list[Any]] = {}
        for vline, imgs in self._pins.items():
            if vline < start_vline:
                updated[vline] = imgs
            elif vline == start_vline:
                if start_col > 0:
                    updated.setdefault(start_vline, []).extend(imgs)
            elif vline < end_vline:
                continue
            elif vline == end_vline:
                updated.setdefault(start_vline, []).extend(imgs)
            else:
                updated.setdefault(vline - delta, []).extend(imgs)
        self._pins = updated

    def clear_pins(self) -> None:
        """清空全部常驻图片引用表。参数：无；返回值类型：None。"""
        self._pins.clear()
