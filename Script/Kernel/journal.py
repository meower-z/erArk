"""
内核事务日志、嵌套标记栈与列变更订阅流
======================================
提供零领域知识的只追加撤销日志（紧凑 int64 标量与存在标记撤销通道 + 对象撤销通道）、
严格 LIFO 校验的嵌套标记栈与确定性去重变更事件流，支撑步事务与投机执行回滚。
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from weakref import WeakSet, WeakValueDictionary

if TYPE_CHECKING:
    from Script.Kernel.read_views import Slot


class MissingType:
    """对象撤销日志中区分键缺失与显式 None 的哨兵类型"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<MISSING>"


MISSING = MissingType()
""" 对象撤销日志与槽位存储中表示条目缺失的唯一哨兵值 """

SCOPE_GLOBAL = 0
""" 变更流作用域码：全局表与列 """
SCOPE_CHARACTER = 1
""" 变更流作用域码：角色表与列 """
SCOPE_ROSTER = 2
""" 变更流作用域码：角色增删名册变化 """
SCOPE_ACTION = 3
""" 变更流作用域码：角色当前行动变化 """
SCOPE_CLOCK = 4
""" 变更流作用域码：全局时钟或子步变化 """

LANE_CHAR_CELL = 1
""" 标量撤销通道标签：角色列 (old_cell, old_present) """
LANE_GLOBAL_CELL = 2
""" 标量撤销通道标签：全局列 (old_cell, old_present) """
LANE_CHAR_STRUCT_PRESENT = 3
""" 标量撤销通道标签：角色结构体表存在标记 """
LANE_GLOBAL_STRUCT_PRESENT = 4
""" 标量撤销通道标签：全局结构体表存在标记 """
LANE_CLOCK = 5
""" 标量撤销通道标签：全局时钟 int64 """
LANE_SUB = 6
""" 标量撤销通道标签：子步计数 int64 """

OBJ_CHAR_SPILL = 1
""" 对象撤销标签：角色溢出/向量列值 """
OBJ_GLOBAL_SPILL = 2
""" 对象撤销标签：全局溢出/向量列值 """
OBJ_CHAR_FAMILY = 3
""" 对象撤销标签：角色族表槽位 """
OBJ_GLOBAL_FAMILY = 4
""" 对象撤销标签：全局族表槽位 """
OBJ_CHAR_BAG = 5
""" 对象撤销标签：角色兜底表槽位 """
OBJ_GLOBAL_BAG = 6
""" 对象撤销标签：全局兜底表槽位 """
OBJ_CHAR_EXTRA = 7
""" 对象撤销标签：角色未声明扩展键 """
OBJ_GLOBAL_EXTRA = 8
""" 对象撤销标签：全局未声明扩展键 """
OBJ_CHAR_STRUCT_EXTRA = 9
""" 对象撤销标签：角色结构体未声明字段 """
OBJ_GLOBAL_STRUCT_EXTRA = 10
""" 对象撤销标签：全局结构体未声明字段 """
OBJ_CHAR_STRUCT_RAW = 11
""" 对象撤销标签：角色结构体非映射原始值 """
OBJ_GLOBAL_STRUCT_RAW = 12
""" 对象撤销标签：全局结构体非映射原始值 """
OBJ_ACTION = 13
""" 对象撤销标签：角色行动对象 """
OBJ_ADD_CHAR = 14
""" 对象撤销标签：新增角色 """
OBJ_REMOVE_CHAR = 15
""" 对象撤销标签：移除角色 """
OBJ_OUTBOX = 16
""" 对象撤销标签：通知发件箱 """
OBJ_CLOCK_BIG = 17
""" 对象撤销标签：超出 int64 范围的时钟 """
OBJ_SUB_BIG = 18
""" 对象撤销标签：超出 int64 范围的子步 """
OBJ_INDEX = 19
""" 对象撤销标签：派生索引映射 """

_SCALAR_RECORD_WIDTH = 4
_FEED_RECORD_WIDTH = 3


