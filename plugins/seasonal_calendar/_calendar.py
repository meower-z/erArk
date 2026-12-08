"""
季月历法模型与独立日期/时长值类型（_calendar）：
提供可配置一年 N 个季月 × 每季固定 D 天的季节历法运算，逻辑与接口完全脱离标准库日期模块，
原生扩展可用时委托给 Rust seasonal_calendar 引擎，缺失时回退至等价纯 Python 实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from Script.Kernel._native import load_native

_rust = load_native()
_SECONDS_PER_DAY = 86_400
_MINUTES_PER_DAY = 1_440
_MICROSECONDS_PER_SECOND = 1_000_000
_MICROSECONDS_PER_MINUTE = 60_000_000
_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_U32_MAX = (1 << 32) - 1


@dataclass(frozen=True, slots=True, order=True)
class SeasonalDate:
    """季月历法独立不可变日期时间值对象，支持按时间分量字典序比较。"""

    year: int
    month: int
    day: int
    hour: int = 0
    minute: int = 0
    second: int = 0
    microsecond: int = 0

    def as_tuple(self) -> tuple[int, int, int, int, int, int, int]:
        """以七元组 (year, month, day, hour, minute, second, microsecond) 返回各分量。"""
        return (
            self.year,
            self.month,
            self.day,
            self.hour,
            self.minute,
            self.second,
            self.microsecond,
        )


@dataclass(frozen=True, slots=True, order=True)
class SeasonalDuration:
    """季月历法独立不可变归一化时长值对象，保证 0 <= seconds < 86400 且 0 <= microseconds < 1_000_000。"""

    days: int = 0
    seconds: int = 0
    microseconds: int = 0

    def __post_init__(self) -> None:
        """按欧几里得除法归一化微秒、秒与天分量。"""
        extra_sec, norm_us = divmod(self.microseconds, _MICROSECONDS_PER_SECOND)
        extra_days, norm_sec = divmod(
            self.seconds + extra_sec, _SECONDS_PER_DAY
        )
        norm_days = self.days + extra_days
        object.__setattr__(self, "days", norm_days)
        object.__setattr__(self, "seconds", norm_sec)
        object.__setattr__(self, "microseconds", norm_us)

    @classmethod
    def normalized(
        cls, days: int = 0, seconds: int = 0, microseconds: int = 0
    ) -> SeasonalDuration:
        """由任意整数分量构造归一化后的时长值对象。"""
        return cls(days=days, seconds=seconds, microseconds=microseconds)

    @classmethod
    def from_minutes(cls, minutes: int) -> SeasonalDuration:
        """由整数分钟数构造归一化时长值对象。"""
        days, rem_min = divmod(minutes, _MINUTES_PER_DAY)
        return cls(days=days, seconds=rem_min * 60, microseconds=0)

    def total_microseconds(self) -> int:
        """返回时长对应的精确有符号总微秒数。"""
        return (
            self.days * _SECONDS_PER_DAY + self.seconds
        ) * _MICROSECONDS_PER_SECOND + self.microseconds

    def total_minutes(self) -> int:
        """返回向零截断的有符号总整分钟数。"""
        total_us = self.total_microseconds()
        if total_us >= 0:
            return total_us // _MICROSECONDS_PER_MINUTE
        return -((-total_us) // _MICROSECONDS_PER_MINUTE)

    def __add__(self, other: object) -> SeasonalDuration:
        """两段时长相加并返回归一化结果。"""
        if isinstance(other, SeasonalDuration):
            return SeasonalDuration(
                self.days + other.days,
                self.seconds + other.seconds,
                self.microseconds + other.microseconds,
            )
        return NotImplemented

    def __sub__(self, other: object) -> SeasonalDuration:
        """两段时长相减并返回归一化结果。"""
        if isinstance(other, SeasonalDuration):
            return SeasonalDuration(
                self.days - other.days,
                self.seconds - other.seconds,
                self.microseconds - other.microseconds,
            )
        return NotImplemented

    def __neg__(self) -> SeasonalDuration:
        """返回相反方向的归一化时长。"""
        return SeasonalDuration(-self.days, -self.seconds, -self.microseconds)


def _fits_native_date(date: SeasonalDate) -> bool:
    """判断日期分量是否落在 Rust 原生接口的固定宽度整数范围内。"""
    return (
        _I32_MIN <= date.year <= _I32_MAX
        and 0 <= date.month <= 255
        and 0 <= date.day <= 255
        and 0 <= date.hour <= 255
        and 0 <= date.minute <= 255
        and 0 <= date.second <= 255
        and 0 <= date.microsecond <= _U32_MAX
    )


class SeasonalCalendar:
    """可配置 N 季月 × D 日的季节历法运算引擎。"""

    __slots__ = (
        "_anchor_date",
        "_anchor_day_index",
        "_anchor_weekday",
        "_days_per_season",
        "_native",
        "_season_months",
        "_year_days",
    )

    def __init__(
        self,
        season_months: tuple[int, ...],
        days_per_season: int,
        anchor_date: SeasonalDate,
        anchor_weekday: int,
    ) -> None:
        """按季月序列、每季天数、基准锚点日期与锚点星期初始化季节历法。"""
        if not season_months:
            raise ValueError("season_months must not be empty")
        if any(
            not (1 <= m <= 12) or (i > 0 and m <= season_months[i - 1])
            for i, m in enumerate(season_months)
        ):
            raise ValueError(
                "season_months must be strictly increasing within 1..=12"
            )
        if not (1 <= days_per_season <= 255):
            raise ValueError("days_per_season must be within 1..=255")
        if not (0 <= anchor_weekday < 7):
            raise ValueError("anchor_weekday must be within 0..=6")
        self._season_months = tuple(season_months)
        self._days_per_season = days_per_season
        self._year_days = len(self._season_months) * days_per_season
        self._anchor_date = anchor_date
        self._anchor_weekday = anchor_weekday
        self._native: Any = (
            None
            if _rust is None or not _fits_native_date(anchor_date)
            else _rust.RustSeasonalCalendar(
                self._season_months,
                days_per_season,
                anchor_date.year,
                anchor_date.month,
                anchor_date.day,
                anchor_weekday,
            )
        )
        self._anchor_day_index = self._to_elapsed_py(
            SeasonalDate(anchor_date.year, anchor_date.month, anchor_date.day)
        ).days

    @property
    def season_months(self) -> tuple[int, ...]:
        """返回一年中有效季月编号的严格递增元组。"""
        return self._season_months

    @property
    def days_per_season(self) -> int:
        """返回每个季月包含的固定天数。"""
        return self._days_per_season

    @property
    def year_days(self) -> int:
        """返回一整个历法年的总天数。"""
        return self._year_days

    @property
    def anchor_date(self) -> SeasonalDate:
        """返回星期对齐基准锚点日期。"""
        return self._anchor_date

    @property
    def anchor_weekday(self) -> int:
        """返回基准锚点日期对应的星期（0 为周一，6 为周日）。"""
        return self._anchor_weekday

    def _to_elapsed_py(self, date: SeasonalDate) -> SeasonalDuration:
        """纯 Python 路径将日期换算为历法绝对时长。"""
        season_idx = next(
            (i for i, m in enumerate(self._season_months) if m >= date.month),
            None,
        )
        if season_idx is None:
            return SeasonalDuration(days=(date.year + 1) * self._year_days)
        day_index = (
            date.year * self._year_days + season_idx * self._days_per_season
        )
        if self._season_months[season_idx] != date.month:
            return SeasonalDuration(days=day_index)
        if date.day > self._days_per_season:
            return SeasonalDuration(days=day_index + self._days_per_season)
        seconds = date.hour * 3_600 + date.minute * 60 + date.second
        return SeasonalDuration(
            days=day_index + date.day - 1,
            seconds=seconds,
            microseconds=date.microsecond,
        )

    def to_elapsed(self, date: SeasonalDate) -> SeasonalDuration:
        """将任意日期换算为季月历法上的绝对时长（非季月或超季日数顺延至下一季首日零时）。"""
        if self._native is not None and _fits_native_date(date):
            try:
                days, seconds, microseconds = self._native.to_elapsed_parts(
                    date.year,
                    date.month,
                    date.day,
                    date.hour,
                    date.minute,
                    date.second,
                    date.microsecond,
                )
                return SeasonalDuration(days, seconds, microseconds)
            except OverflowError:
                pass
        return self._to_elapsed_py(date)

    def from_elapsed(self, elapsed: SeasonalDuration) -> SeasonalDate:
        """由季月历法绝对时长还原规整后的季月日期。"""
        if self._native is not None and _I64_MIN <= elapsed.days <= _I64_MAX:
            try:
                return SeasonalDate(
                    *self._native.from_elapsed_parts(
                        elapsed.days, elapsed.seconds, elapsed.microseconds
                    )
                )
            except OverflowError:
                pass
        year, day_index = divmod(elapsed.days, self._year_days)
        season_index, day_offset = divmod(day_index, self._days_per_season)
        hour, rem_sec = divmod(elapsed.seconds, 3_600)
        return SeasonalDate(
            year,
            self._season_months[season_index],
            day_offset + 1,
            hour,
            rem_sec // 60,
            rem_sec % 60,
            elapsed.microseconds,
        )

    def to_minutes(self, date: SeasonalDate) -> int:
        """将日期换算为向零截断的整分钟数。"""
        if self._native is not None and _fits_native_date(date):
            try:
                return int(
                    self._native.to_minutes(
                        date.year,
                        date.month,
                        date.day,
                        date.hour,
                        date.minute,
                        date.second,
                        date.microsecond,
                    )
                )
            except OverflowError:
                pass
        return self._to_elapsed_py(date).total_minutes()

    def from_minutes(self, total_minutes: int) -> SeasonalDate:
        """将绝对整数分钟数还原为季月日期（秒与微秒归零）。"""
        if (
            self._native is not None
            and isinstance(total_minutes, int)
            and not isinstance(total_minutes, bool)
            and _I64_MIN <= total_minutes <= _I64_MAX
        ):
            try:
                return SeasonalDate(*self._native.from_minutes(total_minutes))
            except OverflowError:
                pass
        return self.from_elapsed(SeasonalDuration.from_minutes(total_minutes))

    def weekday(self, date: SeasonalDate) -> int:
        """按季月历法连续推算星期（0 为周一，6 为周日）。"""
        if self._native is not None and _fits_native_date(date):
            try:
                return int(
                    self._native.weekday(date.year, date.month, date.day)
                )
            except OverflowError:
                pass
        days = self._to_elapsed_py(
            SeasonalDate(date.year, date.month, date.day)
        ).days
        return (days - self._anchor_day_index + self._anchor_weekday) % 7

    def normalize(self, date: SeasonalDate) -> SeasonalDate:
        """将任意日期规整为有效的季月历法日期。"""
        return self.from_elapsed(self.to_elapsed(date))
