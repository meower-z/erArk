"""
结构化叙事载荷的数据类型定义模块，仅导入 Python 标准库与 narrative_events。
四种片段 Text、RichText、Divider 与 Image 组成载荷各段，Piece 为其联合类型。
Segment 表示单个有序的提示或剧情分段，StoryPayload 以规范化分段序列描述同一事件，
SummaryPayload 描述可整段略过的数值汇总。
各数据类在构造时校验字段；视觉格式只来自片段自带的样式，与载荷种类无关。
"""

from dataclasses import dataclass

from Script.Protocol.narrative_events import SegmentKind, _merged, _visible

_SEGMENT_KINDS = ("notice", "story")


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _filled(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _style_ok(value: object) -> bool:
    if value is None or _filled(value):
        return True
    return (
        isinstance(value, tuple)
        and value != ()
        and all(_filled(item) for item in value)
    )


@dataclass(frozen=True, slots=True)
class Text:
    """
    纯文本片段：text 为非空文本，style 为单个样式名、非空样式名元组或 None（用默认样式）。
    use_text_width 为真时按配置的文本宽度折行。
    """

    text: str
    style: str | tuple[str, ...] | None = None
    use_text_width: bool = False

    def __post_init__(self) -> None:
        """校验 text 为非空字符串、style 合法且 use_text_width 为布尔值，否则抛出 ValueError。"""
        _require(_filled(self.text), f"text {self.text!r} is not a filled str")
        _require(
            _style_ok(self.style),
            f"style {self.style!r} is not None, a filled str, or a non-empty tuple of filled str",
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
class Segment:
    """剧情载荷中的单个有序分段：kind 标明提示或剧情，pieces 为非空片段元组。"""

    kind: SegmentKind
    pieces: tuple[Piece, ...]

    def __post_init__(self) -> None:
        """校验 kind 为 "notice" 或 "story" 且 pieces 为非空 Piece 元组，否则抛出 ValueError。"""
        _require(
            self.kind in _SEGMENT_KINDS,
            f"segment kind {self.kind!r} is not 'notice' or 'story'",
        )
        _section("pieces", self.pieces)
        _require(self.pieces != (), "segment carries no pieces")


@dataclass(frozen=True, slots=True, init=False)
class StoryPayload:
    """
    剧情载荷：由有序的提示分段与剧情分段组成，相邻同种类分段自动合并，至少含一个非空分段。
    支持 notice/story 简写构造或 segments 显式有序构造，两者不可混用。
    """

    segments: tuple[Segment, ...]

    def __init__(
        self,
        notice: tuple[Piece, ...] = (),
        story: tuple[Piece, ...] = (),
        *,
        segments: tuple[Segment, ...] = (),
    ) -> None:
        """
        校验并规范化剧情载荷分段；支持 notice/story 简写或 segments 显式分段，混用或全空时抛出 ValueError。

        参数：
        notice (tuple[Piece, ...]) -- 简短机械提示片段元组，默认为空
        story (tuple[Piece, ...]) -- 文学剧情片段元组，默认为空
        segments (tuple[Segment, ...]) -- 按呈现顺序排列的分段元组，默认为空

        返回值类型：None
        """
        pairs: tuple[tuple[SegmentKind, tuple[Piece, ...]], ...]
        if segments != ():
            _require(
                notice == () and story == (),
                "story payload cannot mix segments with notice or story",
            )
            _require(
                isinstance(segments, tuple)
                and all(isinstance(seg, Segment) for seg in segments),
                f"segments {segments!r} is not a tuple of Segment",
            )
            pairs = tuple((seg.kind, seg.pieces) for seg in segments)
        else:
            _require(
                isinstance(segments, tuple),
                f"segments {segments!r} is not a tuple of Segment",
            )
            _section("notice", notice)
            _section("story", story)
            pairs = (("notice", notice), ("story", story))
        merged = tuple(Segment(kind, pieces) for kind, pieces in _merged(pairs))
        _require(
            merged != (),
            "story payload carries neither notice nor story",
        )
        object.__setattr__(self, "segments", merged)

    @property
    def pieces(self) -> tuple[Piece, ...]:
        """只读属性，按分段呈现顺序返回载荷中的全部片段。"""
        return tuple(
            piece for segment in self.segments for piece in segment.pieces
        )

    @property
    def notice(self) -> tuple[Piece, ...]:
        """只读属性，按顺序返回载荷中全部提示分段的片段。"""
        return tuple(
            piece
            for segment in self.segments
            if segment.kind == "notice"
            for piece in segment.pieces
        )

    @property
    def story(self) -> tuple[Piece, ...]:
        """只读属性，按顺序返回载荷中全部剧情分段的片段。"""
        return tuple(
            piece
            for segment in self.segments
            if segment.kind == "story"
            for piece in segment.pieces
        )


@dataclass(frozen=True, slots=True)
class SummaryPayload:
    """摘要载荷：pieces 为非空的数值与数据汇总片段，仅关注剧情时可整段略过。"""

    pieces: tuple[Piece, ...]

    def __post_init__(self) -> None:
        """校验 pieces 为非空 Piece 元组，否则抛出 ValueError。"""
        _section("pieces", self.pieces)
        _require(self.pieces != (), "summary payload carries no pieces")
