"""图算法插件公开入口：提供通用有向非负权图单源最短路径接口。"""

from plugins.graph._shortest_path import ShortestPath, shortest_paths

__all__ = [
    "ShortestPath",
    "shortest_paths",
]
