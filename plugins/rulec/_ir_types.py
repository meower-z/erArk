"""领域无关的字节码中间表示数据结构与程序产物定义。"""

from dataclasses import dataclass
from enum import IntEnum

PremiseMask = tuple[int, int, int, int]
EMPTY_MASK: PremiseMask = (0, 0, 0, 0)
PROGRAM_FORMAT_VERSION: int = 1
ABI_VERSION: int = 1
NUM_SCALE: int = 10_000


class ValType(IntEnum):
    """寄存器静态值表示类型标签。"""

    INT = 0
    BOOL = 1
    NUM = 2
    F64 = 3
    ENUM = 4
    ROW = 5


class RowOrigin(IntEnum):
    """行寄存器的来源分类，用于四类依赖分析与调用点重映射。"""

    NONE = 0
    SELF = 1
    PLAYER = 2
    REF = 3
    UNKNOWN = 4
    OTHER = 4


class DepClass(IntEnum):
    """前提记忆化的四类依赖分级与不可缓存标记。"""

    GLOBAL = 0
    SELF = 1
    PAIR = 2
    ROOM = 3
    UNCACHEABLE = 4


@dataclass(frozen=True, slots=True)
class CalendarConfig:
    """日历换算除数配置，供时钟拆解指令使用。"""

    mins_per_hour: int = 60
    hours_per_day: int = 24
    days_per_week: int = 7
    day_offset: int = 0


@dataclass(frozen=True, slots=True)
class ReadSet:
    """规则函数的静态状态读取集合，用于生成失效掩码。"""

    self_cols: frozenset[int] = frozenset()
    global_cols: frozenset[int] = frozenset()
    player_cols: frozenset[int] = frozenset()
    ref_cols: frozenset[int] = frozenset()
    room_cols: frozenset[int] = frozenset()
    clock_min: bool = False
    clock_hour: bool = False
    clock_day: bool = False
    reads_room: bool = False
    uses_rng: bool = False
    has_untracked_escape: bool = False
    scans_roster: bool = False

    def union(self, other: "ReadSet") -> "ReadSet":
        """返回两个静态读取集合的保守并集。"""
        return ReadSet(
            self_cols=self.self_cols | other.self_cols,
            global_cols=self.global_cols | other.global_cols,
            player_cols=self.player_cols | other.player_cols,
            ref_cols=self.ref_cols | other.ref_cols,
            room_cols=self.room_cols | other.room_cols,
            clock_min=self.clock_min or other.clock_min,
            clock_hour=self.clock_hour or other.clock_hour,
            clock_day=self.clock_day or other.clock_day,
            reads_room=self.reads_room or other.reads_room,
            uses_rng=self.uses_rng or other.uses_rng,
            has_untracked_escape=(
                self.has_untracked_escape or other.has_untracked_escape
            ),
            scans_roster=self.scans_roster or other.scans_roster,
        )


EMPTY_READ_SET: ReadSet = ReadSet()


@dataclass(frozen=True, slots=True)
class ConstPool:
    """跨函数共享的不可变常量池。"""

    ints: tuple[int, ...] = ()
    floats: tuple[float, ...] = ()
    symbols: tuple[str, ...] = ()
    int_sets: tuple[tuple[int, ...], ...] = ()
    const_tables: tuple[tuple[int, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class PremiseDesc:
    """记忆化探测与层级扫描使用的前提描述符。"""

    prem_id: int
    fn_id: int
    py_fn_id: int = 0
    dep_class: DepClass = DepClass.SELF


@dataclass(frozen=True, slots=True)
class TargetSpec:
    """层级扫描器使用的候选目标描述符。"""

    target_id: int
    outcome_id: int
    sort_rank: int = 0
    req_mask: PremiseMask = EMPTY_MASK
    premise_ids: tuple[int, ...] = ()
    base_weight: float = 1.0
    priority_threshold: float = 0.0


@dataclass(frozen=True, slots=True)
class TierSpec:
    """原生候选级联扫描的优先级分层规格。"""

    tier_id: int
    target_indices: tuple[int, ...] = ()
    priority_threshold: float = 0.0


@dataclass(frozen=True, slots=True)
class MemoInvalidationTables:
    """前提记忆化所需的不可变失效掩码与列槽位表。"""

    premise_count: int = 0
    char_self_mask: tuple[PremiseMask, ...] = ()
    char_player_mask: tuple[PremiseMask, ...] = ()
    char_ref_mask: tuple[PremiseMask, ...] = ()
    all_ref_mask: PremiseMask = EMPTY_MASK
    global_col_mask: tuple[PremiseMask, ...] = ()
    global_all_mask: PremiseMask = EMPTY_MASK
    clock_min_mask: PremiseMask = EMPTY_MASK
    clock_hour_mask: PremiseMask = EMPTY_MASK
    clock_day_mask: PremiseMask = EMPTY_MASK
    room_dep_mask: PremiseMask = EMPTY_MASK
    room_watched_cols: tuple[int, ...] = ()
    action_mask: PremiseMask = EMPTY_MASK
    target_col_slot: int | None = None
    target_col_is_row_index: bool = False
    room_col_slot: int | None = None
    primary_int_key: int | None = None
    mins_per_hour: int = 60
    mins_per_day: int = 1440


@dataclass(frozen=True, slots=True)
class PyEscapeSpec:
    """只读宿主逃逸调用的注册描述符。"""

    py_fn_id: int
    qualname: str
    read_only: bool = True
    read_set: ReadSet | None = None


@dataclass(frozen=True, slots=True)
class SinkSpec:
    """外部事件发射槽描述符。"""

    sink_id: int
    name: str
    arg_count: int


@dataclass(frozen=True, slots=True)
class FuncFingerprint:
    """规则函数的规范 SHA-256 指纹与运行时绑定目标。"""

    fn_id: int
    module_name: str
    attr_name: str
    registry_key: str
    code_sha256: bytes

    def hex_digest(self) -> str:
        """返回指纹摘要的小写十六进制字符串。"""
        return self.code_sha256.hex()
