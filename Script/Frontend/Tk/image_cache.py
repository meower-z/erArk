"""Tk 前端按需解码、有界 LRU 缓存与异步预热 `PhotoImage` 的图片缓存模块。"""

import os
import threading
from typing import Any

from PIL import Image
from PIL.ImageTk import PhotoImage

from Script.Core import image_path_index
from Script.Frontend.Tk.image_loader import (
    DEFAULT_IMAGE_CACHE_MAXSIZE,
    AsyncImageLoader,
)

_font_scaling: float | None = None
_image_dir: str = os.path.join("image")
_image_paths: dict[str, str] | None = None
_paths_lock = threading.Lock()


def _current_scaling() -> float:
    return 1.0 if _font_scaling is None else _font_scaling


def image_paths() -> dict[str, str]:
    """按需扫描本地图片目录并返回图片名到文件路径的懒加载映射。"""
    global _image_paths
    if _image_paths is None:
        with _paths_lock:
            if _image_paths is None:
                _image_paths, _ = image_path_index.build_image_path_index(
                    _image_dir
                )
    return _image_paths


def lookup_path(asset_id: str) -> str | None:
    """按资源名查询本地图片文件路径，未命中时返回 None。"""
    return image_paths().get(asset_id)


def _make_photo(pil_image: Image.Image) -> PhotoImage:
    return PhotoImage(pil_image)


loader = AsyncImageLoader(
    path_lookup=lookup_path,
    photo_factory=_make_photo,
    maxsize=DEFAULT_IMAGE_CACHE_MAXSIZE,
    scaling_provider=_current_scaling,
)
"""全局 Tk 前端异步图片解码、等尺寸占位图与有界 LRU 缓存加载器实例。"""


def set_font_scaling(scaling: float) -> None:
    """
    设置解码图片时应用的字体缩放比例并同步刷新有界图片缓存

    参数：
    scaling (float) -- 图片缩放系数

    返回值类型：None
    """
    global _font_scaling
    _font_scaling = scaling
    loader.set_font_scaling(scaling)


def shutdown() -> None:
    """
    停止后台图片解码线程并清理非直注缓存与占位图

    参数：无

    返回值类型：None
    """
    loader.shutdown()


_MISSING = object()


class _LazyImageDict(dict):
    """基于 `AsyncImageLoader` 的字典适配器，兼容同步按需解码、直注覆盖、映射查询与零文件打开的成员检查。"""

    def __getitem__(self, key: str) -> PhotoImage:
        return loader.get_sync(key)

    def __setitem__(self, key: str, value: Any) -> None:
        loader.set_cached(key, value)

    def __delitem__(self, key: str) -> None:
        if not loader.remove_cached(key):
            raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        return loader.contains(key)

    def __len__(self) -> int:
        return len(loader.snapshot_items())

    def __bool__(self) -> bool:
        return bool(loader.snapshot_items())

    def __iter__(self) -> Any:
        return iter(loader.snapshot_items())

    def keys(self) -> Any:
        return loader.snapshot_items().keys()

    def values(self) -> Any:
        return loader.snapshot_items().values()

    def items(self) -> Any:
        return loader.snapshot_items().items()

    def copy(self) -> dict[str, Any]:
        return loader.snapshot_items()

    def pop(self, key: str, default: Any = _MISSING) -> Any:
        found, value = loader.pop_cached(key)
        if found:
            return value
        if default is _MISSING:
            raise KeyError(key)
        return default

    def setdefault(self, key: str, default: Any = None) -> Any:
        found, value = loader.get_cached(key)
        if found:
            return value
        loader.set_cached(key, default)
        return default

    def update(self, *args: Any, **kwargs: Any) -> None:
        for key, value in dict(*args, **kwargs).items():
            loader.set_cached(key, value)

    def clear(self) -> None:
        loader.clear_all()

    def get(self, key: str, default: object = None) -> object:
        try:
            return self[key]
        except KeyError:
            return default


image_data = _LazyImageDict()
"""全局按需解码与有界 LRU 管理的 Tk `PhotoImage` 图片缓存字典实例。"""
