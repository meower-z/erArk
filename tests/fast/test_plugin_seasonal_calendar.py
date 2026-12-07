"""
季月历法插件（plugins.seasonal_calendar）独立性与 Rust/Python 等价性测试
========================================================================
验证 plugins/seasonal_calendar/ 完全零导入 datetime，覆盖 SeasonalDate、
SeasonalDuration 归一化与运算、SeasonalCalendar 双后端一致性及 game_time 桥接等价性。
"""

from __future__ import annotations

import ast
import datetime
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Design import game_time
from Script.Kernel import _native
from plugins.seasonal_calendar import (
    SeasonalCalendar,
    SeasonalDate,
    SeasonalDuration,
)
from plugins.seasonal_calendar import _calendar as cal_mod
from tests.fast.base import FastTestCase


def _run_game_time_suite() -> dict[str, Any]:
    """在当前后端下采集覆盖换季、跳月、31 日与星期的 game_time 运算结果。"""
    samples = (
        datetime.datetime(2019, 3, 1, 0, 0, 0, 0),
        datetime.datetime(2019, 3, 30, 23, 59, 59, 999_999),
        datetime.datetime(2019, 3, 31, 14, 25, 0, 0),
        datetime.datetime(2019, 4, 15, 8, 30, 0, 0),
        datetime.datetime(2019, 6, 1, 0, 0, 0, 0),
        datetime.datetime(2019, 12, 30, 12, 0, 0, 0),
        datetime.datetime(2019, 12, 31, 12, 0, 0, 0),
        datetime.datetime(2020, 1, 10, 6, 0, 0, 0),
        datetime.datetime(2020, 3, 1, 0, 0, 0, 0),
    )
    play_times = [game_time.get_play_time(dt) for dt in samples]
    round_trips = [game_time.GameTime.from_play_time(td) for td in play_times]
    weekdays = [gt.weekday() for gt in round_trips]
    mins = [game_time.minutes(dt) for dt in samples]
    at_vals = [game_time.at(m) for m in mins]
    start = game_time.GameTime(2019, 3, 30, 23, 30)
    added = start + datetime.timedelta(minutes=45)
    subbed = added - datetime.timedelta(minutes=45)
    diff = added - start
    return {
        "play_times": play_times,
        "round_trips": round_trips,
        "weekdays": weekdays,
        "mins": mins,
        "at_vals": at_vals,
        "added": added,
        "subbed": subbed,
        "diff": diff,
    }


