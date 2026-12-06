"""纯 Python 虚拟行分桶跨度索引模块，用于追踪 Tk 文本框中的按钮与悬停提示范围。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

Pos = tuple[int, int]
"""虚拟坐标 `(virtual_line, col)`，其中 `virtual_line = tk_line + line_bias`。"""


def parse_index(index: str) -> Pos:
    """将 Tk 规范索引 `"line.col"` 解析为整数二元组。参数：index (str)；返回：Pos。"""
    line_s, col_s = index.split(".")
    return int(line_s), int(col_s)


def _covered_lines(start: Pos, end: Pos) -> range:
    if start >= end:
        return range(0)
    last_v = end[0] - 1 if (end[1] == 0 and end[0] > start[0]) else end[0]
    return range(start[0], last_v + 1)


def _shift_pos(pos: Pos, start: Pos, end: Pos) -> Pos:
    if pos <= start:
        return pos
    if pos <= end:
        return start
    if pos[0] == end[0]:
        return (start[0], start[1] + pos[1] - end[1])
    return (pos[0] - (end[0] - start[0]), pos[1])


def _replace_in_buckets[T](
    buckets: dict[int, list[T]], old_span: T, new_span: T, lines: range
) -> None:
    for v in lines:
        bucket = buckets.get(v)
        if bucket is None:
            continue
        for idx, item in enumerate(bucket):
            if item == old_span:
                bucket[idx] = new_span
                break


def _pop_unique[T, K](
    buckets: dict[int, list[T]], lines: Iterable[int], key: Callable[[T], K]
) -> list[T]:
    seen: set[K] = set()
    items: list[T] = []
    for v in lines:
        for item in buckets.pop(v, ()):
            k = key(item)
            if k not in seen:
                seen.add(k)
                items.append(item)
    return items


@dataclass(frozen=True, slots=True)
class ButtonSpan:
    """不可变按钮跨度记录，保存命令编号、虚拟起止坐标、样式标签、提示文本及图片标记。"""

    command_id: str
    start: Pos
    end: Pos
    normal_tags: tuple[str, ...]
    hover_tags: tuple[str, ...]
    tooltip: str
    is_image: bool = False


@dataclass(frozen=True, slots=True)
class TooltipSpan:
    """不可变纯文本悬停提示跨度记录，保存虚拟起止坐标与提示内容。"""

    start: Pos
    end: Pos
    text: str


type _AnySpan = ButtonSpan | TooltipSpan


def _trim_tail_kind[T: _AnySpan](
    buckets: dict[int, list[T]],
    items: list[T],
    start: Pos,
    on_update: Callable[[T], None],
) -> tuple[list[T], list[T]]:
    removed: list[T] = []
    replaced: list[T] = []
    for span in items:
        if span.end <= start:
            buckets.setdefault(start[0], []).append(span)
        elif span.start >= start:
            removed.append(span)
        else:
            trunc = replace(span, end=start)
            on_update(trunc)
            replaced.append(span)
            if span.start[0] < start[0]:
                _replace_in_buckets(
                    buckets, span, trunc, range(span.start[0], start[0])
                )
            if start[1] > 0:
                buckets.setdefault(start[0], []).append(trunc)
    return removed, replaced


def _shift_general_kind[T: _AnySpan](
    buckets: dict[int, list[T]],
    items: list[T],
    start: Pos,
    end: Pos,
    on_update: Callable[[T], None],
) -> tuple[list[T], list[T]]:
    removed: list[T] = []
    replaced: list[T] = []
    for span in items:
        ns = _shift_pos(span.start, start, end)
        ne = _shift_pos(span.end, start, end)
        if ns >= ne:
            removed.append(span)
            continue
        upd = (
            span
            if (ns == span.start and ne == span.end)
            else replace(span, start=ns, end=ne)
        )
        if upd is not span:
            on_update(upd)
            replaced.append(span)
            if span.start[0] < start[0]:
                _replace_in_buckets(
                    buckets, span, upd, range(span.start[0], start[0])
                )
        for v in _covered_lines(upd.start, upd.end):
            if v >= start[0]:
                buckets.setdefault(v, []).append(upd)
    return removed, replaced


class SpanIndex:
    """按虚拟行分桶的按钮与悬停提示跨度索引，支持 O(1) 顶部裁剪偏移与 O(panel) 尾部删除。"""

    def __init__(self) -> None:
        """初始化空跨度索引，虚拟行偏移与最大行号均置零。参数：无；返回：None。"""
        self._line_bias = 0
        self._max_vline = 0
        self._buttons_by_id: dict[str, ButtonSpan] = {}
        self._buttons_by_line: dict[int, list[ButtonSpan]] = {}
        self._tooltips_by_line: dict[int, list[TooltipSpan]] = {}

    def _to_virtual(self, tk_index: str) -> Pos:
        line, col = parse_index(tk_index)
        return (line + self._line_bias, col)

    def tk_range(self, span: ButtonSpan | TooltipSpan) -> tuple[str, str]:
        """将跨度虚拟坐标换算回当前 Tk `"L.C"` 起止索引对。参数：span；返回：tuple[str, str]。"""
        bias = self._line_bias
        return (
            f"{span.start[0] - bias}.{span.start[1]}",
            f"{span.end[0] - bias}.{span.end[1]}",
        )

    def add_button(
        self,
        command_id: str,
        start_tk: str,
        end_tk: str,
        normal_tags: tuple[str, ...],
        hover_tags: tuple[str, ...],
        tooltip: str = "",
        is_image: bool = False,
    ) -> ButtonSpan | None:
        """登记按钮跨度并按覆盖行分桶，空范围忽略，同编号替换旧值。参数：按钮信息；返回：ButtonSpan | None。"""
        start, end = self._to_virtual(start_tk), self._to_virtual(end_tk)
        lines = _covered_lines(start, end)
        if not lines:
            return None
        if command_id in self._buttons_by_id:
            self.remove_button(command_id)
        span = ButtonSpan(
            command_id, start, end, normal_tags, hover_tags, tooltip, is_image
        )
        self._buttons_by_id[command_id] = span
        for v in lines:
            self._buttons_by_line.setdefault(v, []).append(span)
        self._max_vline = max(self._max_vline, lines.stop - 1)
        return span

    def add_tooltip(
        self, start_tk: str, end_tk: str, text: str
    ) -> TooltipSpan | None:
        """登记纯文本提示跨度并按覆盖行分桶，空范围或空文本忽略。参数：起止索引与文本；返回：TooltipSpan | None。"""
        if not text:
            return None
        start, end = self._to_virtual(start_tk), self._to_virtual(end_tk)
        lines = _covered_lines(start, end)
        if not lines:
            return None
        span = TooltipSpan(start, end, text)
        for v in lines:
            self._tooltips_by_line.setdefault(v, []).append(span)
        self._max_vline = max(self._max_vline, lines.stop - 1)
        return span

    def get_button(self, command_id: str) -> ButtonSpan | None:
        """按命令编号查询按钮跨度。参数：command_id (str)；返回：ButtonSpan | None。"""
        return self._buttons_by_id.get(command_id)

    def button_ids(self) -> tuple[str, ...]:
        """返回当前全部活跃按钮命令编号元组。参数：无；返回：tuple[str, ...]。"""
        return tuple(self._buttons_by_id)

    def button_span(self, command_id: str) -> tuple[str, str] | None:
        """返回指定按钮当前 Tk 起止索引对。参数：command_id (str)；返回：tuple[str, str] | None。"""
        span = self._buttons_by_id.get(command_id)
        return None if span is None else self.tk_range(span)

    def button_spans(self) -> dict[str, tuple[str, str]]:
        """返回全部活跃按钮命令编号到当前 Tk 起止索引对的映射。参数：无；返回：dict[str, tuple[str, str]]。"""
        return {
            cid: self.tk_range(span)
            for cid, span in self._buttons_by_id.items()
        }

    def tooltip_count(self) -> int:
        """返回当前去重后的活跃纯文本提示跨度数量。参数：无；返回：int。"""
        return len(
            {
                tip
                for bucket in self._tooltips_by_line.values()
                for tip in bucket
            }
        )

    def remove_button(self, command_id: str) -> ButtonSpan | None:
        """按命令编号移除按钮跨度并清理对应行桶。参数：command_id (str)；返回：ButtonSpan | None。"""
        removed = self.remove_buttons((command_id,))
        return removed[0] if removed else None

    def remove_buttons(self, command_ids: Iterable[str]) -> list[ButtonSpan]:
        """批量移除指定命令编号的按钮跨度，每个受影响行桶仅过滤一次。参数：command_ids；返回：list[ButtonSpan]。"""
        spans: list[ButtonSpan] = []
        drop_ids: set[str] = set()
        lines: set[int] = set()
        for cid in command_ids:
            span = self._buttons_by_id.pop(cid, None)
            if span is None:
                continue
            spans.append(span)
            drop_ids.add(cid)
            lines.update(_covered_lines(span.start, span.end))
        for v in lines:
            bucket = self._buttons_by_line.get(v)
            if bucket is None:
                continue
            kept = [item for item in bucket if item.command_id not in drop_ids]
            if kept:
                self._buttons_by_line[v] = kept
            else:
                del self._buttons_by_line[v]
        return spans

    def pop_all_buttons(self) -> list[ButtonSpan]:
        """O(N) 一次性清空并返回全部活跃按钮跨度。参数：无；返回：list[ButtonSpan]。"""
        spans = list(self._buttons_by_id.values())
        self._buttons_by_id.clear()
        self._buttons_by_line.clear()
        return spans

    def button_at(self, tk_index: str) -> ButtonSpan | None:
        """按当前 Tk 索引查找按钮跨度，重叠时后登记优先。参数：tk_index (str)；返回：ButtonSpan | None。"""
        pos = self._to_virtual(tk_index)
        for span in reversed(self._buttons_by_line.get(pos[0], ())):
            if span.start <= pos < span.end:
                return span
        return None

    def tooltip_at(self, tk_index: str) -> TooltipSpan | None:
        """按当前 Tk 索引查找纯文本提示跨度，重叠时后登记优先。参数：tk_index (str)；返回：TooltipSpan | None。"""
        pos = self._to_virtual(tk_index)
        for span in reversed(self._tooltips_by_line.get(pos[0], ())):
            if span.start <= pos < span.end:
                return span
        return None

    def trim_top(self, lines_deleted: int) -> tuple[set[str], set[TooltipSpan]]:
        """同步顶部裁剪 `lines_deleted` 行，仅弹出被删行桶并推进偏移。参数：lines_deleted (int)；返回：被删集合对。"""
        if lines_deleted <= 0:
            return set(), set()
        old_bias = self._line_bias
        new_bias = old_bias + lines_deleted
        cutoff: Pos = (new_bias + 1, 0)
        popped = range(old_bias + 1, new_bias + 1)
        btns = _pop_unique(
            self._buttons_by_line, popped, lambda b: b.command_id
        )
        tips = _pop_unique(self._tooltips_by_line, popped, lambda t: t)
        removed_btns: set[str] = set()
        for btn in btns:
            if btn.end <= cutoff:
                self._buttons_by_id.pop(btn.command_id, None)
                removed_btns.add(btn.command_id)
            else:
                clamped = replace(btn, start=cutoff)
                self._buttons_by_id[btn.command_id] = clamped
                _replace_in_buckets(
                    self._buttons_by_line,
                    btn,
                    clamped,
                    _covered_lines(cutoff, btn.end),
                )
        removed_tips: set[TooltipSpan] = set()
        for tip in tips:
            removed_tips.add(tip)
            if tip.end > cutoff:
                clamped_t = TooltipSpan(cutoff, tip.end, tip.text)
                _replace_in_buckets(
                    self._tooltips_by_line,
                    tip,
                    clamped_t,
                    _covered_lines(cutoff, tip.end),
                )
        self._line_bias = new_bias
        if not self._buttons_by_line and not self._tooltips_by_line:
            self._max_vline = 0
        return removed_btns, removed_tips

    def delete_range(
        self, start_tk: str, end_tk: str
    ) -> tuple[set[str], set[TooltipSpan]]:
        """同步删除 `[start_tk, end_tk)` 范围；尾部删除 O(panel)，中段删除平移后续跨度。参数：起止索引；返回：被删集合对。"""
        start, end = self._to_virtual(start_tk), self._to_virtual(end_tk)
        if start >= end:
            return set(), set()
        is_tail = end[0] >= self._max_vline and not any(
            span.end > end
            for span in (
                *self._buttons_by_line.get(end[0], ()),
                *self._tooltips_by_line.get(end[0], ()),
            )
        )
        if is_tail:
            return self._delete_tail(start)
        return self._delete_general(start, end)

    def _update_btn(self, btn: ButtonSpan) -> None:
        self._buttons_by_id[btn.command_id] = btn

    def _delete_tail(self, start: Pos) -> tuple[set[str], set[TooltipSpan]]:
        if start[0] > self._max_vline:
            return set(), set()
        popped = range(start[0], self._max_vline + 1)
        btns = _pop_unique(
            self._buttons_by_line, popped, lambda b: b.command_id
        )
        tips = _pop_unique(self._tooltips_by_line, popped, lambda t: t)
        dropped_btns, _ = _trim_tail_kind(
            self._buttons_by_line, btns, start, self._update_btn
        )
        dropped_tips, replaced_tips = _trim_tail_kind(
            self._tooltips_by_line, tips, start, lambda _t: None
        )
        removed_btns: set[str] = set()
        for btn in dropped_btns:
            self._buttons_by_id.pop(btn.command_id, None)
            removed_btns.add(btn.command_id)
        self._max_vline = (
            0
            if not self._buttons_by_line and not self._tooltips_by_line
            else min(self._max_vline, start[0])
        )
        return removed_btns, set(dropped_tips) | set(replaced_tips)

    def _delete_general(
        self, start: Pos, end: Pos
    ) -> tuple[set[str], set[TooltipSpan]]:
        btn_keys = sorted(v for v in self._buttons_by_line if v >= start[0])
        tip_keys = sorted(v for v in self._tooltips_by_line if v >= start[0])
        btns = _pop_unique(
            self._buttons_by_line, btn_keys, lambda b: b.command_id
        )
        tips = _pop_unique(self._tooltips_by_line, tip_keys, lambda t: t)
        dropped_btns, _ = _shift_general_kind(
            self._buttons_by_line, btns, start, end, self._update_btn
        )
        dropped_tips, replaced_tips = _shift_general_kind(
            self._tooltips_by_line, tips, start, end, lambda _t: None
        )
        removed_btns: set[str] = set()
        for btn in dropped_btns:
            self._buttons_by_id.pop(btn.command_id, None)
            removed_btns.add(btn.command_id)
        self._max_vline = max(
            max(self._buttons_by_line, default=0),
            max(self._tooltips_by_line, default=0),
        )
        return removed_btns, set(dropped_tips) | set(replaced_tips)

    def clear(self) -> None:
        """清空全部跨度记录并重置虚拟行偏移与最大行号。参数：无；返回：None。"""
        self._line_bias = 0
        self._max_vline = 0
        self._buttons_by_id.clear()
        self._buttons_by_line.clear()
        self._tooltips_by_line.clear()
