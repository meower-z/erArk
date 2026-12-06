"""Tk 前端异步图片解码、等尺寸纯黑占位图与有界 LRU 缓存模块。"""

import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from typing import Any

from PIL import Image
from PIL.ImageTk import PhotoImage

from Script.Frontend.Tk.image_slots import ImageSlotTracker

DEFAULT_IMAGE_CACHE_MAXSIZE = 128
"""解码后图片对象 LRU 缓存的默认最大条目数。"""
DEFAULT_PREHEAT_CAP = 64
"""后台低优先级预热队列允许保留的最大待解码资源数。"""
DEFAULT_DRAIN_BATCH = 8
"""主线程单次轮询最多转换并回填的已解码图片数。"""
DEFAULT_PLACEHOLDER_CAP = 32
"""按尺寸缓存纯黑占位图的最大条目数。"""

__all__ = [
    "AsyncImageLoader",
    "DEFAULT_DRAIN_BATCH",
    "DEFAULT_IMAGE_CACHE_MAXSIZE",
    "DEFAULT_PLACEHOLDER_CAP",
    "DEFAULT_PREHEAT_CAP",
    "ImageSlotTracker",
]


def _scaled_size(orig_size: tuple[int, int], scaling: float) -> tuple[int, int]:
    return (
        max(1, int(orig_size[0] * scaling)),
        max(1, int(orig_size[1] * scaling)),
    )


def _decode_pil(path: str, scaling: float) -> Image.Image | None:
    try:
        with Image.open(path) as img:
            resized = img.resize(
                _scaled_size(img.size, scaling), Image.Resampling.BILINEAR
            )
            resized.load()
        return resized
    except Exception:
        return None


