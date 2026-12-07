"""
Rust 日历与地图算法一致性单元测试（test_rust_calendar_map）
=======================================================
验证 erark_calendar（RustCyclicCalendar）与 erark_map（dijkstra_shortest_paths、
hierarchical_next_hop、collapse_location_transitions）在原生扩展与强制纯 Python
回退下的严格行为等价性，覆盖边界日期、溢出回退、最短路径并列平局与批量房间差量折叠。
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import random
from typing import Any
from unittest import mock

from immutables import Map

from Script.Core import dijkstra as dijkstra_mod
from Script.Design import game_time as gt_mod
from Script.Kernel import _native, map_routing as routing_mod
from Script.Modules.domains import room_set as room_set_mod
from tests.fast.base import FastTestCase


def _snapshot_paths(
    result: dict[str, dijkstra_mod.SortedPathData],
) -> list[tuple[str, float, list[str], list[int]]]:
    """将 dijkstra 返回表序列化为保序四元组列表，便于逐项比对。"""
    return [
        (key, data.distance, list(data.path), list(data.path_times))
        for key, data in result.items()
    ]


class RustCalendarMapParityTest(FastTestCase):
    """验证日历、最短路、层级路由与房间迁移差量的 Rust/Python 双向等价性。"""

    def _run_both_calendar(self, fn: Callable[[], Any]) -> tuple[Any, Any]:
        """分别在当前（Rust）与强制纯 Python 模式下执行日历回调。"""
        current_val = fn()
        with mock.patch.object(gt_mod, "_CALENDAR", None):
            py_val = fn()
        return current_val, py_val

    def test_calendar_season_play_time_and_weekday_parity(self) -> None:
        """季月归并、游戏时长互转、跨季星期连续性与超界错误在两种后端完全一致。"""
        for month in (-5, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 99):
            cur, py = self._run_both_calendar(
                lambda m=month: gt_mod.get_season_month(m)
            )
            self.assertEqual(cur, py)

        samples = [
            datetime.datetime(1, 3, 1, 0, 0, 0, 0),
            datetime.datetime(2018, 12, 30, 23, 59, 59, 999_999),
            datetime.datetime(2019, 3, 1, 0, 0, 0, 0),
            datetime.datetime(2019, 3, 30, 12, 34, 56, 789_012),
            datetime.datetime(2019, 3, 31, 8, 15, 0, 0),
            datetime.datetime(2019, 4, 15, 9, 30, 0, 0),
            datetime.datetime(2019, 6, 1, 0, 0, 0, 0),
            datetime.datetime(2019, 12, 31, 23, 59, 59, 0),
            datetime.datetime(9999, 12, 30, 23, 59, 59, 999_999),
        ]
        for dt in samples:
            cur_td, py_td = self._run_both_calendar(
                lambda d=dt: gt_mod.get_play_time(d)
            )
            self.assertEqual(cur_td, py_td)
            cur_gt, py_gt = self._run_both_calendar(
                lambda td=cur_td: gt_mod.GameTime.from_play_time(td)
            )
            self.assertEqual(cur_gt, py_gt)
            self.assertIsInstance(cur_gt, gt_mod.GameTime)
            gt_day = gt_mod.GameTime(dt.year, dt.month, dt.day)
            cur_wd, py_wd = self._run_both_calendar(
                lambda g=gt_day: g.weekday()
            )
            self.assertEqual(cur_wd, py_wd)

        self.assertEqual(gt_mod.GameTime(2019, 3, 30).weekday(), 5)
        self.assertEqual(gt_mod.GameTime(2019, 6, 1).weekday(), 6)
        self.assertEqual(gt_mod.GameTime(2019, 6, 2).weekday(), 0)

        for bad_td in (
            datetime.timedelta(days=-1),
            datetime.timedelta(days=0),
            datetime.timedelta(days=10000 * gt_mod.YEAR_DAY),
        ):
            with self.assertRaises(ValueError):
                gt_mod.GameTime.from_play_time(bad_td)
            with (
                mock.patch.object(gt_mod, "_CALENDAR", None),
                self.assertRaises(ValueError),
            ):
                gt_mod.GameTime.from_play_time(bad_td)

    def test_calendar_minutes_at_day_and_next_midnight_parity(self) -> None:
        """minutes、at、day 与 next_midnight 覆盖子分钟截断、负值、超界与大整数回退。"""
        dt_samples = [
            datetime.datetime(2019, 3, 1, 0, 0, 0, 0),
            datetime.datetime(2019, 3, 1, 0, 0, 59, 999_999),
            datetime.datetime(2019, 3, 1, 8, 45, 30, 500_000),
            datetime.datetime(2019, 5, 10, 12, 0, 0, 0),
            datetime.datetime(9999, 12, 30, 23, 59, 59, 999_999),
        ]
        for dt in dt_samples:
            cur_m, py_m = self._run_both_calendar(
                lambda d=dt: gt_mod.minutes(d)
            )
            self.assertEqual(cur_m, py_m)
            cur_at, py_at = self._run_both_calendar(
                lambda m=cur_m: gt_mod.at(m)
            )
            self.assertEqual(cur_at, py_at)

        self.assertEqual(
            gt_mod.minutes(datetime.datetime(2019, 3, 1, 0, 0, 59, 999_999)),
            gt_mod.minutes(datetime.datetime(2019, 3, 1, 0, 0, 0, 0)),
        )

        minute_cases = [
            -(10**25),
            -1441,
            -1440,
            -1,
            0,
            1,
            1439,
            1440,
            1441,
            242280 * 1440 + 510,
            10**25,
        ]
        for m in minute_cases:
            cur_d, py_d = self._run_both_calendar(lambda v=m: gt_mod.day(v))
            self.assertEqual(cur_d, py_d)
            cur_nm, py_nm = self._run_both_calendar(
                lambda v=m: gt_mod.next_midnight(v)
            )
            self.assertEqual(cur_nm, py_nm)

        for bad_min, exc_type in (
            (0, ValueError),
            (-1, ValueError),
            (10000 * gt_mod.YEAR_DAY * 1440, ValueError),
            (10**18, OverflowError),
        ):
            with self.assertRaises(exc_type):
                gt_mod.at(bad_min)
            with (
                mock.patch.object(gt_mod, "_CALENDAR", None),
                self.assertRaises(exc_type),
            ):
                gt_mod.at(bad_min)

    def test_rust_calendar_validation_and_custom_schedule(self) -> None:
        """原生 RustCyclicCalendar 校验非法构造参数并支持自定义季月周期。"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        for args in (
            ([], 30, 2019, 3, 1, 4),
            ([0, 6], 30, 2019, 6, 1, 0),
            ([6, 3], 30, 2019, 3, 1, 0),
            ([3, 6, 9, 12], 0, 2019, 3, 1, 0),
            ([3, 6, 9, 12], 30, 2019, 3, 1, 7),
        ):
            with self.assertRaises(ValueError):
                mod.RustCyclicCalendar(*args)
        custom = mod.RustCyclicCalendar([2, 8], 15, 100, 2, 1, 2)
        self.assertEqual(custom.season_month(1), 2)
        self.assertEqual(custom.season_month(5), 8)
        self.assertEqual(custom.weekday_from_parts(100, 8, 1), (2 + 15) % 7)

    def test_dijkstra_exact_parity_tie_breaking_and_fallbacks(self) -> None:
        """Dijkstra 在常规图、平局字典序、零权环、不可达、缺键与非常规权重下双向一致。"""
        graphs: list[tuple[dict[str, dict[str, int]], str]] = [
            (
                {
                    "A": {"B": 3, "C": 10},
                    "B": {"C": 4, "D": 12},
                    "C": {"D": 2},
                    "D": {},
                    "Z": {},
                },
                "A",
            ),
            (
                {
                    "S": {"N2": 5, "N1": 5},
                    "N2": {"T": 5},
                    "N1": {"T": 5},
                    "T": {},
                },
                "S",
            ),
            (
                {
                    "U": {"V": 0},
                    "V": {"U": 0, "W": 2},
                    "W": {},
                },
                "U",
            ),
        ]
        for graph, start in graphs:
            cur = _snapshot_paths(dijkstra_mod.dijkstra(graph, start))
            with mock.patch.object(dijkstra_mod, "_rust", None):
                py = _snapshot_paths(dijkstra_mod.dijkstra(graph, start))
            self.assertEqual(cur, py)

        self.assertEqual(
            dijkstra_mod.dijkstra(graphs[0][0], "A")["D"].path_times,
            [0, 2, 4, 3],
        )
        self.assertEqual(
            dijkstra_mod.dijkstra(graphs[1][0], "S")["T"].path,
            ["S", "N1", "T"],
        )

        rng = random.Random(202604)
        nodes = [f"N{i}" for i in range(12)]
        rand_graph: dict[str, dict[str, int]] = {}
        for u in nodes:
            edges: dict[str, int] = {}
            for v in nodes:
                if u != v and rng.random() < 0.35:
                    edges[v] = rng.randint(0, 15)
            rand_graph[u] = edges
        for start in nodes[:4]:
            cur = _snapshot_paths(dijkstra_mod.dijkstra(rand_graph, start))
            with mock.patch.object(dijkstra_mod, "_rust", None):
                py = _snapshot_paths(dijkstra_mod.dijkstra(rand_graph, start))
            self.assertEqual(cur, py)

        for bad_graph, bad_start in (
            ({"A": {}}, "MISSING"),
            ({"A": {"MISSING": 1}}, "A"),
        ):
            with self.assertRaises(KeyError):
                dijkstra_mod.dijkstra(bad_graph, bad_start)
            with (
                mock.patch.object(dijkstra_mod, "_rust", None),
                self.assertRaises(KeyError),
            ):
                dijkstra_mod.dijkstra(bad_graph, bad_start)

        fallback_graphs: list[dict[str, Any]] = [
            {"A": {"B": 1.5}, "B": {"C": 2.25}, "C": {}},
            {"A": {"B": -1}, "B": {"C": 5}, "C": {}},
            {"A": {"B": 1 << 62}, "B": {"C": 1 << 62}, "C": {}},
            {"A": {"B": 1 << 70}, "B": {}},
        ]
        for fg in fallback_graphs:
            cur = _snapshot_paths(dijkstra_mod.dijkstra(fg, "A"))
            with mock.patch.object(dijkstra_mod, "_rust", None):
                py = _snapshot_paths(dijkstra_mod.dijkstra(fg, "A"))
            self.assertEqual(cur, py)

    def test_hierarchical_next_hop_parity_and_convergence(self) -> None:
        """层级路径路由在同节点、兄弟、祖先、后代、跨子树与自定义分隔符下双向等价。"""
        cases = [
            ("A/B/C", "A/B/C", "/"),
            ("A/B/C", "A/B/D", "/"),
            ("A/B", "A/B/D/E", "/"),
            ("A/B/C", "A", "/"),
            ("A/B", "X/Y", "/"),
            ("A", "X/Y", "/"),
            ("", "X/Y", "/"),
            ("A/B", "", "/"),
            ("", "", "/"),
            ("A\\B\\C", "A\\D\\E", "\\"),
        ]
        for src, dst, sep in cases:
            cur = routing_mod.hierarchical_next_hop(src, dst, sep)
            with mock.patch.object(routing_mod, "_rust", None):
                py = routing_mod.hierarchical_next_hop(src, dst, sep)
            self.assertEqual(cur, py)

        pos = "A/B/C"
        target = "X/Y"
        first_hop, up, down = routing_mod.hierarchical_next_hop(pos, target)
        total_dist = up + down
        hops = 0
        while True:
            nxt, _, _ = routing_mod.hierarchical_next_hop(pos, target)
            if nxt is None:
                break
            pos = nxt
            hops += 1
            self.assertLessEqual(hops, total_dist)
        self.assertEqual(first_hop, "A/B")
        self.assertEqual(pos, target)
        self.assertEqual(hops, total_dist)

        with self.assertRaises(ValueError):
            routing_mod.hierarchical_next_hop("A/B", "A/C", "")
        with (
            mock.patch.object(routing_mod, "_rust", None),
            self.assertRaises(ValueError),
        ):
            routing_mod.hierarchical_next_hop("A/B", "A/C", "")

    def test_apply_room_delta_parity_and_noop_identity(self) -> None:
        """批量房间迁移差量在自保底、同批覆盖、往返空操作与生成器输入下与纯 Python 一致。"""
        room_a: room_set_mod.RoomSet = Map({"1": 1, "2": 2})
        room_b: room_set_mod.RoomSet = Map({"3": 3})
        base_map: room_set_mod.RoomMap = Map({"A": room_a, "B": room_b})

        batches: list[list[tuple[int, str | None, str | None]]] = [
            [(1, "A", "B")],
            [(1, "A", "A")],
            [(9, "A", "A")],
            [(9, "C", "C")],
            [(1, "A", "B"), (1, "B", "A")],
            [(1, "A", "B"), (1, "B", "C")],
            [(2, "A", None), (2, None, "A")],
            [(4, None, "D"), (4, "D", None)],
            [(5, None, None), (3, "B", None), (6, None, "C")],
        ]
        for batch in batches:
            cur = room_set_mod.apply_room_delta(base_map, (t for t in batch))
            with mock.patch.object(room_set_mod, "_rust", None):
                py = room_set_mod.apply_room_delta(base_map, (t for t in batch))
            self.assertEqual(cur, py)
            for room, occ in cur.items():
                self.assertEqual(
                    room_set_mod.sorted_room_set(occ),
                    room_set_mod.sorted_room_set(py[room]),
                )

        self.assertEqual(
            room_set_mod.apply_room_delta(base_map, [(1, "A", "A")]), {}
        )
        self.assertEqual(
            room_set_mod.apply_room_delta(
                base_map, [(1, "A", "B"), (1, "B", "A")]
            ),
            {},
        )
        added_self = room_set_mod.apply_room_delta(base_map, [(9, "A", "A")])
        self.assertEqual(
            room_set_mod.sorted_room_set(added_self["A"]), (1, 2, 9)
        )
