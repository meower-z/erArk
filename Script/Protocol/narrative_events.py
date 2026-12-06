"""
叙事事件协议共享类型与辅助函数模块，仅导入 Python 标准库。
本模块定义事件可选事实字段 EventFacts、分段种类 SegmentKind、
分隔线可见字符校验辅助函数 _visible 与相邻同种类分段合并辅助函数 _merged。
"""

import unicodedata
from collections.abc import Iterable
from typing import Literal, TypedDict

type SegmentKind = Literal["notice", "story"]
"""剧情载荷与剧情包的有序分段种类：简短机械提示 "notice" 或文学剧情 "story"。"""

_ZERO_WIDTH = (
    ("\u1160", "\u11ff"),
    ("\u3164", "\u3164"),
    ("\ud7b0", "\ud7ff"),
    ("\uffa0", "\uffa0"),
)


def _visible(char: object) -> bool:
    return (
        isinstance(char, str)
        and char != ""
        and "<" not in char
        and char.isprintable()
        and all(
            unicodedata.category(c)[0] != "M"
            and not any(low <= c <= high for low, high in _ZERO_WIDTH)
            for c in char
        )
    )


def _merged[T](
    pairs: Iterable[tuple[SegmentKind, tuple[T, ...]]],
) -> tuple[tuple[SegmentKind, tuple[T, ...]], ...]:
    """
    丢弃空分段并将相邻同种类的分段合并为规范元组，保持各段原有先后顺序。

    参数：
    pairs (Iterable[tuple[SegmentKind, tuple[T, ...]]]) -- 待规范化的分段种类与元素元组序列

    返回值类型：tuple[tuple[SegmentKind, tuple[T, ...]], ...] -- 去空且合并相邻同种类后的分段二元组
    """
    merged: list[tuple[SegmentKind, tuple[T, ...]]] = []
    for kind, items in pairs:
        if not items:
            continue
        if merged and merged[-1][0] == kind:
            merged[-1] = (kind, (*merged[-1][1], *items))
        else:
            merged.append((kind, items))
    return tuple(merged)


class EventFacts(TypedDict, total=False):
    """事件可选事实字段的 TypedDict：角色编号 actors、地点 location、是否涉及玩家 involves_player、类别 category。"""

    actors: tuple[int, ...]
    location: str
    involves_player: bool
    category: str