class AsyncImageLoader:
    """单后台守护线程解码缩放、等尺寸黑底占位图与主线程有界 LRU 图片缓存管理器。"""

    def __init__(
        self,
        path_lookup: Callable[[str], str | None],
        photo_factory: Callable[[Image.Image], Any] | None = None,
        *,
        maxsize: int = DEFAULT_IMAGE_CACHE_MAXSIZE,
        preheat_cap: int = DEFAULT_PREHEAT_CAP,
        scaling: float = 1.0,
        scaling_provider: Callable[[], float] | None = None,
    ) -> None:
        """初始化异步图片加载器与有界 LRU 缓存。参数：path_lookup/photo_factory/maxsize/preheat_cap/scaling/scaling_provider；返回：None。"""
        self._path_lookup = path_lookup
        self._photo_factory: Callable[[Image.Image], Any] = (
            photo_factory if photo_factory is not None else PhotoImage
        )
        self._maxsize = max(0, maxsize)
        self._preheat_cap = max(1, preheat_cap)
        self._scaling = scaling
        self._scaling_provider = scaling_provider
        self._cache: OrderedDict[str, Any] = OrderedDict()
        self._overrides: dict[str, Any] = {}
        self._placeholders: OrderedDict[tuple[int, int], Any] = OrderedDict()
        self._size_cache: dict[tuple[str, str], tuple[int, int] | None] = {}
        self._sync_lock = threading.Lock()
        self._cond = threading.Condition()
        self._urgent: deque[str] = deque()
        self._preheat: deque[str] = deque()
        self._pending: set[str] = set()
        self._urgent_ids: set[str] = set()
        self._ready: OrderedDict[str, Image.Image | None] = OrderedDict()
        self._generation = 0
        self._worker: threading.Thread | None = None

    def __len__(self) -> int:
        """返回当前 LRU 缓存中的图片条目数。参数：无；返回值类型：int。"""
        return len(self._cache)

    def _sync_scaling(self) -> float:
        if self._scaling_provider is not None:
            target = self._scaling_provider()
            if target != self._scaling:
                self.set_font_scaling(target)
        return self._scaling

    def set_font_scaling(self, scaling: float) -> None:
        """更新缩放系数，变化时清空已缩放缓存、占位图与待处理队列。参数：scaling (float)；返回：None。"""
        if scaling == self._scaling:
            return
        self._scaling = scaling
        self._cache.clear()
        self._placeholders.clear()
        with self._cond:
            self._generation += 1
            self._urgent.clear()
            self._preheat.clear()
            self._pending.clear()
            self._urgent_ids.clear()
            self._ready.clear()

    def contains(self, asset_id: object) -> bool:
        """判断资源编号是否已覆盖、已缓存或可由路径索引查到，不打开文件。参数：asset_id；返回：bool。"""
        return isinstance(asset_id, str) and (
            asset_id in self._overrides
            or asset_id in self._cache
            or self._path_lookup(asset_id) is not None
        )

    def set_cached(self, asset_id: str, photo: Any) -> None:
        """写入直注覆盖图片，绕过 LRU 淘汰并屏蔽对应后台结果。参数：asset_id/photo；返回：None。"""
        self._overrides[asset_id] = photo
        self._cache.pop(asset_id, None)
        with self._cond:
            self._ready.pop(asset_id, None)
            self._urgent_ids.discard(asset_id)

    def get_cached(self, asset_id: str) -> tuple[bool, Any]:
        """仅查询内存直注覆盖与 LRU 缓存，不打开文件也不触发解码。参数：asset_id (str)；返回：tuple[bool, Any]。"""
        if asset_id in self._overrides:
            return (True, self._overrides[asset_id])
        if asset_id in self._cache:
            self._cache.move_to_end(asset_id)
            return (True, self._cache[asset_id])
        return (False, None)

    def pop_cached(self, asset_id: str) -> tuple[bool, Any]:
        """移除并返回指定资源编号的覆盖项或 LRU 缓存项。参数：asset_id (str)；返回：tuple[bool, Any]。"""
        if asset_id in self._overrides:
            val = self._overrides.pop(asset_id)
            self._cache.pop(asset_id, None)
            return (True, val)
        if asset_id in self._cache:
            return (True, self._cache.pop(asset_id))
        return (False, None)

    def snapshot_items(self) -> dict[str, Any]:
        """返回当前内存中全部缓存项与直注覆盖项的浅拷贝映射。参数：无；返回：dict[str, Any]。"""
        merged = dict(self._cache)
        merged.update(self._overrides)
        return merged

    def remove_cached(self, asset_id: str) -> bool:
        """移除指定资源编号的覆盖项或 LRU 缓存项。参数：asset_id (str)；返回：bool。"""
        found, _ = self.pop_cached(asset_id)
        return found

    def clear_all(self) -> None:
        """清空直注覆盖项、LRU 缓存、尺寸与占位图缓存，并废弃队列及在途后台结果。参数：无；返回：None。"""
        self._overrides.clear()
        self._cache.clear()
        self._placeholders.clear()
        self._size_cache.clear()
        with self._cond:
            self._generation += 1
            self._urgent.clear()
            self._preheat.clear()
            self._pending.clear()
            self._urgent_ids.clear()
            self._ready.clear()

    def _put_lru(self, asset_id: str, photo: Any) -> None:
        if self._maxsize <= 0:
            return
        self._cache[asset_id] = photo
        self._cache.move_to_end(asset_id)
        while len(self._cache) > self._maxsize:
            self._cache.popitem(last=False)

    def _materialize(self, asset_id: str, pil_img: Image.Image | None) -> Any:
        image = (
            pil_img
            if pil_img is not None
            else Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        )
        photo = self._photo_factory(image)
        self._put_lru(asset_id, photo)
        return photo

    def _cached_or_ready(self, asset_id: str) -> tuple[bool, Any]:
        hit, photo = self.get_cached(asset_id)
        if hit:
            return (True, photo)
        with self._cond:
            if asset_id not in self._ready:
                return (False, None)
            pil_img = self._ready.pop(asset_id)
            self._urgent_ids.discard(asset_id)
        return (True, self._materialize(asset_id, pil_img))

    def _header_size(self, asset_id: str, path: str) -> tuple[int, int] | None:
        key = (asset_id, path)
        if key in self._size_cache:
            return self._size_cache[key]
        try:
            with Image.open(path) as img:
                size: tuple[int, int] | None = img.size
        except Exception:
            size = None
        self._size_cache[key] = size
        return size

    def _placeholder_for(self, size: tuple[int, int]) -> Any:
        if size in self._placeholders:
            self._placeholders.move_to_end(size)
            return self._placeholders[size]
        photo = self._photo_factory(Image.new("RGB", size, (0, 0, 0)))
        self._placeholders[size] = photo
        while len(self._placeholders) > DEFAULT_PLACEHOLDER_CAP:
            self._placeholders.popitem(last=False)
        return photo

    def get_sync(self, asset_id: str) -> Any:
        """在主线程同步获取或解码缩放图片并写入 LRU，未知资源抛出 KeyError。参数：asset_id (str)；返回：Any。"""
        scaling = self._sync_scaling()
        hit, photo = self._cached_or_ready(asset_id)
        if hit:
            return photo
        with self._sync_lock:
            hit, photo = self._cached_or_ready(asset_id)
            if hit:
                return photo
            path = self._path_lookup(asset_id)
            if path is None:
                raise KeyError(asset_id)
            return self._materialize(asset_id, _decode_pil(path, scaling))

    def acquire(self, asset_id: str) -> tuple[Any, bool]:
        """非阻塞获取图片或等尺寸黑底占位图；冷未命中时提交高优后台解码并返回 (placeholder, True)。参数：asset_id；返回：tuple[Any, bool]。"""
        scaling = self._sync_scaling()
        hit, photo = self._cached_or_ready(asset_id)
        if hit:
            return (photo, False)
        path = self._path_lookup(asset_id)
        if path is None:
            raise KeyError(asset_id)
        orig = self._header_size(asset_id, path)
        if orig is None:
            return (self._materialize(asset_id, None), False)
        placeholder = self._placeholder_for(_scaled_size(orig, scaling))
        self._enqueue((asset_id,), urgent=True)
        return (placeholder, True)

    def preheat(self, asset_ids: Sequence[str]) -> None:
        """将未缓存且存在的资源批量排入低优先级后台预解码队列。参数：asset_ids (Sequence[str])；返回：None。"""
        self._sync_scaling()
        candidates = [
            aid
            for aid in asset_ids
            if aid
            and aid not in self._overrides
            and aid not in self._cache
            and self._path_lookup(aid) is not None
        ]
        if candidates:
            self._enqueue(candidates, urgent=False)

    def _enqueue(self, asset_ids: Sequence[str], *, urgent: bool) -> None:
        with self._cond:
            added = False
            for aid in asset_ids:
                if aid in self._ready:
                    if urgent:
                        self._urgent_ids.add(aid)
                    continue
                if aid in self._pending:
                    if urgent:
                        self._urgent_ids.add(aid)
                        if aid in self._preheat:
                            self._preheat.remove(aid)
                            self._urgent.append(aid)
                            added = True
                    continue
                if urgent:
                    self._urgent.append(aid)
                    self._urgent_ids.add(aid)
                else:
                    while len(self._preheat) >= self._preheat_cap:
                        self._pending.discard(self._preheat.popleft())
                    self._preheat.append(aid)
                self._pending.add(aid)
                added = True
            if added:
                if self._worker is None or not self._worker.is_alive():
                    self._worker = threading.Thread(
                        target=self._worker_loop,
                        name="tk-image-loader",
                        daemon=True,
                    )
                    self._worker.start()
                self._cond.notify()

    def _worker_loop(self) -> None:
        me = threading.current_thread()
        while True:
            with self._cond:
                while (
                    self._worker is me
                    and not self._urgent
                    and not self._preheat
                ):
                    self._cond.wait()
                if self._worker is not me:
                    return
                aid = (
                    self._urgent.popleft()
                    if self._urgent
                    else self._preheat.popleft()
                )
                gen, scaling = self._generation, self._scaling
            path = self._path_lookup(aid)
            pil_img = _decode_pil(path, scaling) if path else None
            with self._cond:
                if self._worker is not me or gen != self._generation:
                    continue
                self._pending.discard(aid)
                self._ready[aid] = pil_img
                self._ready.move_to_end(aid)
                cap = max(self._maxsize, self._preheat_cap, 16)
                while len(self._ready) > cap:
                    victim = next(
                        (k for k in self._ready if k not in self._urgent_ids),
                        None,
                    )
                    if victim is None:
                        break
                    del self._ready[victim]

    def drain_ready(
        self, max_items: int = DEFAULT_DRAIN_BATCH
    ) -> dict[str, Any]:
        """在主线程取出最多 max_items 张后台解码结果，包装图片对象入 LRU 并返回映射。参数：max_items (int)；返回：dict[str, Any]。"""
        self._sync_scaling()
        limit = max(1, max_items)
        batch: list[tuple[str, Image.Image | None]] = []
        with self._cond:
            while self._ready and len(batch) < limit:
                aid, pil_img = self._ready.popitem(last=False)
                self._urgent_ids.discard(aid)
                batch.append((aid, pil_img))
        done: dict[str, Any] = {}
        for aid, pil_img in batch:
            if aid in self._overrides:
                continue
            if aid in self._cache:
                self._cache.move_to_end(aid)
                done[aid] = self._cache[aid]
            else:
                done[aid] = self._materialize(aid, pil_img)
        return done

    def pending_count(self) -> int:
        """返回后台尚未完成解码的任务数。参数：无；返回值类型：int。"""
        with self._cond:
            return len(self._pending)

    def shutdown(self, timeout: float = 2.0) -> None:
        """停止后台解码线程并清空队列、已解码缓存与占位图缓存。参数：timeout (float)；返回：None。"""
        with self._cond:
            worker = self._worker
            self._worker = None
            self._generation += 1
            self._urgent.clear()
            self._preheat.clear()
            self._pending.clear()
            self._urgent_ids.clear()
            self._ready.clear()
            self._cond.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=timeout)
        self._cache.clear()
        self._placeholders.clear()
