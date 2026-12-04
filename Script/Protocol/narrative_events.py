"""
叙事事件协议共享类型与辅助函数模块，仅导入 Python 标准库。
本模块定义事件可选事实字段 EventFacts 与分隔线可见字符校验辅助函数 _visible。
"""

import unicodedata
from typing import TypedDict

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


class EventFacts(TypedDict, total=False):
    """事件可选事实字段的 TypedDict：角色编号 actors、地点 location、是否涉及玩家 involves_player、类别 category。"""

    actors: tuple[int, ...]
    location: str
    involves_player: bool
    category: str
