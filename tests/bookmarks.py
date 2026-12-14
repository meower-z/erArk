"""测试用地图收藏读写辅助函数。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from plugins import map_bookmarks
from Script.Kernel import contract
from Script.Modules.domains import _store


def places(game: _store.StateView | None = None) -> list[list[str]]:
    """读取当前或指定视图中的收藏地点列表"""
    raw = _store.stored_value(None, map_bookmarks.KEY, game) or ()
    return [list(place) for place in cast(map_bookmarks.Places, raw)]


def _handle() -> contract.WriteHandle:
    """构造指向当前可写 World 的契约写句柄"""
    return contract.WriteHandle(_store.writable_world())


def add(place: Sequence[str]) -> None:
    """通过插件写接口添加指定收藏地点"""
    map_bookmarks.add(_handle(), place)


def remove(place: Sequence[str]) -> None:
    """通过插件写接口移除首个匹配的收藏地点"""
    map_bookmarks.remove(_handle(), place)
