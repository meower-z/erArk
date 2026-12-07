"""
图算法插件（plugins.graph）与 dijkstra 桥接一致性测试
===================================================
验证 plugins.graph.shortest_paths 与 ShortestPath 在 Rust 原生扩展与纯 Python 回退下的
完全等价性（可达/不可达、正向边权序列、字典序平局打破、非 dict 映射与浮点权重回退、
负权与缺节点报错），以及 Script.Core.dijkstra 兼容返回契约。
"""

from __future__ import annotations

from contextlib import nullcontext
import math
from types import MappingProxyType
from typing import Any
from unittest import mock

from Script.Core import dijkstra as dijkstra_mod
from plugins.graph import ShortestPath, shortest_paths
from plugins.graph import _shortest_path as graph_mod
from tests.fast.base import FastTestCase


def _snapshot_dijkstra(
    graph: dict[str, dict[str, Any]], start: str
) -> dict[str, tuple[str, float, list[str], list[int]]]:
    """将 dijkstra 返回的 SortedPathData 映射转为可比较的元组字典。"""
    raw = dijkstra_mod.dijkstra(graph, start)
    return {
        k: (v.node_id, v.distance, v.path, v.path_times) for k, v in raw.items()
    }


class GraphPluginTest(FastTestCase):
    """验证 plugins.graph 与 Script.Core.dijkstra 的 Rust/Python 等价性与边界保护。"""

    def test_shortest_paths_rust_and_python_parity(self) -> None:
        """验证可达、不可达、正向边权顺序、字典序平局打破与孤立悬空边在双后端完全一致。"""
        graph: dict[str, dict[str, int]] = {
            "A": {"C": 5, "B": 5, "E": 10},
            "B": {"D": 1, "E": 3},
            "C": {"D": 1},
            "D": {"E": 1},
            "E": {},
            "Z_ISOLATED": {"GHOST_MISSING": 4},
        }
        active = shortest_paths(graph, "A")
        with mock.patch.object(graph_mod, "_rust", None):
            fallback = shortest_paths(graph, "A")
        self.assertEqual(active, fallback)

        self.assertEqual(
            active["A"],
            ShortestPath(node_id="A", distance=0, path=("A",), edge_weights=()),
        )
        self.assertEqual(
            active["D"],
            ShortestPath(
                node_id="D",
                distance=6,
                path=("A", "B", "D"),
                edge_weights=(5, 1),
            ),
        )
        self.assertEqual(
            active["E"],
            ShortestPath(
                node_id="E",
                distance=7,
                path=("A", "B", "D", "E"),
                edge_weights=(5, 1, 1),
            ),
        )
        self.assertTrue(math.isinf(active["Z_ISOLATED"].distance))
        self.assertEqual(active["Z_ISOLATED"].path, ("Z_ISOLATED",))
        self.assertEqual(active["Z_ISOLATED"].edge_weights, ())

    def test_non_dict_mapping_float_weights_and_errors(self) -> None:
        """验证只读 Mapping、浮点权重回退、负权 ValueError 与缺失节点 KeyError 一致性。"""
        proxy_graph = MappingProxyType(
            {
                "A": MappingProxyType({"B": 2}),
                "B": MappingProxyType({"C": 3}),
                "C": MappingProxyType({}),
            }
        )
        proxy_res = shortest_paths(proxy_graph, "A")
        self.assertEqual(proxy_res["C"].distance, 5)
        self.assertEqual(proxy_res["C"].path, ("A", "B", "C"))
        self.assertEqual(proxy_res["C"].edge_weights, (2, 3))

        float_graph: dict[str, dict[str, Any]] = {
            "A": {"B": 1.5},
            "B": {"C": 2.5},
            "C": {},
        }
        float_active = shortest_paths(float_graph, "A")
        with mock.patch.object(graph_mod, "_rust", None):
            float_fallback = shortest_paths(float_graph, "A")
        self.assertEqual(float_active, float_fallback)
        self.assertEqual(float_active["C"].distance, 4.0)

        for use_rust in (True, False):
            ctx = (
                mock.patch.object(graph_mod, "_rust", None)
                if not use_rust
                else nullcontext()
            )
            with self.subTest(use_rust=use_rust), ctx:
                with self.assertRaises(KeyError):
                    shortest_paths({"A": {}}, "MISSING_START")
                with self.assertRaises(KeyError):
                    shortest_paths({"A": {"NOPE": 1}}, "A")
                with self.assertRaises(ValueError):
                    shortest_paths({"A": {"B": -1}, "B": {}}, "A")

    def test_core_dijkstra_adapter_preserves_sorted_path_data_contract(
        self,
    ) -> None:
        """验证 Script.Core.dijkstra 委托 plugins.graph 后保留原有 path_times 逆序与首零契约。"""
        graph: dict[str, dict[str, int]] = {
            "A": {"C": 5, "B": 5, "E": 10},
            "B": {"D": 1, "E": 3},
            "C": {"D": 1},
            "D": {"E": 1},
            "E": {},
            "Z_ISOLATED": {"GHOST_MISSING": 4},
        }
        active = _snapshot_dijkstra(graph, "A")
        with mock.patch.object(graph_mod, "_rust", None):
            fallback = _snapshot_dijkstra(graph, "A")
        self.assertEqual(active, fallback)
        self.assertEqual(active["D"][1], 6)
        self.assertEqual(active["D"][2], ["A", "B", "D"])
        self.assertEqual(active["D"][3], [0, 1, 5])
        self.assertTrue(math.isinf(active["Z_ISOLATED"][1]))
        self.assertEqual(active["Z_ISOLATED"][2], ["Z_ISOLATED"])
        self.assertEqual(active["Z_ISOLATED"][3], [0])
