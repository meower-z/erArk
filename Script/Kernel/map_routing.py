"""
层级路径树路由工具（map_routing）
================================
提供领域无关的层级路径最近公共祖先（LCA）与下一跳步数计算，
优先委托给 Rust 原生扩展，缺省时无缝回退至等价纯 Python 实现。
"""

from __future__ import annotations

from Script.Kernel._native import load_native

_rust = load_native()

__all__ = ["hierarchical_next_hop"]


def hierarchical_next_hop(
    from_path: str,
    to_path: str,
    sep: str = "/",
) -> tuple[str | None, int, int]:
    """
    计算层级路径树中从起点到终点的下一跳及上下步数。
    Keyword arguments:
    from_path -- 起点层级路径
    to_path -- 终点层级路径
    sep -- 路径分隔符，默认为 "/"
    Return arguments:
    tuple[str | None, int, int] -- (下一跳路径或 None, 上行步数, 下行步数)
    """
    if _rust is not None:
        return _rust.hierarchical_next_hop(from_path, to_path, sep)
    if not sep:
        raise ValueError("empty separator")
    from_parts = [part for part in from_path.split(sep) if part]
    to_parts = [part for part in to_path.split(sep) if part]
    lca = 0
    limit = min(len(from_parts), len(to_parts))
    while lca < limit and from_parts[lca] == to_parts[lca]:
        lca += 1
    steps_up = len(from_parts) - lca
    steps_down = len(to_parts) - lca
    if steps_up > 0:
        return (sep.join(from_parts[:-1]), steps_up, steps_down)
    if steps_down > 0:
        return (sep.join(to_parts[: lca + 1]), steps_up, steps_down)
    return (None, 0, 0)
