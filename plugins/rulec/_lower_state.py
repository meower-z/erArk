"""寄存器分配器与共享常量池构造器，支撑字节码降级状态管理。"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import struct
from typing import Protocol

from plugins.rulec._frontend_validate import (
    BlockerDiagnostic,
    CompileBlockerError,
)
from plugins.rulec.env import AccessorPattern, ColumnMeta
from plugins.rulec.ir import ConstPool, MAX_REGS, RowOrigin, ValType


@dataclass(frozen=True, slots=True)
class RegState:
    """带静态值类型与可选行来源标签的寄存器状态。"""

    reg: int
    vtype: ValType
    origin: RowOrigin = RowOrigin.NONE


@dataclass(frozen=True, slots=True)
class ViewAlias:
    """局部变量或内联调用绑定的只读视图描述符，持有绑定时已求值的行寄存器。"""

    pat: AccessorPattern
    row: RegState | None = None
    vec_meta: ColumnMeta | None = None


class ConstPoolBuilder:
    """跨函数共享的去重常量池构造器，支持外部枚举驻留编码表。"""

    def __init__(self, enum_codes: Mapping[str, int] | None = None) -> None:
        """初始化各常量分区并载入可选的外部枚举编码表。"""
        self._ints: list[int] = []
        self._int_idx: dict[int, int] = {}
        self._floats: list[float] = []
        self._float_idx: dict[bytes, int] = {}
        self._symbols: list[str] = []
        self._sym_idx: dict[str, int] = {}
        self._sets: list[tuple[int, ...]] = []
        self._set_idx: dict[tuple[int, ...], int] = {}
        self._tables: list[tuple[int, ...]] = []
        self._table_id_map: dict[int, int] = {}
        self._enum_codes: dict[str, int] = dict(enum_codes or {})
        self._sym_base: int = max(self._enum_codes.values(), default=0)

    @staticmethod
    def _intern[K, V](
        index: dict[K, int], items: list[V], key: K, val: V
    ) -> int:
        """按去重键将常量条目驻留到目标分区并返回下标。"""
        idx = index.get(key)
        if idx is None:
            idx = len(items)
            items.append(val)
            index[key] = idx
        return idx

    def add_int(self, val: int) -> int:
        """向 64 位整数常量池添加整数并返回下标。"""
        return self._intern(self._int_idx, self._ints, val, val)

    def add_float(self, val: float) -> int:
        """按 IEEE-754 位模式向浮点常量池添加浮点数并返回下标。"""
        return self._intern(
            self._float_idx, self._floats, struct.pack("<d", val), val
        )

    def add_symbol(self, sym: str) -> int:
        """向符号池添加字符串并返回从 0 起的内部下标。"""
        return self._intern(self._sym_idx, self._symbols, sym, sym)

    def resolve_enum(self, sym: str) -> int:
        """将枚举字符串解析为稳定正整数编码，优先使用外部驻留表。"""
        code = self._enum_codes.get(sym)
        if code is not None:
            return code
        return self._sym_base + self.add_symbol(sym) + 1

    def add_int_set(self, items: Iterable[int]) -> int:
        """对整数集合排序去重后写入常量集合池并返回下标。"""
        key = tuple(sorted(set(items)))
        return self._intern(self._set_idx, self._sets, key, key)

    def add_const_table(self, table_id: int, values: tuple[int, ...]) -> int:
        """按表编号向常量查找表池写入整数序列并返回池下标。"""
        return self._intern(self._table_id_map, self._tables, table_id, values)

    def build(self) -> ConstPool:
        """冻结并返回不可变 ConstPool 快照。"""
        return ConstPool(
            ints=tuple(self._ints),
            floats=tuple(self._floats),
            symbols=tuple(self._symbols),
            int_sets=tuple(self._sets),
            const_tables=tuple(self._tables),
        )


class RegAlloc:
    """受 MAX_REGS 上限约束的线性扫描寄存器分配器。"""

    def __init__(self, fn_name: str) -> None:
        """初始化寄存器分配器，分离局部槽位映射与当前控制流点类型。"""
        self.fn_name = fn_name
        self.locals: dict[str, RegState] = {}
        self._local_regs: dict[str, int] = {}
        self._view_regs: dict[str, int] = {}
        self._pinned: set[int] = set()
        self._temps: set[int] = set()
        self.peak: int = 0

    def _check(self, reg: int) -> None:
        """校验寄存器编号不超过上限并更新峰值计数。"""
        if reg >= MAX_REGS:
            raise CompileBlockerError(
                self.fn_name,
                (
                    BlockerDiagnostic(
                        "REG_OVERFLOW", f"exceeded {MAX_REGS} regs"
                    ),
                ),
            )
        if reg + 1 > self.peak:
            self.peak = reg + 1

    def _first_free(self) -> int:
        """返回首个未占用的寄存器编号，无可用槽位时抛出溢出错误。"""
        used = self._pinned | self._temps
        for reg in range(MAX_REGS):
            if reg not in used:
                return reg
        self._check(MAX_REGS)
        return MAX_REGS

    def bind_arg(
        self, name: str, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        """按形参顺序绑定函数入参寄存器。"""
        reg = len(self.locals)
        self._check(reg)
        self._pinned.add(reg)
        self._local_regs[name] = reg
        st = RegState(reg, vtype, origin)
        self.locals[name] = st
        return st

    def set_local(
        self, name: str, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        """为局部变量复用固定寄存器槽位并更新当前控制流点的类型标签。"""
        reg = self._local_regs.get(name)
        if reg is None:
            reg = self._first_free()
            self._local_regs[name] = reg
        self._check(reg)
        self._pinned.add(reg)
        st = RegState(reg, vtype, origin)
        self.locals[name] = st
        return st

    def alloc_view_reg(
        self, name: str, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        """为视图别名分配并复用独立固定寄存器槽位，不暴露到普通局部变量表。"""
        reg = self._view_regs.get(name)
        if reg is None:
            reg = self._first_free()
            self._view_regs[name] = reg
        self._check(reg)
        self._pinned.add(reg)
        return RegState(reg, vtype, origin)

    def alloc_temp(
        self, vtype: ValType, origin: RowOrigin = RowOrigin.NONE
    ) -> RegState:
        """分配一个临时寄存器并标记为临时占用。"""
        reg = self._first_free()
        self._check(reg)
        self._temps.add(reg)
        return RegState(reg, vtype, origin)

    def free_temp(self, reg: int) -> None:
        """释放未固定为局部变量的临时寄存器。"""
        if reg in self._temps and reg not in self._pinned:
            self._temps.discard(reg)

    def alloc_block(self, count: int) -> int:
        """分配连续 count 个临时寄存器供调用传参使用，返回起始编号。"""
        if count == 0:
            return 0
        used = self._pinned | self._temps
        for base in range(MAX_REGS - count + 1):
            if all((base + i) not in used for i in range(count)):
                for i in range(count):
                    self._check(base + i)
                    self._temps.add(base + i)
                return base
        self._check(MAX_REGS)
        return 0

    def free_block(self, base: int, count: int) -> None:
        """批量释放连续临时寄存器区段。"""
        for i in range(count):
            self.free_temp(base + i)


@dataclass(slots=True)
class LowerSideSnap:
    """循环类型迭代回滚时保存的降级器读取集合与调用点快照。"""

    self_cols: set[int]
    global_cols: set[int]
    player_cols: set[int]
    ref_cols: set[int]
    room_cols: set[int]
    clock_min: bool
    clock_hour: bool
    clock_day: bool
    reads_room: bool
    uses_rng: bool
    has_untracked_escape: bool
    scans_roster: bool
    callees: list[int]
    call_sites: list[tuple[int, int]]
    py_escapes: list[int]
    ret_type: ValType | None
    seen_ret_types: list[ValType]


class _SideTarget(Protocol):
    """持有降级器侧状态字段的目标对象协议。"""

    self_cols: set[int]
    global_cols: set[int]
    player_cols: set[int]
    ref_cols: set[int]
    room_cols: set[int]
    clock_min: bool
    clock_hour: bool
    clock_day: bool
    reads_room: bool
    uses_rng: bool
    has_untracked_escape: bool
    scans_roster: bool
    callees: list[int]
    call_sites: list[tuple[int, int]]
    py_escapes: list[int]
    ret_type: ValType | None
    seen_ret_types: list[ValType]


def take_side_snap(target: _SideTarget) -> LowerSideSnap:
    """拍摄降级器侧状态快照，供循环回边重降级时无损恢复。"""
    return LowerSideSnap(
        self_cols=set(target.self_cols),
        global_cols=set(target.global_cols),
        player_cols=set(target.player_cols),
        ref_cols=set(target.ref_cols),
        room_cols=set(target.room_cols),
        clock_min=target.clock_min,
        clock_hour=target.clock_hour,
        clock_day=target.clock_day,
        reads_room=target.reads_room,
        uses_rng=target.uses_rng,
        has_untracked_escape=target.has_untracked_escape,
        scans_roster=target.scans_roster,
        callees=list(target.callees),
        call_sites=list(target.call_sites),
        py_escapes=list(target.py_escapes),
        ret_type=target.ret_type,
        seen_ret_types=list(target.seen_ret_types),
    )


def apply_side_snap(target: _SideTarget, snap: LowerSideSnap) -> None:
    """将侧状态快照回写到降级器实例。"""
    target.self_cols = set(snap.self_cols)
    target.global_cols = set(snap.global_cols)
    target.player_cols = set(snap.player_cols)
    target.ref_cols = set(snap.ref_cols)
    target.room_cols = set(snap.room_cols)
    target.clock_min = snap.clock_min
    target.clock_hour = snap.clock_hour
    target.clock_day = snap.clock_day
    target.reads_room = snap.reads_room
    target.uses_rng = snap.uses_rng
    target.has_untracked_escape = snap.has_untracked_escape
    target.scans_roster = snap.scans_roster
    target.callees = list(snap.callees)
    target.call_sites = list(snap.call_sites)
    target.py_escapes = list(snap.py_escapes)
    target.ret_type = snap.ret_type
    target.seen_ret_types = list(snap.seen_ret_types)
