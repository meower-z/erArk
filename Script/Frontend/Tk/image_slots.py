"""Tk 前端在屏图片槽位保活、范围清理与占位图异步回填追踪模块。"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from tkinter import TclError
from typing import TYPE_CHECKING, Any

from Script.Frontend.Tk.spans import parse_index

if TYPE_CHECKING:
    from Script.Frontend.Tk.image_loader import AsyncImageLoader

DEFAULT_POLL_BATCH = 8
"""主线程单次轮询最多回填的已解码图片槽位批大小。"""


class ImageSlotTracker:
    """按虚拟行与列追踪在屏图片槽位、保活已绘制图片引用并安全执行占位图异步回填。"""

    def __init__(
        self,
        loader: "AsyncImageLoader | None" = None,
        textbox: Any = None,
        fallback_getter: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        """初始化在屏图片槽位追踪器，可选绑定加载器、文本框与回退字典获取器。参数：loader/textbox/fallback_getter；返回：None。"""
        self._loader = loader
        self._textbox = textbox
        self._fallback_getter = fallback_getter
        self._rows: dict[int, list[tuple[int, str]]] = {}
        self._pins: dict[str, Any] = {}
        self._pending: dict[str, set[str]] = {}
        self._pending_asset: dict[str, str] = {}
        self._seq = 0

    def has_asset(self, asset_id: str) -> bool:
        """判断资源编号在当前加载器或回退字典中是否存在。参数：asset_id (str)；返回：bool。"""
        if self._loader is not None:
            return self._loader.contains(asset_id)
        data = self._fallback_getter() if self._fallback_getter else ()
        return asset_id in data

    def preheat(self, asset_ids: Sequence[str]) -> None:
        """转发后台图片预热请求至绑定的异步加载器。参数：asset_ids (Sequence[str])；返回：None。"""
        if self._loader is not None:
            self._loader.preheat(asset_ids)

    def insert(
        self, index: str, asset_id: str, bias: int, *, track: bool = True
    ) -> Any | None:
        """向绑定文本框插入图片或占位图，按 track 决定是否登记保活与回填槽位。参数：index/asset_id/bias/track；返回：Any | None。"""
        tb = self._textbox
        if self._loader is None:
            data = self._fallback_getter() if self._fallback_getter else {}
            if asset_id not in data:
                return None
            photo = data[asset_id]
            tb.image_create(index, image=photo)
            return photo
        if not self._loader.contains(asset_id):
            return None
        photo, pending = self._loader.acquire(asset_id)
        if not pending and asset_id in self._pending:
            self.backfill(
                {asset_id: photo},
                lambda s, img: tb.image_configure(s, image=img),
            )
        line, col = parse_index(tb.index("end-1c")) if track else (0, 0)
        slot = tb.image_create(index, image=photo)
        if track:
            slot_name = slot if isinstance(slot, str) and slot else None
            self.register(
                line + bias,
                col,
                slot_name,
                photo,
                pending_asset=asset_id if pending else None,
            )
        return photo

    def sketch(self, asset_id: str, keep: list[object]) -> None:
        """试绘单张图片但不登记在屏保活或回填槽位，并将图片暂存至 keep 列表防回收。参数：asset_id/keep；返回：None。"""
        img = self.insert("end", asset_id, 0, track=False)
        if img is not None:
            keep.append(img)

    def register(
        self,
        vline: int,
        col: int,
        slot_name: str | None,
        photo: Any,
        *,
        pending_asset: str | None = None,
    ) -> None:
        """在虚拟坐标 `(vline, col)` 登记在屏图片槽位保活，占位图同步加入待回填表。参数：vline/col/slot_name/photo/pending_asset；返回：None。"""
        configurable = bool(slot_name)
        if slot_name:
            key = slot_name
        else:
            self._seq += 1
            key = f"\x00{self._seq}"
        self._rows.setdefault(vline, []).append((col, key))
        self._pins[key] = photo
        if configurable and pending_asset is not None:
            self._pending.setdefault(pending_asset, set()).add(key)
            self._pending_asset[key] = pending_asset

    def backfill(
        self,
        ready_photos: Mapping[str, Any],
        configure_fn: Callable[[str, Any], None],
    ) -> int:
        """用就绪图片回填仍在屏的占位图槽位并刷新保活引用，忽略已失效槽位与 TclError。参数：ready_photos/configure_fn；返回：int。"""
        updated = 0
        for aid, photo in ready_photos.items():
            for slot in self._pending.pop(aid, ()):
                self._pending_asset.pop(slot, None)
                if slot not in self._pins:
                    continue
                try:
                    configure_fn(slot, photo)
                except TclError:
                    self._pins.pop(slot, None)
                    continue
                self._pins[slot] = photo
                updated += 1
        return updated

    def poll(self, max_items: int = DEFAULT_POLL_BATCH) -> int:
        """拉取已解码图片并经绑定文本框 `image_configure` 回填在屏占位图槽位。参数：max_items (int)；返回：int。"""
        if self._loader is None or self._textbox is None:
            return 0
        ready = self._loader.drain_ready(max_items)
        for aid in list(self._pending):
            if aid not in ready:
                hit, cached = self._loader.get_cached(aid)
                if hit:
                    ready[aid] = cached
        if not ready:
            return 0
        tb = self._textbox
        return self.backfill(
            ready, lambda slot, photo: tb.image_configure(slot, image=photo)
        )

    def pinned_count(self) -> int:
        """返回当前保活的在屏图片槽位总数。参数：无；返回值类型：int。"""
        return len(self._pins)

    def pending_count(self) -> int:
        """返回当前等待异步回填的占位图槽位总数。参数：无；返回值类型：int。"""
        return len(self._pending_asset)

    def _drop_slots(self, slots: Iterable[str]) -> None:
        for slot in slots:
            self._pins.pop(slot, None)
            aid = self._pending_asset.pop(slot, None)
            if aid is not None and (bucket := self._pending.get(aid)):
                bucket.discard(slot)
                if not bucket:
                    del self._pending[aid]

    def drop_top_lines(self, cutoff: int) -> None:
        """释放虚拟行号严格小于 cutoff 的在屏图片引用与待回填槽位。参数：cutoff (int)；返回：None。"""
        dropped: list[str] = []
        for v in [v for v in self._rows if v < cutoff]:
            dropped.extend(s for _, s in self._rows.pop(v))
        self._drop_slots(dropped)

    def drop_range(
        self,
        start_vline: int,
        end_vline: int,
        *,
        start_col: int = 0,
        end_col: int = 0,
        to_end: bool = False,
    ) -> None:
        """同步范围删除按行列精确释放或平移在屏图片引用与待回填槽位。参数：起止行列与 to_end；返回：None。"""
        if not self._rows or (start_vline, start_col) >= (end_vline, end_col):
            return
        dropped: list[str] = []
        updated: dict[int, list[tuple[int, str]]] = {}
        delta = end_vline - start_vline
        for vline, entries in self._rows.items():
            if vline < start_vline:
                updated[vline] = entries
            elif to_end or vline < end_vline:
                if vline == start_vline:
                    kept = [(c, s) for c, s in entries if c < start_col]
                    dropped.extend(s for c, s in entries if c >= start_col)
                    if kept:
                        updated.setdefault(start_vline, []).extend(kept)
                else:
                    dropped.extend(s for _, s in entries)
            elif vline == end_vline:
                kept = []
                for c, s in entries:
                    if vline == start_vline and c < start_col:
                        kept.append((c, s))
                    elif c >= end_col:
                        kept.append((start_col + c - end_col, s))
                    else:
                        dropped.append(s)
                if kept:
                    updated.setdefault(start_vline, []).extend(kept)
            else:
                updated[vline - delta] = entries
        self._rows = updated
        self._drop_slots(dropped)

    def clear(self) -> None:
        """清空全部在屏图片引用与待回填占位图槽位。参数：无；返回：None。"""
        self._rows.clear()
        self._pins.clear()
        self._pending.clear()
        self._pending_asset.clear()

    def close(self) -> None:
        """清空全部槽位引用并关闭绑定的异步图片加载器。参数：无；返回：None。"""
        self.clear()
        if self._loader is not None:
            self._loader.shutdown()
