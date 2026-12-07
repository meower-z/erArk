"""
Rust 周期日历与最短路径内圈插件等价性测试（test_rust_calendar_map）
===================================================================
验证 erark_calendar（CyclicCalendar / game_time）与 erark_map（dijkstra）
在 Rust 原生扩展与纯 Python 回退下的全量行为等价性及边界错误处理。
"""

from __future__ import annotations

import datetime
import math
from typing import Any
from unittest import mock

from Script.Core import dijkstra as dijkstra_mod
from Script.Design import game_time
from Script.Kernel import _native, calendar as calendar_mod
from Script.Kernel.calendar import CyclicCalendar
from tests.fast.base import FastTestCase


def _run_game_time_suite() -> dict[str, Any]:
    """在当前后端下采集一组覆盖换季、跳月、31 日与星期的日历运算结果。"""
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


def _snapshot_dijkstra(
    graph: dict[str, dict[str, Any]], start: str
) -> dict[str, tuple[str, float, list[str], list[int]]]:
    """将 dijkstra 返回的 SortedPathData 映射转为可比较的元组字典。"""
    raw = dijkstra_mod.dijkstra(graph, start)
    return {
        k: (v.node_id, v.distance, v.path, v.path_times) for k, v in raw.items()
    }


class RustCalendarMapParityTest(FastTestCase):
    """验证 erark_calendar 与 erark_map 的 Rust/Python 等价性与边界保护。"""

    def test_game_time_rust_and_python_fallback_parity(self) -> None:
        """验证 game_time 在原生与纯 Python 回退下的换算、加减与星期完全一致。"""
        active = _run_game_time_suite()
        fallback_cal = CyclicCalendar(
            game_time.SEASON_MONTH_LIST,
            game_time.SEASON_DAY,
            game_time.CALENDAR_ANCHOR.year,
            game_time.CALENDAR_ANCHOR.month,
            game_time.CALENDAR_ANCHOR.day,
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

    def test_cyclic_calendar_validation_custom_config_and_overflow(
        self,
    ) -> None:
        """验证自定义日历、days_per_season 上下界与极大输入溢出报错。"""
        for bad_args in (
            ((), 30, 2019, 3, 1, 4),
            ((3, 3), 30, 2019, 3, 1, 4),
            ((0, 6), 30, 2019, 3, 1, 4),
            ((3, 13), 30, 2019, 3, 1, 4),
            ((3, 6), 0, 2019, 3, 1, 4),
            ((3, 6), 256, 2019, 3, 1, 4),
            ((3, 6), 30, 2019, 3, 1, 7),
        ):
            with self.assertRaises(ValueError):
                CyclicCalendar(*bad_args)

        cal_active = CyclicCalendar((2, 8), 15, 100, 2, 1, 0)
        with mock.patch.object(calendar_mod, "_rust", None):
            cal_py = CyclicCalendar((2, 8), 15, 100, 2, 1, 0)
        self.assertIsNone(cal_py._native)

        for dt in (
            datetime.datetime(100, 2, 1, 0, 0),
            datetime.datetime(100, 2, 15, 23, 59, 59, 999_999),
            datetime.datetime(100, 5, 10, 12, 0),
            datetime.datetime(100, 8, 1, 6, 30),
        ):
            self.assertEqual(
                cal_active.to_play_time(dt), cal_py.to_play_time(dt)
            )
            self.assertEqual(cal_active.weekday(dt), cal_py.weekday(dt))
            self.assertEqual(cal_active.to_minutes(dt), cal_py.to_minutes(dt))

        with self.assertRaises(ValueError):
            game_time.at(-100)

        native = _native.load_native()
        if native is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        raw_cal = native.RustCyclicCalendar((3, 6, 9, 12), 30, 2019, 3, 1, 4)
        with self.assertRaises(ValueError):
            native.RustCyclicCalendar((3, 6), 256, 2019, 3, 1, 4)
        with self.assertRaises(OverflowError):
            raw_cal.from_play_parts((1 << 62), 0, 0)
        with self.assertRaises(OverflowError):
            raw_cal.minutes_to_date((1 << 62))

    def test_dijkstra_rust_and_python_fallback_parity(self) -> None:
        """验证 dijkstra 在可达、不可达、字典序打破平局、孤立悬空边与浮点回退下完全一致。"""
        graph: dict[str, dict[str, int]] = {
            "A": {"C": 5, "B": 5, "E": 10},
            "B": {"D": 1, "E": 3},
            "C": {"D": 1},
            "D": {"E": 1},
            "E": {},
            "Z_ISOLATED": {"GHOST_MISSING": 4},
        }
        active = _snapshot_dijkstra(graph, "A")
        with mock.patch.object(dijkstra_mod, "_rust", None):
            fallback = _snapshot_dijkstra(graph, "A")
        self.assertEqual(active, fallback)
        self.assertEqual(active["D"][1], 6)
        self.assertEqual(active["D"][2], ["A", "B", "D"])
        self.assertEqual(active["D"][3], [0, 1, 5])
        self.assertTrue(math.isinf(active["Z_ISOLATED"][1]))
        self.assertEqual(active["Z_ISOLATED"][2], ["Z_ISOLATED"])
        self.assertEqual(active["Z_ISOLATED"][3], [0])

        float_graph: dict[str, dict[str, Any]] = {
            "A": {"B": 1.5},
            "B": {"C": 2.5},
            "C": {},
        }
        float_active = _snapshot_dijkstra(float_graph, "A")
        with mock.patch.object(dijkstra_mod, "_rust", None):
            float_fallback = _snapshot_dijkstra(float_graph, "A")
        self.assertEqual(float_active, float_fallback)
        self.assertEqual(float_active["C"][1], 4.0)

        with self.assertRaises(KeyError):
            dijkstra_mod.dijkstra(graph, "MISSING_START")
        with self.assertRaises(KeyError):
            dijkstra_mod.dijkstra({"A": {"NOPE": 1}}, "A")