class SeasonalCalendarPluginTest(FastTestCase):
    """验证 plugins.seasonal_calendar 脱离 datetime、值类型运算及双后端一致性。"""

    def test_plugin_has_zero_datetime_imports(self) -> None:
        """硬性不变量：plugins/seasonal_calendar/ 下任何源码均不得导入 datetime。"""
        plugin_dir = Path(cal_mod.__file__).resolve().parent
        py_files = sorted(plugin_dir.rglob("*.py"))
        self.assertTrue(py_files)
        for path in py_files:
            tree = ast.parse(
                path.read_text(encoding="utf-8"), filename=str(path)
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name.split(".")[0],
                            "datetime",
                            f"forbidden datetime import in {path}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotEqual(
                        node.module.split(".")[0],
                        "datetime",
                        f"forbidden datetime import in {path}",
                    )

    def test_seasonal_date_and_duration_value_semantics(self) -> None:
        """验证 SeasonalDate 与 SeasonalDuration 归一化、负值截断与算术运算符。"""
        d1 = SeasonalDate(2019, 3, 1)
        self.assertEqual(d1.as_tuple(), (2019, 3, 1, 0, 0, 0, 0))
        self.assertLess(d1, SeasonalDate(2019, 3, 1, 0, 1))

        dur = SeasonalDuration.normalized(
            days=1, seconds=90_000, microseconds=-1
        )
        self.assertEqual(dur, SeasonalDuration(2, 3_599, 999_999))
        self.assertEqual(
            dur.total_microseconds(), (2 * 86_400 + 3_599) * 1_000_000 + 999_999
        )
        self.assertEqual(dur.total_minutes(), 2 * 1_440 + 59)

        neg_small = SeasonalDuration(days=0, seconds=-59, microseconds=-999_999)
        self.assertEqual(neg_small, SeasonalDuration(-1, 86_340, 1))
        self.assertEqual(neg_small.total_minutes(), 0)
        self.assertEqual(
            SeasonalDuration.from_minutes(-90), SeasonalDuration(-1, 81_000, 0)
        )
        self.assertEqual(
            SeasonalDuration.from_minutes(-90).total_minutes(), -90
        )

        a = SeasonalDuration.from_minutes(45)
        b = SeasonalDuration.from_minutes(30)
        self.assertEqual(a + b, SeasonalDuration.from_minutes(75))
        self.assertEqual(b - a, SeasonalDuration.from_minutes(-15))
        self.assertEqual(-a, SeasonalDuration.from_minutes(-45))
        self.assertEqual(a + (-a), SeasonalDuration())

    def test_calendar_validation_custom_config_and_parity(self) -> None:
        """验证自定义历法、构造校验、规整、负分钟还原及 Rust/Python 一致性。"""
        anchor = SeasonalDate(2019, 3, 1)
        for bad_args in (
            ((), 30, anchor, 4),
            ((3, 3), 30, anchor, 4),
            ((0, 6), 30, anchor, 4),
            ((3, 13), 30, anchor, 4),
            ((3, 6), 0, anchor, 4),
            ((3, 6), 256, anchor, 4),
            ((3, 6), 30, anchor, 7),
        ):
            with self.assertRaises(ValueError):
                SeasonalCalendar(*bad_args)

        custom_anchor = SeasonalDate(100, 2, 1)
        cal_active = SeasonalCalendar((2, 8), 15, custom_anchor, 0)
        with mock.patch.object(cal_mod, "_rust", None):
            cal_py = SeasonalCalendar((2, 8), 15, custom_anchor, 0)
        self.assertIsNone(cal_py._native)
        self.assertEqual(cal_active.season_months, (2, 8))
        self.assertEqual(cal_active.days_per_season, 15)
        self.assertEqual(cal_active.year_days, 30)
        self.assertEqual(cal_active.anchor_date, custom_anchor)
        self.assertEqual(cal_active.anchor_weekday, 0)

        for sd in (
            SeasonalDate(100, 2, 1, 0, 0),
            SeasonalDate(100, 2, 15, 23, 59, 59, 999_999),
            SeasonalDate(100, 5, 10, 12, 0),
            SeasonalDate(100, 8, 1, 6, 30),
            SeasonalDate(100, 8, 20, 9, 0),
            SeasonalDate(100, 12, 1, 0, 0),
        ):
            e_r = cal_active.to_elapsed(sd)
            e_p = cal_py.to_elapsed(sd)
            self.assertEqual(e_r, e_p)
            self.assertEqual(
                cal_active.from_elapsed(e_r), cal_py.from_elapsed(e_p)
            )
            self.assertEqual(cal_active.normalize(sd), cal_py.normalize(sd))
            self.assertEqual(cal_active.weekday(sd), cal_py.weekday(sd))
            m_r = cal_active.to_minutes(sd)
            self.assertEqual(m_r, cal_py.to_minutes(sd))
            self.assertEqual(
                cal_active.from_minutes(m_r), cal_py.from_minutes(m_r)
            )

        self.assertEqual(
            cal_active.from_minutes(-100), cal_py.from_minutes(-100)
        )
        self.assertEqual(
            cal_active.from_minutes(-100), SeasonalDate(-1, 8, 15, 22, 20)
        )
        huge_days = SeasonalDuration(days=1 << 62)
        self.assertEqual(
            cal_active.from_elapsed(huge_days), cal_py.from_elapsed(huge_days)
        )
        self.assertEqual(
            cal_active.from_minutes(1 << 62), cal_py.from_minutes(1 << 62)
        )

    def test_rust_seasonal_calendar_overflow_and_bounds(self) -> None:
        """验证原生 RustSeasonalCalendar 对非法每季天数与溢出输入的保护。"""
        native = _native.load_native()
        if native is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        raw_cal = native.RustSeasonalCalendar((3, 6, 9, 12), 30, 2019, 3, 1, 4)
        with self.assertRaises(ValueError):
            native.RustSeasonalCalendar((3, 6), 256, 2019, 3, 1, 4)
        with self.assertRaises(OverflowError):
            raw_cal.from_elapsed_parts((1 << 62), 0, 0)
        with self.assertRaises(OverflowError):
            raw_cal.from_minutes((1 << 62))

    def test_game_time_bridge_rust_and_fallback_parity(self) -> None:
        """验证 Script.Design.game_time 在原生与纯 Python 回退下完全等价。"""
        active = _run_game_time_suite()
        fallback_cal = SeasonalCalendar(
            game_time.SEASON_MONTH_LIST,
            game_time.SEASON_DAY,
            SeasonalDate(
                game_time.CALENDAR_ANCHOR.year,
                game_time.CALENDAR_ANCHOR.month,
                game_time.CALENDAR_ANCHOR.day,
            ),
            game_time.CALENDAR_ANCHOR.weekday(),
        )
        fallback_cal._native = None
        with mock.patch.object(game_time, "_CALENDAR", fallback_cal):
            fallback = _run_game_time_suite()
        self.assertEqual(active, fallback)
        self.assertEqual(active["added"], game_time.GameTime(2019, 6, 1, 0, 15))
        self.assertEqual(
            active["subbed"], game_time.GameTime(2019, 3, 30, 23, 30)
        )
        self.assertEqual(active["diff"], datetime.timedelta(minutes=45))
        self.assertEqual(active["weekdays"][0], 4)
        with self.assertRaises(ValueError):
            game_time.at(-100)