class UndoApplier(Protocol):
    """回滚时接收标量与对象撤销记录的应用器协议"""

    def apply_scalar_undo(
        self, lane_tag: int, flat_index: int, old_cell: int, old_present: int
    ) -> None:
        """恢复一条 int64 标量与存在标记撤销记录"""
        ...

    def apply_object_undo(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> None:
        """恢复一条对象撤销记录"""
        ...


@dataclass(slots=True)
class _Mark:
    """活跃事务或投机标记的水位快照与中途排空事件记录"""

    mark_id: int
    target_scalar: int
    target_obj: int
    target_feed: int
    drained_feed: array[int] | None = None
    published_index: tuple[set[Slot], Callable[[set[Slot]], None]] | None = None


class RowChanges:
    __slots__ = ("_pending", "_group", "__weakref__")

    def __init__(self, group: WeakSet[RowChanges]) -> None:
        self._group = group
        group.add(self)
        self._pending: set[tuple[int, int]] = set()

    def take(self) -> set[tuple[int, int]]:
        changes, self._pending = self._pending, set()
        return changes


class Journal:
    """单追加撤销日志、嵌套标记栈与列变更订阅流"""

    __slots__ = (
        "_scalar",
        "_obj",
        "_obj_scalar_pos",
        "_feed",
        "_marks",
        "_next_mark_id",
        "_replaying",
        "_feed_generation",
        "_row_watchers",
        "retain_undo",
        "undo_generation",
    )

    def __init__(self) -> None:
        """初始化空日志、空标记栈与空变更流"""
        self._scalar: array[int] = array("q")
        self._obj: list[tuple[int, int, object, object]] = []
        self._obj_scalar_pos: array[int] = array("Q")
        self._feed: array[int] = array("q")
        self._marks: list[_Mark] = []
        self._next_mark_id: int = 1
        self._replaying: bool = False
        self._feed_generation: int = 0
        self._row_watchers: WeakValueDictionary[int, WeakSet[RowChanges]] = (
            WeakValueDictionary()
        )
        self.retain_undo = False
        self.undo_generation = 0

    @property
    def recording(self) -> bool:
        return self.retain_undo or bool(self._marks)

    def position(self) -> tuple[int, int]:
        return len(self._scalar), len(self._obj)

    def rewind_copy(
        self, position: tuple[int, int], applier: UndoApplier
    ) -> None:
        replay = Journal()
        replay._scalar = self._scalar[:]
        replay._obj = self._obj[:]
        replay._obj_scalar_pos = self._obj_scalar_pos[:]
        replay._marks.append(_Mark(0, *position, 0))
        replay.rollback_to(0, applier)

    def watch_row(self, row_id: int) -> RowChanges:
        return RowChanges(self._row_watchers.setdefault(row_id, WeakSet()))

    def _notify(self, scope: int, row: int, slot: int) -> None:
        if scope in (SCOPE_GLOBAL, SCOPE_CLOCK):
            return
        if watchers := self._row_watchers.get(row):
            for changes in watchers:
                changes._pending.add((scope, slot))

    @property
    def is_replaying(self) -> bool:
        """当前是否正处于回滚重放过程中"""
        return self._replaying

    @property
    def mark_depth(self) -> int:
        """当前尚未提交或回滚的嵌套标记深度"""
        return len(self._marks)

    @property
    def has_active_marks(self) -> bool:
        """是否存在活跃的事务或投机标记"""
        return bool(self._marks)

    @property
    def scalar_record_count(self) -> int:
        """标量撤销通道当前记录条数"""
        return len(self._scalar) // _SCALAR_RECORD_WIDTH

    @property
    def object_record_count(self) -> int:
        """对象撤销通道当前记录条数"""
        return len(self._obj)

    @property
    def pending_feed_count(self) -> int:
        """变更流当前待排空的原始事件条数"""
        return len(self._feed) // _FEED_RECORD_WIDTH

    @property
    def feed_generation(self) -> int:
        """变更流发生回滚、清空或重置时的单调代际计数"""
        return self._feed_generation

    @property
    def raw_feed(self) -> memoryview:
        """返回底层连续 array('q') 变更流缓冲的只读 memoryview 供原生只读借用"""
        return memoryview(self._feed).toreadonly()

    def record_scalar(
        self, lane_tag: int, flat_index: int, old_cell: int, old_present: int
    ) -> None:
        """向 int64 标量通道追加一条紧凑 4-int64 撤销记录（原子携带列值与存在标记）"""
        if self._replaying:
            return
        buf = self._scalar
        buf.append(lane_tag)
        buf.append(flat_index)
        buf.append(old_cell)
        buf.append(old_present)

    def record_object(
        self, op_tag: int, index: int, aux: object, old_value: object
    ) -> None:
        """向对象撤销通道追加一条记录，并登记当时的标量通道水位以保证严格逆序回滚"""
        if self._replaying:
            return
        self._obj.append((op_tag, index, aux, old_value))
        self._obj_scalar_pos.append(len(self._scalar))

    def record_change(self, scope_code: int, row_id: int, slot_id: int) -> None:
        """向变更流追加一条 (scope_code, row_id, slot_id) 触达事件"""
        if self._replaying:
            return
        feed = self._feed
        feed.append(scope_code)
        feed.append(row_id)
        feed.append(slot_id)
        if self._row_watchers:
            self._notify(scope_code, row_id, slot_id)

    def mark(self) -> int:
        """压入一个新的事务/阶段/投机标记并返回单调递增的 mark_id"""
        mark_id = self._next_mark_id
        self._next_mark_id = mark_id + 1
        self._marks.append(
            _Mark(mark_id, len(self._scalar), len(self._obj), len(self._feed))
        )
        return mark_id

    def commit_mark(self, mark_id: int) -> None:
        """按严格 LIFO 校验并提交栈顶标记，最外层提交时回收撤销缓冲并保留变更流"""
        if not self._marks:
            raise ValueError(f"cannot commit mark {mark_id}: mark stack empty")
        top_id = self._marks[-1].mark_id
        if top_id != mark_id:
            raise ValueError(
                f"LIFO violation: expected mark {top_id}, got {mark_id}"
            )
        mark = self._marks.pop()
        if mark.published_index is not None and self._marks:
            self.track_index_flush(*mark.published_index)
        if not self.recording:
            self.discard_undo()

    def discard_undo(self) -> None:
        if not self._marks:
            self.undo_generation += 1
            del self._scalar[:]
            self._obj.clear()
            del self._obj_scalar_pos[:]

    def track_index_flush(
        self, slots: set[Slot], restore: Callable[[set[Slot]], None]
    ) -> None:
        mark = self._marks[-1]
        if mark.published_index is None:
            mark.published_index = (slots, restore)
        else:
            mark.published_index[0].update(slots)

    def mark_has_drained_feed(self, mark_id: int) -> bool:
        """判断栈顶指定标记期间是否发生过变更流排空或清空"""
        return bool(
            self._marks
            and self._marks[-1].mark_id == mark_id
            and self._marks[-1].drained_feed
        )

    def rollback_to(self, mark_id: int, applier: UndoApplier) -> None:
        """按严格 LIFO 校验并精确逆序回滚至栈顶标记；应用器抛错时保留未完成撤销记录与标记"""
        if not self._marks:
            raise ValueError(
                f"cannot rollback mark {mark_id}: mark stack empty"
            )
        mark = self._marks[-1]
        if mark.mark_id != mark_id:
            raise ValueError(
                f"LIFO violation: expected mark {mark.mark_id}, got {mark_id}"
            )
        target_scalar = mark.target_scalar
        target_obj = mark.target_obj
        target_feed = mark.target_feed
        if self._row_watchers:
            for buf, start in (
                (self._feed, target_feed),
                (mark.drained_feed, 0),
            ):
                if buf is not None:
                    for i in range(start, len(buf), _FEED_RECORD_WIDTH):
                        self._notify(buf[i], buf[i + 1], buf[i + 2])
        scalar = self._scalar
        obj = self._obj
        obj_pos = self._obj_scalar_pos
        scalar_cursor = len(scalar)
        obj_cursor = len(obj)
        prev_replaying = self._replaying
        self._replaying = True
        try:
            while obj_cursor > target_obj:
                stop_scalar = obj_pos[obj_cursor - 1]
                if stop_scalar < target_scalar:
                    stop_scalar = target_scalar
                while scalar_cursor > stop_scalar:
                    next_sc = scalar_cursor - _SCALAR_RECORD_WIDTH
                    applier.apply_scalar_undo(
                        scalar[next_sc],
                        scalar[next_sc + 1],
                        scalar[next_sc + 2],
                        scalar[next_sc + 3],
                    )
                    scalar_cursor = next_sc
                op_tag, index, aux, old_value = obj[obj_cursor - 1]
                applier.apply_object_undo(op_tag, index, aux, old_value)
                obj_cursor -= 1
            while scalar_cursor > target_scalar:
                next_sc = scalar_cursor - _SCALAR_RECORD_WIDTH
                applier.apply_scalar_undo(
                    scalar[next_sc],
                    scalar[next_sc + 1],
                    scalar[next_sc + 2],
                    scalar[next_sc + 3],
                )
                scalar_cursor = next_sc
        except BaseException:
            del scalar[scalar_cursor:]
            del obj[obj_cursor:]
            del obj_pos[obj_cursor:]
            self._replaying = prev_replaying
            raise
        self._marks.pop()
        del scalar[target_scalar:]
        del obj[target_obj:]
        del obj_pos[target_obj:]
        del self._feed[min(target_feed, len(self._feed)) :]
        if mark.drained_feed:
            self._feed.extend(mark.drained_feed)
        self._feed_generation += 1
        self.undo_generation += 1
        self._replaying = prev_replaying
        if mark.published_index is not None:
            slots, restore = mark.published_index
            restore(slots)

    def peek_feed_from(
        self, start_event: int = 0
    ) -> tuple[tuple[int, int, int], ...]:
        """以首次出现顺序返回自指定事件序号起的去重变更流元组（不清空变更流）"""
        feed = self._feed
        start_idx = max(0, start_event) * _FEED_RECORD_WIDTH
        if start_idx >= len(feed):
            return ()
        seen: set[tuple[int, int, int]] = set()
        ordered: list[tuple[int, int, int]] = []
        for idx in range(start_idx, len(feed), _FEED_RECORD_WIDTH):
            item = (feed[idx], feed[idx + 1], feed[idx + 2])
            if item not in seen:
                seen.add(item)
                ordered.append(item)
        return tuple(ordered)

    def peek_feed(self) -> tuple[tuple[int, int, int], ...]:
        """以首次出现顺序返回当前变更流的去重事件元组（不清空变更流）"""
        return self.peek_feed_from(0)

    def clear_feed(self) -> None:
        """清空当前变更流，并将活跃标记水位之后的事件记入回滚补发缓冲"""
        feed = self._feed
        if not feed:
            return
        if self._marks:
            feed_len = len(feed)
            for mark in self._marks:
                if mark.target_feed < feed_len:
                    chunk = feed[mark.target_feed :]
                    if mark.drained_feed is None:
                        mark.drained_feed = chunk
                    else:
                        mark.drained_feed.extend(chunk)
                mark.target_feed = 0
        del feed[:]
        self._feed_generation += 1

    def drain_feed(self) -> tuple[tuple[int, int, int], ...]:
        """返回自上次排空以来的去重 (scope_code, row_id, slot_id) 事件并清空变更流"""
        events = self.peek_feed()
        self.clear_feed()
        return events

    def clear(self) -> None:
        """步外清空撤销日志、标记栈与变更流（永不持久化保存）"""
        del self._scalar[:]
        self._obj.clear()
        del self._obj_scalar_pos[:]
        del self._feed[:]
        self._feed_generation += 1
        self.undo_generation += 1
        self._marks.clear()
