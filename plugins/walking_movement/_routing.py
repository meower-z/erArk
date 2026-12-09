"""
步行移动全点对路由表门面与拓扑缓存（_routing）
=============================================
基于 plugins.graph 预计算并缓存不可变、带版本号的全点对路由表 RoutingTable，
支持 O(1) 下一跳查询、正向边耗分钟查询、总最短距离查询与完整跳点序列重建；
原生扩展可用时委托给 Rust walking_movement crate，缺失或大整数溢出时透明回退至纯 Python。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
from typing import Any

from Script.Kernel._native import load_native
from plugins import graph as graph_plugin

_rust = load_native()

PLUGIN_ID = "walking_movement"
""" 步行移动插件标识 """
DESTINATION_KEY = "walking_movement.destination"
""" 存放在角色 data 中的最终目的地键 """
WALK_ACTION_ID = "walking_movement.walk"
""" 单步步行行动标识 """
CHECK_PASSABILITY_HOOK = "walking_movement.CheckPassability"
""" 通行校验洋葱钩子点名 """
SHOULD_HAND_TO_DECIDER_HOOK = "walking_movement.ShouldHandToDecider"
""" 判定是否将下一步步行交由决策器重新竞价的洋葱钩子点名 """
DEFAULT_HOP_DURATION = 1
""" 未显式指定边权时的默认单步耗时（正整数分钟） """

type AdjacencyInput = Mapping[str, Mapping[str, int] | Iterable[str]]
type CanonicalTopology = tuple[tuple[str, tuple[tuple[str, int], ...]], ...]


def normalize_non_empty_str(raw: object, role: str) -> str:
    """校验并归一化非空字符串标识，非法类型抛 TypeError，空串抛 ValueError。"""
    if type(raw) is str:
        text = raw
    elif isinstance(raw, str):
        text = str.__str__(raw)
    else:
        raise TypeError(f"{role} must be str, got {type(raw).__name__}")
    if not text:
        raise ValueError(f"{role} must be a non-empty string")
    return text


def normalize_positive_int(raw: object, role: str) -> int:
    """校验严格正整数（排除布尔与非 int 子类），非法类型抛 TypeError，非正数抛 ValueError。"""
    if type(raw) is not int:
        raise TypeError(
            f"{role} must be an exact int, got {type(raw).__name__}"
        )
    if raw <= 0:
        raise ValueError(f"{role} must be a positive integer, got {raw}")
    return raw


def canonicalize_adjacency(
    adjacency: AdjacencyInput,
    *,
    default_duration: int = DEFAULT_HOP_DURATION,
) -> tuple[dict[str, dict[str, int]], CanonicalTopology]:
    """将有向带权或无权邻接映射校验并归一化为标准字典与可比较的不可变拓扑指纹。"""
    default_weight = normalize_positive_int(
        default_duration, "default_duration"
    )
    if not isinstance(adjacency, Mapping):
        raise TypeError(
            f"adjacency must be a Mapping, got {type(adjacency).__name__}"
        )

    normalized: dict[str, dict[str, int]] = {}
    for raw_node, raw_neighbors in adjacency.items():
        node = normalize_non_empty_str(raw_node, "location id")
        if node in normalized:
            raise ValueError(f"duplicate location id: {node}")
        edges: dict[str, int] = {}
        if isinstance(raw_neighbors, Mapping):
            for raw_nbr, raw_weight in raw_neighbors.items():
                nbr = normalize_non_empty_str(raw_nbr, "neighbor location id")
                if nbr in edges:
                    raise ValueError(
                        f"duplicate directed edge: {node} -> {nbr}"
                    )
                edges[nbr] = normalize_positive_int(raw_weight, "edge weight")
        elif isinstance(raw_neighbors, (str, bytes)):
            raise TypeError(
                "adjacency entry must be a Mapping or iterable of location ids"
            )
        elif isinstance(raw_neighbors, Iterable):
            for raw_nbr in raw_neighbors:
                nbr = normalize_non_empty_str(raw_nbr, "neighbor location id")
                if nbr in edges:
                    raise ValueError(
                        f"duplicate directed edge: {node} -> {nbr}"
                    )
                edges[nbr] = default_weight
        else:
            raise TypeError(
                "adjacency entry must be a Mapping or iterable of location ids"
            )
        normalized[node] = edges

    for edges in normalized.values():
        for nbr in edges:
            if nbr not in normalized:
                raise KeyError(nbr)

    topology: CanonicalTopology = tuple(
        (node, tuple(sorted(normalized[node].items())))
        for node in sorted(normalized)
    )
    return normalized, topology


class _PyRoutingCore:
    """纯 Python 全点对路由表回退实现，与 Rust RoutingTable 严格语义等价。"""

    __slots__ = (
        "_version",
        "_nodes",
        "_node_set",
        "_sorted_neighbors",
        "_edge_weights",
        "_distances",
        "_next_hops",
    )

    def __init__(
        self,
        normalized: dict[str, dict[str, int]],
        topology: CanonicalTopology,
        version: int,
    ) -> None:
        self._version = version
        nodes = tuple(node for node, _ in topology)
        self._nodes = nodes
        self._node_set = frozenset(nodes)
        sorted_edges: dict[str, tuple[tuple[str, int], ...]] = {
            node: edges for node, edges in topology
        }
        self._sorted_neighbors: dict[str, tuple[str, ...]] = {
            node: tuple(nbr for nbr, _ in edges) for node, edges in topology
        }
        edge_weights: dict[tuple[str, str], int] = {}
        for node, edges in topology:
            for nbr, weight in edges:
                edge_weights[(node, nbr)] = weight
        self._edge_weights = edge_weights

        distances: dict[tuple[str, str], int] = {}
        for src in nodes:
            shortest = graph_plugin.shortest_paths(normalized, src)
            for dst, res in shortest.items():
                if isinstance(res.distance, int) or not math.isinf(
                    res.distance
                ):
                    distances[(src, dst)] = int(res.distance)
        self._distances = distances

        next_hops: dict[tuple[str, str], str] = {}
        for u in nodes:
            u_edges = sorted_edges[u]
            for v in nodes:
                if u == v:
                    continue
                dist_uv = distances.get((u, v))
                if dist_uv is None:
                    continue
                for w, weight_uw in u_edges:
                    dist_wv = distances.get((w, v))
                    if dist_wv is not None and weight_uw + dist_wv == dist_uv:
                        next_hops[(u, v)] = w
                        break
        self._next_hops = next_hops

    @property
    def version(self) -> int:
        return self._version

    @property
    def node_count(self) -> int:
        return len(self._nodes)

    @property
    def edge_count(self) -> int:
        return len(self._edge_weights)

    def locations(self) -> tuple[str, ...]:
        return self._nodes

    def has_location(self, loc: str) -> bool:
        return loc in self._node_set

    def has_edge(self, from_loc: str, next_loc: str) -> bool:
        return (from_loc, next_loc) in self._edge_weights

    def neighbors(self, loc: str) -> tuple[str, ...]:
        return self._sorted_neighbors.get(loc, ())

    def next_hop(self, from_loc: str, to_loc: str) -> str | None:
        return self._next_hops.get((from_loc, to_loc))

    def hop_duration(self, from_loc: str, next_loc: str) -> int:
        key = (from_loc, next_loc)
        if key not in self._edge_weights:
            raise KeyError(key)
        return self._edge_weights[key]

    def total_distance(self, from_loc: str, to_loc: str) -> int | None:
        return self._distances.get((from_loc, to_loc))

    def route(self, from_loc: str, to_loc: str) -> tuple[str, ...] | None:
        if from_loc not in self._node_set or to_loc not in self._node_set:
            return None
        if from_loc == to_loc:
            return ()
        if (from_loc, to_loc) not in self._distances:
            return None
        hops: list[str] = []
        cur = from_loc
        while cur != to_loc:
            nxt = self._next_hops.get((cur, to_loc))
            if nxt is None:
                return None
            hops.append(nxt)
            cur = nxt
        return tuple(hops)


class RoutingTable:
    """不可变、带版本号的全点对步行路由表快照，热路径查询均为 O(1)。"""

    __slots__ = ("_backend", "_topology")

    def __init__(
        self,
        adjacency: AdjacencyInput,
        *,
        version: int = 1,
        default_duration: int = DEFAULT_HOP_DURATION,
    ) -> None:
        if type(version) is not int or version < 0:
            raise ValueError("version must be a non-negative exact int")
        normalized, topology = canonicalize_adjacency(
            adjacency, default_duration=default_duration
        )
        self._topology = topology
        self._backend: Any = _build_backend(normalized, topology, version)

    @classmethod
    def _from_normalized(
        cls,
        normalized: dict[str, dict[str, int]],
        topology: CanonicalTopology,
        version: int,
    ) -> RoutingTable:
        inst = object.__new__(cls)
        inst._topology = topology
        inst._backend = _build_backend(normalized, topology, version)
        return inst

    @classmethod
    def from_adjacency(
        cls,
        adjacency: AdjacencyInput,
        *,
        version: int = 1,
        default_duration: int = DEFAULT_HOP_DURATION,
    ) -> RoutingTable:
        """从有向带权或无权邻接映射构建不可变全点对路由表快照。"""
        return cls(
            adjacency, version=version, default_duration=default_duration
        )

    @property
    def version(self) -> int:
        """返回路由表拓扑快照的单调版本号。"""
        return int(self._backend.version)

    @property
    def node_count(self) -> int:
        """返回地图节点总数。"""
        return int(self._backend.node_count)

    @property
    def edge_count(self) -> int:
        """返回有向邻接边总数。"""
        return int(self._backend.edge_count)

    def locations(self) -> tuple[str, ...]:
        """返回按字典序升序排列的全部地点标识元组。"""
        return tuple(self._backend.locations())

    def has_location(self, loc: str) -> bool:
        """以 O(1) 判断给定地点标识是否存在于路由表中。"""
        if not isinstance(loc, str):
            return False
        key = loc if type(loc) is str else str.__str__(loc)
        return bool(self._backend.has_location(key))

    def has_edge(self, from_loc: str, next_loc: str) -> bool:
        """以 O(1) 判断是否存在从 from_loc 指向 next_loc 的直接有向边。"""
        if not isinstance(from_loc, str) or not isinstance(next_loc, str):
            return False
        src = from_loc if type(from_loc) is str else str.__str__(from_loc)
        dst = next_loc if type(next_loc) is str else str.__str__(next_loc)
        return bool(self._backend.has_edge(src, dst))

    def neighbors(self, loc: str) -> tuple[str, ...]:
        """返回指定地点的字典序直接可达邻接地点元组。"""
        if not isinstance(loc, str):
            return ()
        key = loc if type(loc) is str else str.__str__(loc)
        return tuple(self._backend.neighbors(key))

    def next_hop(self, from_loc: str, to_loc: str) -> str | None:
        """以 O(1) 查询从 from_loc 前往 to_loc 的确定性字典序最优下一跳。"""
        if not isinstance(from_loc, str) or not isinstance(to_loc, str):
            return None
        src = from_loc if type(from_loc) is str else str.__str__(from_loc)
        dst = to_loc if type(to_loc) is str else str.__str__(to_loc)
        result = self._backend.next_hop(src, dst)
        return None if result is None else str(result)

    def hop_duration(self, from_loc: str, next_loc: str) -> int:
        """以 O(1) 返回直接相邻有向边 (from_loc, next_loc) 的正整数分钟耗时，无边抛 KeyError。"""
        if not isinstance(from_loc, str) or not isinstance(next_loc, str):
            raise KeyError((from_loc, next_loc))
        src = from_loc if type(from_loc) is str else str.__str__(from_loc)
        dst = next_loc if type(next_loc) is str else str.__str__(next_loc)
        return int(self._backend.hop_duration(src, dst))

    def total_distance(self, from_loc: str, to_loc: str) -> int | None:
        """以 O(1) 返回从 from_loc 到 to_loc 的最短总分钟数（同地返回 0，不可达返回 None）。"""
        if not isinstance(from_loc, str) or not isinstance(to_loc, str):
            return None
        src = from_loc if type(from_loc) is str else str.__str__(from_loc)
        dst = to_loc if type(to_loc) is str else str.__str__(to_loc)
        result = self._backend.total_distance(src, dst)
        return None if result is None else int(result)

    def route(self, from_loc: str, to_loc: str) -> tuple[str, ...] | None:
        """返回从 from_loc 前往 to_loc 的完整跳点序列元组（不含起点，同地为空元组，不可达为 None）。"""
        if not isinstance(from_loc, str) or not isinstance(to_loc, str):
            return None
        src = from_loc if type(from_loc) is str else str.__str__(from_loc)
        dst = to_loc if type(to_loc) is str else str.__str__(to_loc)
        result = self._backend.route(src, dst)
        return None if result is None else tuple(result)


def _build_backend(
    normalized: dict[str, dict[str, int]],
    topology: CanonicalTopology,
    version: int,
) -> Any:
    if _rust is not None:
        try:
            return _rust.WalkingRoutingTable(normalized, version)
        except OverflowError:
            return _PyRoutingCore(normalized, topology, version)
    return _PyRoutingCore(normalized, topology, version)


def build_routing_table(
    adjacency: AdjacencyInput,
    *,
    version: int = 1,
    default_duration: int = DEFAULT_HOP_DURATION,
) -> RoutingTable:
    """从邻接表构建不可变全点对路由表快照。"""
    return RoutingTable.from_adjacency(
        adjacency, version=version, default_duration=default_duration
    )


_cached_table: RoutingTable | None = None
_cached_topology: CanonicalTopology | None = None
_version_counter: int = 0


def set_map_graph(
    adjacency: AdjacencyInput,
    *,
    default_duration: int = DEFAULT_HOP_DURATION,
) -> RoutingTable:
    """配置或更新当前地图拓扑；仅在拓扑或边权实际变化时重建路由表并递增版本号。"""
    global _cached_table, _cached_topology, _version_counter
    normalized, topology = canonicalize_adjacency(
        adjacency, default_duration=default_duration
    )
    if _cached_table is not None and _cached_topology == topology:
        return _cached_table
    _version_counter += 1
    table = RoutingTable._from_normalized(
        normalized, topology, _version_counter
    )
    _cached_table = table
    _cached_topology = topology
    if _rust is not None:
        if isinstance(table._backend, _rust.WalkingRoutingTable):
            _rust.walking_movement_set_active_table(table._backend, False)
        else:
            _rust.walking_movement_set_active_table(None, True)
    return table


def get_routing_table() -> RoutingTable | None:
    """返回当前已缓存的不可变路由表快照，未配置地图拓扑时返回 None。"""
    return _cached_table


def clear_map_graph() -> None:
    """清空当前缓存的地图路由表快照（版本号计数器保持单调递增）。"""
    global _cached_table, _cached_topology
    _cached_table = None
    _cached_topology = None
    if _rust is not None:
        _rust.walking_movement_set_active_table(None, False)


def plugin_info() -> dict[str, Any]:
    """返回 walking_movement 插件元数据与当前路由表后端标识。"""
    if _rust is not None:
        return dict(_rust.walking_movement_plugin_info())
    return {
        "plugin_id": PLUGIN_ID,
        "destination_key": DESTINATION_KEY,
        "walk_action_id": WALK_ACTION_ID,
        "check_passability_hook": CHECK_PASSABILITY_HOOK,
        "should_hand_to_decider_hook": SHOULD_HAND_TO_DECIDER_HOOK,
        "default_hop_duration": DEFAULT_HOP_DURATION,
        "backend": "python",
    }
