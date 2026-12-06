"""
结构化叙事载荷的校验测试
========================
验证四种片段、故事载荷与数值载荷在构造时的字段校验，以及载荷模块只导入标准库与 narrative_events。
"""

import ast
import inspect
import itertools
import sys
from collections.abc import Callable
from pathlib import Path

from Script.Core import text_handle
from Script.Protocol import narrative_events, narrative_payloads
from Script.Protocol.narrative_payloads import (
    Divider,
    Image,
    RichText,
    Segment,
    StoryPayload,
    SummaryPayload,
    Text,
)
from tests.fast.base import FastTestCase


def build(
    make: Callable[..., object], *args: object, **kwargs: object
) -> object:
    """以任意位置与关键字参数调用 make，供测试传入非法字段。"""
    return make(*args, **kwargs)


class PieceTest(FastTestCase):
    """四种片段的默认值与非法字段测试。"""

    def test_defaults(self) -> None:
        """验证 Text、RichText 与 Divider 的默认样式、宽度开关、元组样式与分隔字符。"""
        self.assertEqual(Text("甲"), Text("甲", None, False))
        self.assertEqual(
            Text("甲", ("standard", "bold")).style, ("standard", "bold")
        )
        self.assertEqual(RichText("甲").base_style, "standard")
        self.assertEqual(Divider().char, "-")
        self.assertEqual(Image("face").name, "face")

    def test_bad_fields_raise(self) -> None:
        """验证空文本、非法样式、非布尔宽度开关、零宽或带 < 的分隔字符与空图片名均抛出 ValueError。"""
        cases: tuple[tuple[Callable[..., object], tuple, dict], ...] = (
            (Text, ("",), {}),
            (Text, (None,), {}),
            (Text, ("甲",), {"style": ""}),
            (Text, ("甲",), {"style": ()}),
            (Text, ("甲",), {"style": ("bold", "")}),
            (Text, ("甲",), {"style": ["bold"]}),
            (Text, ("甲",), {"use_text_width": 1}),
            (RichText, ("",), {}),
            (RichText, ("甲",), {"base_style": ""}),
            (Divider, ("",), {}),
            (Divider, ("<",), {}),
            (Divider, ("́",), {}),
            (Image, ("",), {}),
            (Segment, ("summary", (Text("甲"),)), {}),
            (Segment, ("notice", ()), {}),
            (Segment, ("story", [Text("甲")]), {}),
            (Segment, ("story", ("甲",)), {}),
        )
        for make, args, kwargs in cases:
            with (
                self.subTest(make=make.__name__, args=args, kwargs=kwargs),
                self.assertRaises(ValueError),
            ):
                build(make, *args, **kwargs)

    def test_every_accepted_divider_char_has_display_width(self) -> None:
        """
        验证 Divider 接受的全部非代理单字符在 get_text_index 下均具有正显示宽度。
        按逆否命题检查：先求出全部宽度不为正的字符，再确认 Divider 逐个拒绝它们。
        """
        width = inspect.unwrap(text_handle.get_text_index)
        codes = itertools.chain(range(0xD800), range(0xE000, 0x110000))
        blank = [char for char in map(chr, codes) if width(char) <= 0]
        self.assertIn("\u0301", blank)
        zero = []
        for char in blank:
            try:
                Divider(char)
            except ValueError:
                continue
            zero.append(hex(ord(char)))
        self.assertEqual(zero, [])


class PayloadTest(FastTestCase):
    """故事载荷与数值载荷的分段校验测试。"""

    def test_story_keeps_notice_and_story_apart(self) -> None:
        """验证故事载荷的简写与 segments 构造结构等价、相邻同种类合并且交错分段保持原序。"""
        notice = (Text("失去初吻\n", style="warning"),)
        story = (Image("kiss"), RichText("<persian_pink>口上</persian_pink>"))
        self.assertEqual(StoryPayload(notice=notice).story, ())
        self.assertEqual(StoryPayload(story=story).notice, ())
        both = StoryPayload(notice, story)
        explicit = StoryPayload(
            segments=(Segment("notice", notice), Segment("story", story))
        )
        self.assertEqual(both, explicit)
        self.assertEqual(hash(both), hash(explicit))
        self.assertEqual((both.notice, both.story), (notice, story))
        self.assertEqual(both.pieces, (*notice, *story))

        interleaved = StoryPayload(
            segments=(
                Segment("notice", (Text("前"),)),
                Segment("notice", (Text("头"),)),
                Segment("story", (Text("正"),)),
                Segment("notice", (Text("后"),)),
                Segment("story", (Text("尾"),)),
            )
        )
        self.assertEqual(
            interleaved.segments,
            (
                Segment("notice", (Text("前"), Text("头"))),
                Segment("story", (Text("正"),)),
                Segment("notice", (Text("后"),)),
                Segment("story", (Text("尾"),)),
            ),
        )
        self.assertEqual(
            interleaved.pieces,
            (Text("前"), Text("头"), Text("正"), Text("后"), Text("尾")),
        )
        self.assertEqual(
            interleaved.notice, (Text("前"), Text("头"), Text("后"))
        )
        self.assertEqual(interleaved.story, (Text("正"), Text("尾")))

    def test_story_needs_one_section_of_pieces(self) -> None:
        """验证两段均空、混用简写与 segments、段非元组或段内含非片段对象时抛出 ValueError。"""
        seg = Segment("notice", (Text("甲"),))
        cases: tuple[dict[str, object], ...] = (
            {},
            {"notice": (), "story": ()},
            {"segments": ()},
            {"segments": [seg]},
            {"segments": (Text("甲"),)},
            {"notice": (Text("甲"),), "segments": (seg,)},
            {"story": (Text("甲"),), "segments": (seg,)},
            {"notice": [Text("甲")]},
            {"story": ("甲",)},
            {"notice": (Text("甲"),), "story": (None,)},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build(StoryPayload, **kwargs)

    def test_summary_needs_pieces(self) -> None:
        """验证数值载荷保留非空片段，空元组、列表或含非片段对象时抛出 ValueError。"""
        pieces = (Text("体力 -10\n"), Divider("="))
        self.assertEqual(SummaryPayload(pieces).pieces, pieces)
        for bad in ((), [Text("甲")], (Text("甲"), "乙")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                build(SummaryPayload, bad)

    def test_module_imports_only_stdlib_and_narrative_events(self) -> None:
        """验证 narrative_payloads.py 顶层只导入标准库模块与 Script.Protocol.narrative_events。"""
        tree = ast.parse(Path(narrative_payloads.__file__).read_text("utf-8"))
        names = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }
        names.discard("Script.Protocol.narrative_events")
        self.assertTrue(
            all(
                name.split(".")[0] in sys.stdlib_module_names for name in names
            ),
            names,
        )

    def test_narrative_events_imports_only_stdlib(self) -> None:
        """验证 Script/Protocol/narrative_events.py 中的全部导入语句仅导入 Python 标准库模块。"""
        tree = ast.parse(Path(narrative_events.__file__).read_text("utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add("." * node.level + (node.module or ""))
        self.assertTrue(names)
        self.assertEqual(
            {
                name
                for name in names
                if name.split(".")[0] not in sys.stdlib_module_names
            },
            set(),
        )
