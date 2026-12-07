"""
通用周期日历内核门面（calendar）：
提供可配置 N 季 × D 日周期日历与绝对天数/分钟的纯数学换算，
原生扩展可用时委托给 Rust erark_calendar，缺失时自动回退至等价纯 Python 实现。
"""

from __future__ import annotations

import datetime
from typing import Any

from Script.Kernel._native import load_native

_rust = load_native()
_MIN_TD_MINUTES = -999_999_999 * 24 * 60
_MAX_TD_MINUTES = 999_999_999 * 24 * 60 + 24 * 60 - 1


class CyclicCalendar:
    """领域无关的可配置 N 季 × D 日周期日历换算器。"""

    __slots__ = (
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
        anchor_year: int,
        anchor_month: int,
        anchor_day: int,
        anchor_weekday: int,
    ) -> None:
        """按季月列表、每季天数与基准锚点初始化周期日历。"""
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
        self._season_months = season_months
        self._days_per_season = days_per_season
        self._year_days = len(season_months) * days_per_season
        self._anchor_weekday = anchor_weekday
        self._native: Any = (
            None
            if _rust is None
            else _rust.RustCyclicCalendar(
                season_months,
                days_per_season,
                anchor_year,
                anchor_month,
                anchor_day,
                anchor_weekday,
            )
        )
        self._anchor_day_index = self._to_play_parts_py(
            anchor_year, anchor_month, anchor_day, 0, 0, 0, 0
        )[0]

    def _to_play_parts_py(
        self,
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        second: int,
        microsecond: int,
    ) -> tuple[int, int, int]:
        """纯 Python 路径计算绝对时长三元组 (days, seconds, microseconds)。"""
        season_idx = next(
            (i for i, m in enumerate(self._season_months) if m >= month),
            None,
        )
        if season_idx is None:
            return ((year + 1) * self._year_days, 0, 0)
        day_index = year * self._year_days + season_idx * self._days_per_season
        if self._season_months[season_idx] != month:
            return (day_index, 0, 0)
        if day > self._days_per_season:
            return (day_index + self._days_per_season, 0, 0)
        td = datetime.timedelta(
            days=day_index + day - 1,
            hours=hour,
            minutes=minute,
            seconds=second,
            microseconds=microsecond,
        )
        return (td.days, td.seconds, td.microseconds)

    def to_play_time(self, date: datetime.datetime) -> datetime.timedelta:
        """将任意日期时间换算为周期日历绝对时长。"""
        if self._native is not None:
            days, seconds, microseconds = self._native.to_play_parts(
                date.year,
                date.month,
                date.day,
                date.hour,
                date.minute,
                date.second,
                date.microsecond,
            )
            return datetime.timedelta(
                days=days, seconds=seconds, microseconds=microseconds
            )
        days, seconds, microseconds = self._to_play_parts_py(
            date.year,
            date.month,
            date.day,
            date.hour,
            date.minute,
            date.second,
            date.microsecond,
        )
        return datetime.timedelta(
            days=days, seconds=seconds, microseconds=microseconds
        )

    def from_play_time(
        self, play_time: datetime.timedelta
    ) -> tuple[int, int, int, int, int, int, int]:
        """由绝对时长还原周期日历日期时间七元组。"""
        if self._native is not None:
            return self._native.from_play_parts(
                play_time.days, play_time.seconds, play_time.microseconds
            )
        year, day_index = divmod(play_time.days, self._year_days)
        season_index, day_index = divmod(day_index, self._days_per_season)
        hour, second = divmod(play_time.seconds, 3600)
        return (
            year,
            self._season_months[season_index],
            day_index + 1,
            hour,
            second // 60,
            second % 60,
            play_time.microseconds,
        )

    def weekday(self, date: datetime.datetime) -> int:
        """按周期日历连续推算星期（0 为周一，6 为周日）。"""
        if self._native is not None:
            return int(
                self._native.weekday_from_parts(date.year, date.month, date.day)
            )
        days = self._to_play_parts_py(
            date.year, date.month, date.day, 0, 0, 0, 0
        )[0]
        return (days - self._anchor_day_index + self._anchor_weekday) % 7

    def to_minutes(self, date: datetime.datetime) -> int:
        """将日期时间换算为向零截断的整分钟数。"""
        if self._native is not None:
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
        td = self.to_play_time(date)
        one_min = datetime.timedelta(minutes=1)
        return td // one_min if td.days >= 0 else -((-td) // one_min)

    def minutes_to_date(
        self, total_minutes: int
    ) -> tuple[int, int, int, int, int]:
        """将绝对分钟数换算为五元组 (year, month, day, hour, minute)。"""
        if (
            self._native is not None
            and isinstance(total_minutes, int)
            and not isinstance(total_minutes, bool)
            and _MIN_TD_MINUTES <= total_minutes <= _MAX_TD_MINUTES
        ):
            return self._native.minutes_to_date(total_minutes)
        parts = self.from_play_time(datetime.timedelta(minutes=total_minutes))
        return (parts[0], parts[1], parts[2], parts[3], parts[4])
