"""
结构化叙事载荷的校验测试
========================
验证四种片段、故事载荷与数值载荷在构造时的字段校验，以及载荷模块只导入标准库与 narrative_events。
"""

import ast
import sys
from collections.abc import Callable
from pathlib import Path

from Script.Protocol import narrative_payloads
from Script.Protocol.narrative_payloads import (
    Divider,
    Image,
    RichText,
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
        """验证 Text、RichText 与 Divider 的默认样式、宽度开关与分隔字符。"""
        self.assertEqual(Text("甲"), Text("甲", None, False))
        self.assertEqual(RichText("甲").base_style, "standard")
        self.assertEqual(Divider().char, "-")
        self.assertEqual(Image("face").name, "face")

    def test_bad_fields_raise(self) -> None:
        """验证空文本、空样式、非布尔宽度开关、零宽或带 < 的分隔字符与空图片名均抛出 ValueError。"""
        cases: tuple[tuple[Callable[..., object], tuple, dict], ...] = (
            (Text, ("",), {}),
            (Text, (None,), {}),
            (Text, ("甲",), {"style": ""}),
            (Text, ("甲",), {"use_text_width": 1}),
            (RichText, ("",), {}),
            (RichText, ("甲",), {"base_style": ""}),
            (Divider, ("",), {}),
            (Divider, ("<",), {}),
            (Divider, ("́",), {}),
            (Image, ("",), {}),
        )
        for make, args, kwargs in cases:
            with (
                self.subTest(make=make.__name__, args=args, kwargs=kwargs),
                self.assertRaises(ValueError),
            ):
                build(make, *args, **kwargs)


class PayloadTest(FastTestCase):
    """故事载荷与数值载荷的分段校验测试。"""

    def test_story_keeps_notice_and_story_apart(self) -> None:
        """验证故事载荷可只有提示、只有剧情或两段同包，并原样保留两段。"""
        notice = (Text("失去初吻\n", style="warning"),)
        story = (Image("kiss"), RichText("<persian_pink>口上</persian_pink>"))
        self.assertEqual(StoryPayload(notice=notice).story, ())
        self.assertEqual(StoryPayload(story=story).notice, ())
        both = StoryPayload(notice, story)
        self.assertEqual((both.notice, both.story), (notice, story))

    def test_story_needs_one_section_of_pieces(self) -> None:
        """验证两段均空、段非元组或段内含非片段对象时抛出 ValueError。"""
        cases: tuple[dict[str, object], ...] = (
            {},
            {"notice": (), "story": ()},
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
