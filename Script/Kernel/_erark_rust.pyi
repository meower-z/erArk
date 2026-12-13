"""
Script.Kernel._erark_rust 原生扩展的类型存根
==========================================
声明 Rust PyO3 扩展导出的 ABI 版本、后端元数据及四个工具插件桥接接口
（条件筛选、加权与确定性采样、季节历法与图最短路径）。
"""

from collections.abc import Callable, Iterable
from typing import Any

ABI_VERSION: tuple[int, int, int]

class RustConditionFilter:
    """Rust 零先验选择性递归聚类条件筛选索引。"""

    def __init__(
        self,
        specs: Iterable[tuple[int, str, int, tuple[int, str, str, str]]],
        values: Iterable[Any],
        items: Iterable[tuple[Iterable[int], int]],
        payloads: Iterable[Any],
    ) -> None: ...
    def __len__(self) -> int: ...
    def match(
        self,
        snapshot: Any,
        predicate_eval: Callable[[Any, str], bool] | None = None,
        *,
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[Any]: ...

class RustSamplingRng:
    """Rust 确定性伪随机数生成器（SplitMix64 播种 + Xoshiro256**）。"""

    def __init__(self, seed: int) -> None: ...
    @classmethod
    def from_state(cls, state: Iterable[int]) -> RustSamplingRng: ...
    @property
    def state(self) -> tuple[int, int, int, int]: ...
    def copy(self) -> RustSamplingRng: ...
    def next_u64(self) -> int: ...
    def uniform_float(self) -> float: ...
    def rand_below(self, bound: int) -> int: ...
    def randint(self, low: int, high: int) -> int: ...
    def choice_index(self, count: int) -> int | None: ...
    def weighted_index(self, weights: Iterable[float]) -> int | None: ...

class RustWeightedDistribution:
    """Rust 预编译离散加权分布累积表，支持 O(log n) 确定性采样。"""

    def __init__(self, weights: Iterable[float]) -> None: ...
    def __len__(self) -> int: ...
    @property
    def total_weight(self) -> float: ...
    def sample_index(self, rng: RustSamplingRng) -> int | None: ...
    def select_unit(self, u: float) -> int | None: ...

class RustSeasonalCalendar:
    """Rust 可配置 N 季月 × D 日季节历法运算引擎。"""

    def __init__(
        self,
        season_months: Iterable[int],
        days_per_season: int,
        anchor_year: int,
        anchor_month: int,
        anchor_day: int,
        anchor_weekday: int,
    ) -> None: ...
    def to_elapsed_parts(
        self,
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        second: int,
        microsecond: int,
    ) -> tuple[int, int, int]: ...
    def from_elapsed_parts(
        self, days: int, seconds: int, microseconds: int
    ) -> tuple[int, int, int, int, int, int, int]: ...
    def from_minutes(
        self, total_minutes: int
    ) -> tuple[int, int, int, int, int]: ...
    def to_minutes(
        self,
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        second: int,
        microsecond: int,
    ) -> int: ...
    def weekday(self, year: int, month: int, day: int) -> int: ...

def dijkstra_shortest_paths(
    graph: dict[str, dict[str, int]], start: str
) -> list[tuple[str, int | None, list[str], list[int]]]: ...
def backend_info() -> dict[str, str]: ...
