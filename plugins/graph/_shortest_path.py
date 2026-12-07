"""
有向非负权图单源最短路径门面（_shortest_path）：
提供不可变路径结果 ShortestPath 与 shortest_paths 查询函数，
原生扩展可用时委托给 Rust graph crate 的 Dijkstra 实现，缺失或非常规输入时透明回退至纯 Python。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import heapq

from Script.Kernel._native import load_native

_rust = load_native()


@dataclass(frozen=True, slots=True)
class ShortestPath:
    """单源最短路径的不可变结果，含目标节点、总距离、正向节点序列与对应边权序列。"""

    node_id: str
    distance: float
    path: tuple[str, ...]
    edge_weights: tuple[int, ...]


def _shortest_paths_py(
    adjacency: Mapping[str, Mapping[str, int]], start: str
) -> dict[str, ShortestPath]:
    """纯 Python 实现的 Dijkstra 单源最短路径，与 Rust 路径在边权与平局打破上等价。"""
    if start not in adjacency:
        raise KeyError(start)
    for neighbors in adjacency.values():
        for weight in neighbors.values():
            if weight < 0:
                raise ValueError("edge weight must be non-negative")

    distances: dict[str, float] = {
        vertex: float("infinity") for vertex in adjacency
    }
    previous_nodes: dict[str, str | None] = {
        vertex: None for vertex in adjacency
    }
    distances[start] = 0
    priority_queue: list[tuple[float, str]] = [(0, start)]

    while priority_queue:
        current_distance, current_vertex = heapq.heappop(priority_queue)
        if current_distance > distances[current_vertex]:
            continue
        for neighbor, weight in adjacency[current_vertex].items():
            next_distance = current_distance + weight
            if next_distance < distances[neighbor]:
                distances[neighbor] = next_distance
                previous_nodes[neighbor] = current_vertex
                heapq.heappush(priority_queue, (next_distance, neighbor))

    results: dict[str, ShortestPath] = {}
    for vertex in adjacency:
        path: list[str] = []
        edge_weights: list[int] = []
        current: str | None = vertex
        while current is not None:
            path.append(current)
            prev = previous_nodes[current]
            if prev is not None:
                edge_weights.append(adjacency[prev][current])
            current = prev
        path.reverse()
        edge_weights.reverse()
        results[vertex] = ShortestPath(
            node_id=vertex,
            distance=distances[vertex],
            path=tuple(path),
            edge_weights=tuple(edge_weights),
        )
    return results


def shortest_paths(
    adjacency: Mapping[str, Mapping[str, int]], start: str
) -> dict[str, ShortestPath]:
    """计算有向非负权图中从 start 到全部节点的最短路径与正向边权序列。"""
    if _rust is not None and type(adjacency) is dict and type(start) is str:
        try:
            rows = _rust.dijkstra_shortest_paths(adjacency, start)
        except (TypeError, OverflowError):
            return _shortest_paths_py(adjacency, start)
        results: dict[str, ShortestPath] = {}
        for node_id, distance, path, edge_weights in rows:
            results[node_id] = ShortestPath(
                node_id=node_id,
                distance=float("infinity") if distance is None else distance,
                path=tuple(path),
                edge_weights=tuple(edge_weights),
            )
        return results
    return _shortest_paths_py(adjacency, start)
