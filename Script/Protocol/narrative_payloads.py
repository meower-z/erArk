"""
结构化叙事载荷的数据类型定义模块，仅导入 Python 标准库与 narrative_events。
四种片段 Text、RichText、Divider 与 Image 组成载荷各段，Piece 为其联合类型。
StoryPayload 以 notice 与 story 两段描述同一事件，SummaryPayload 描述可整段略过的数值汇总。
各数据类在构造时校验字段；视觉格式只来自片段自带的样式，与载荷种类无关。
"""

from dataclasses import dataclass

from Script.Protocol.narrative_events import _visible


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _filled(value: object) -> bool:
    return isinstance(value, str) and value != ""


@dataclass(frozen=True, slots=True)
class Text:
    """
    纯文本片段：text 为非空文本，style 为样式名（None 时用默认样式）。
    use_text_width 为真时按配置的文本宽度折行。
    """

    text: str
    style: str | None = None
    use_text_width: bool = False

    def __post_init__(self) -> None:
        """校验 text 为非空字符串、style 为 None 或非空字符串、use_text_width 为布尔值，否则抛出 ValueError。"""
        _require(_filled(self.text), f"text {self.text!r} is not a filled str")
        _require(
            self.style is None or _filled(self.style),
            f"style {self.style!r} is not None or a filled str",
        )
        _require(
            isinstance(self.use_text_width, bool),
            f"use_text_width {self.use_text_width!r} is not a bool",
        )


@dataclass(frozen=True, slots=True)
class RichText:
    """富文本片段：text 为含行内样式标签的非空文本，base_style 为无标签处的基础样式名。"""

    text: str
    base_style: str = "standard"

    def __post_init__(self) -> None:
        """校验 text 与 base_style 均为非空字符串，否则抛出 ValueError。"""
        _require(_filled(self.text), f"text {self.text!r} is not a filled str")
        _require(
            _filled(self.base_style),
            f"base_style {self.base_style!r} is not a filled str",
        )


@dataclass(frozen=True, slots=True)
class Divider:
    """分隔线片段：char 为按文本宽度平铺的分隔字符，默认为 "-"。"""

    char: str = "-"

    def __post_init__(self) -> None:
        """校验 char 具有正显示宽度且不含 "<"，否则抛出 ValueError。"""
        _require(
            _visible(self.char), f"char {self.char!r} has no display width"
        )


@dataclass(frozen=True, slots=True)
class Image:
    """行内图片片段：name 为非空的图片资源名。"""

    name: str

    def __post_init__(self) -> None:
        """校验 name 为非空字符串，否则抛出 ValueError。"""
        _require(_filled(self.name), f"name {self.name!r} is not a filled str")


type Piece = Text | RichText | Divider | Image
""" 载荷段内片段的联合类型。 """
PIECES = (Text, RichText, Divider, Image)
""" Piece 联合中的全部片段类，供 isinstance 校验。 """


def _section(name: str, value: object) -> None:
    _require(
        isinstance(value, tuple)
        and all(isinstance(piece, PIECES) for piece in value),
        f"{name} {value!r} is not a tuple of Piece",
    )


@dataclass(frozen=True, slots=True)
class StoryPayload:
    """
    剧情载荷：notice 为简短机械提示片段，story 为文学剧情片段，两者至少非空其一。
    描述同一事件的提示与剧情须装入同一载荷，作为一个不可拆分的剧情包发出。
    """

    notice: tuple[Piece, ...] = ()
    story: tuple[Piece, ...] = ()

    def __post_init__(self) -> None:
        """校验 notice 与 story 均为 Piece 元组且至少一段非空，否则抛出 ValueError。"""
        _section("notice", self.notice)
        _section("story", self.story)
        _require(
            self.notice != () or self.story != (),
            "story payload carries neither notice nor story",
        )


@dataclass(frozen=True, slots=True)
class SummaryPayload:
    """摘要载荷：pieces 为非空的数值与数据汇总片段，仅关注剧情时可整段略过。"""

    pieces: tuple[Piece, ...]

    def __post_init__(self) -> None:
        """校验 pieces 为非空 Piece 元组，否则抛出 ValueError。"""
        _section("pieces", self.pieces)
        _require(self.pieces != (), "summary payload carries no pieces")
