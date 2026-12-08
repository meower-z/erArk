"""
narrative_stream_protocol 插件清单边界、载荷与缓冲排序测试
========================================================
验证清单自动发现、零硬依赖与纯标准库导入边界、五类不可变结构化载荷、
CustomPayload 必填 fallback_text 校验，以及同行动缓冲合并与里程碑稳定后置。
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from fractions import Fraction
from importlib.util import resolve_name
from pathlib import Path
import sys
from typing import Any

from Script.Modules.plugins import PythonComponent, discover_plugins
from plugins.narrative_stream_protocol import (
    CustomPayload,
    DeltaItem,
    DeltaSummaryPayload,
    MilestonePayload,
    NarrativeBatch,
    NarrativeStream,
    NoticePayload,
    StoryPayload,
    merge_batches,
    order_payloads,
)
from tests.fast.base import FastTestCase
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "narrative_stream_protocol"
""" narrative_stream_protocol 插件源码目录 """


def _imported_roots(path: Path) -> list[tuple[int, str]]:
    """解析单个源码文件导入的顶层模块名（含相对导入还原）。"""
    rel = path.relative_to(ROOT)
    parts = list(rel.with_suffix("").parts)
    package = ".".join(parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found.append((node.lineno, base))
    return found


class NarrativeStreamManifestAndBoundaryTest(FastTestCase):
    """验证清单自动发现、零依赖声明与纯标准库边界。"""

    def test_manifest_discovered_with_zero_dependencies(self) -> None:
        """discover_plugins 能自动发现 narrative_stream_protocol 且依赖为空、无 Rust 段。"""
        by_id = {m.id: m for m in discover_plugins()}
        self.assertIn("narrative_stream_protocol", by_id)
        manifest = by_id["narrative_stream_protocol"]
        self.assertEqual(manifest.dependencies, ())
        self.assertIsNone(manifest.rust)
        self.assertEqual(
            manifest.python,
            PythonComponent(
                package="plugins.narrative_stream_protocol",
                optional=None,
            ),
        )
        self.assertIsNone(manifest.optional)

    def test_plugin_sources_only_import_stdlib_and_self(self) -> None:
        """插件全部 .py 文件仅导入标准库与本包模块，严禁导入内核、业务层或任何 UI 库。"""
        py_files = sorted(PLUGIN_DIR.rglob("*.py"))
        self.assertTrue(py_files)
        allowed_stdlib = set(sys.stdlib_module_names)
        violations: list[str] = []
        for path in py_files:
            for lineno, name in _imported_roots(path):
                if name == "plugins.narrative_stream_protocol" or (
                    name.startswith("plugins.narrative_stream_protocol.")
                ):
                    continue
                top = name.split(".", 1)[0]
                if top not in allowed_stdlib:
                    violations.append(
                        f"{path.relative_to(ROOT).as_posix()}:{lineno}: {name}"
                    )
        self.assertEqual(violations, [])


class NarrativePayloadsTest(FastTestCase):
    """验证五类不可变载荷的构造校验、深冻结与纯文本表达。"""

    def test_story_notice_delta_milestone_and_immutability(self) -> None:
        """合法载荷不可变且正确生成纯文本与数值差值。"""
        story = StoryPayload(
            text="博士走进指挥室。", speaker="旁白", tags=("intro",)
        )
        notice = NoticePayload(text="进入指挥室", category="info")
        delta_num = DeltaItem(
            target="阿米娅",
            attribute="trust",
            before=Fraction(10, 1),
            after=Fraction(25, 2),
            unit="pt",
            label="信赖",
        )
        delta_tag = DeltaItem(
            target="阿米娅",
            attribute="mood",
            before="calm",
            after="happy",
        )
        delta_bool = DeltaItem(
            target="阿米娅",
            attribute="awake",
            before=False,
            after=True,
        )
        summary = DeltaSummaryPayload(
            entries=(delta_num, delta_tag, delta_bool),
            title="结算变动",
        )
        milestone = MilestonePayload(
            title="信赖突破",
            detail="与阿米娅的信赖迈入新阶段",
            milestone_id="trust_lv2",
            category="relationship",
        )

        self.assertEqual(story.plain_text, "旁白: 博士走进指挥室。")
        self.assertEqual(notice.plain_text, "进入指挥室")
        self.assertEqual(delta_num.numeric_delta, Fraction(5, 2))
        self.assertIsNone(delta_tag.numeric_delta)
        self.assertIsNone(delta_bool.numeric_delta)
        self.assertIn("结算变动", summary.plain_text)
        self.assertIn("+5/2pt", summary.plain_text)
        self.assertEqual(
            milestone.plain_text, "信赖突破: 与阿米娅的信赖迈入新阶段"
        )

        story_any: Any = story
        milestone_any: Any = milestone
        with self.assertRaises(FrozenInstanceError):
            story_any.text = "篡改"
        with self.assertRaises(FrozenInstanceError):
            milestone_any.title = "篡改"

    def test_custom_payload_requires_non_empty_fallback_and_freezes_data(
        self,
    ) -> None:
        """CustomPayload 必须提供非空 fallback_text，并递归冻结 data。"""
        custom_cls: Any = CustomPayload
        with self.assertRaises(TypeError):
            custom_cls(kind="mod.banner")
        for bad_fallback in ("", "   ", "\n\t"):
            with self.assertRaises(ValueError):
                CustomPayload(kind="mod.banner", fallback_text=bad_fallback)
        with self.assertRaises(TypeError):
            custom_cls(kind="mod.banner", fallback_text=123)

        raw: dict[str, Any] = {
            "nested": {"count": 1},
            "items": ["a", {"b": 2}],
            "flags": {"x"},
        }
        payload = CustomPayload(
            kind="mod.banner",
            fallback_text="特殊事件横幅",
            data=raw,
        )
        raw["nested"]["count"] = 99
        raw["items"].append("mutated")
        self.assertEqual(payload.plain_text, "特殊事件横幅")
        self.assertEqual(payload.data["nested"], {"count": 1})
        self.assertEqual(payload.data["items"], ("a", {"b": 2}))
        self.assertEqual(payload.data["flags"], frozenset({"x"}))
        frozen_data: Any = payload.data
        with self.assertRaises(TypeError):
            frozen_data["new"] = 1

    def test_payload_validation_rejects_invalid_inputs(self) -> None:
        """空文本、空变动条目、非有限浮点与非法载荷类型均在构造时报错。"""
        with self.assertRaises(ValueError):
            StoryPayload(text="   ")
        with self.assertRaises(ValueError):
            NoticePayload(text="")
        with self.assertRaises(ValueError):
            MilestonePayload(title="")
        with self.assertRaises(ValueError):
            DeltaSummaryPayload(entries=())
        with self.assertRaises(ValueError):
            DeltaItem(target="A", attribute="x", before=float("nan"), after=1)
        with self.assertRaises(ValueError):
            DeltaItem(target="A", attribute="x", before=0, after=float("inf"))


class NarrativeBufferingAndOrderingTest(FastTestCase):
    """验证同行动缓冲合并、主叙事保序、里程碑后置与异常丢弃。"""

    def test_same_action_merges_fragments_and_defers_milestones(self) -> None:
        """同行动内多个片段合并为单次冲刷，主叙事保持发出序，里程碑稳定后置。"""
        stream = NarrativeStream()
        received: list[NarrativeBatch] = []
        stream.flush_hook.add_input_hook(
            lambda batch: (received.append(batch), (batch,))[1],
            owner="test_frontend",
        )

        n1 = NoticePayload("行动开始")
        m1 = MilestonePayload("首次交谈")
        s1 = StoryPayload("第一段剧情。")
        c1 = CustomPayload("fx.cg", "插画切换")
        m2 = MilestonePayload("好感里程碑")
        s2 = StoryPayload("第二段剧情。")
        d1 = DeltaSummaryPayload((DeltaItem("阿米娅", "好感", 0, 5),))

        with stream.action_scope("talk"):
            for item in (n1, m1, s1, c1, m2, s2, d1):
                stream.emit(item)
            self.assertEqual(received, [])
            self.assertEqual(stream.pending(), (n1, s1, c1, s2, d1, m1, m2))

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].scope_id, "talk")
        self.assertEqual(received[0].payloads, (n1, s1, c1, s2, d1, m1, m2))
        self.assertEqual(stream.pending(), ())

    def test_nested_scopes_merge_into_outermost_single_flush(self) -> None:
        """嵌套作用域不在内层提前冲刷，全部片段归并到最外层单次冲刷且里程碑后置。"""
        stream = NarrativeStream()
        received: list[NarrativeBatch] = []
        stream.flush_hook.add_output_hook(
            lambda batch: (received.append(batch), batch)[1],
            owner="recorder",
        )

        s1 = StoryPayload("外层前段")
        m1 = MilestonePayload("内层里程碑")
        s2 = StoryPayload("内层伴随剧情")
        s3 = StoryPayload("外层收尾")

        with stream.action_scope("outer_act"):
            stream.emit(s1)
            with stream.action_scope("inner_event"):
                stream.emit(m1)
                stream.emit(s2)
            self.assertEqual(received, [])
            stream.emit(s3)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].scope_id, "outer_act")
        self.assertEqual(received[0].payloads, (s1, s2, s3, m1))

    def test_unscoped_buffer_flushes_before_entering_new_scope(self) -> None:
        """进入最外层作用域前自动冲刷历史未归属缓冲，避免串入新行动。"""
        stream = NarrativeStream()
        received: list[NarrativeBatch] = []
        stream.flush_hook.add_output_hook(
            lambda batch: (received.append(batch), batch)[1],
            owner="recorder",
        )

        pre = NoticePayload("前置系统提示")
        act_story = StoryPayload("正式行动剧情")
        stream.emit(pre)
        with stream.action_scope("work"):
            stream.emit(act_story)

        self.assertEqual(len(received), 2)
        self.assertIsNone(received[0].scope_id)
        self.assertEqual(received[0].payloads, (pre,))
        self.assertEqual(received[1].scope_id, "work")
        self.assertEqual(received[1].payloads, (act_story,))

    def test_exception_in_action_scope_discards_uncommitted_buffer(
        self,
    ) -> None:
        """行动作用域异常退出时清空未冲刷缓冲且不触发前端冲刷。"""
        stream = NarrativeStream()
        received: list[NarrativeBatch] = []
        stream.flush_hook.add_output_hook(
            lambda batch: (received.append(batch), batch)[1],
            owner="recorder",
        )

        with self.assertRaises(RuntimeError):
            with stream.action_scope("broken"):
                stream.emit(StoryPayload("半途失败的剧情"))
                raise RuntimeError("boom")

        self.assertEqual(received, [])
        self.assertEqual(stream.pending(), ())
        self.assertFalse(stream.in_scope)

    def test_nested_scope_exception_rolls_back_only_inner_payloads(
        self,
    ) -> None:
        """嵌套作用域抛异常被外层捕获时，仅丢弃失败内层片段并保留外层已缓冲片段。"""
        stream = NarrativeStream()
        received: list[NarrativeBatch] = []
        stream.flush_hook.add_output_hook(
            lambda batch: (received.append(batch), batch)[1],
            owner="recorder",
        )

        outer_before = StoryPayload("外层前段")
        inner_bad = StoryPayload("失败内层残余")
        outer_after = StoryPayload("外层恢复后继续")

        with stream.action_scope("outer"):
            stream.emit(outer_before)
            try:
                with stream.action_scope("inner"):
                    stream.emit(inner_bad)
                    raise ValueError("inner fail")
            except ValueError:
                pass
            stream.emit(outer_after)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].scope_id, "outer")
        self.assertEqual(received[0].payloads, (outer_before, outer_after))

    def test_reset_inside_active_scope_does_not_raise_or_mask_error(
        self,
    ) -> None:
        """活跃作用域内调用 reset() 正常退出不报 IndexError，异常退出也不掩盖原异常。"""
        stream = NarrativeStream()
        with stream.action_scope("reset_ok"):
            stream.emit(StoryPayload("会被重置清空"))
            stream.reset()
        self.assertFalse(stream.in_scope)
        self.assertEqual(stream.pending(), ())

        with self.assertRaisesRegex(RuntimeError, "original"):
            with stream.action_scope("reset_err"):
                stream.reset()
                raise RuntimeError("original")
        self.assertFalse(stream.in_scope)

    def test_merge_batches_and_order_payloads(self) -> None:
        """纯函数 order_payloads 与 merge_batches 保持主序并稳定后置里程碑。"""
        m1 = MilestonePayload("M1")
        s1 = StoryPayload("S1")
        m2 = MilestonePayload("M2")
        s2 = StoryPayload("S2")
        b1 = NarrativeBatch(payloads=order_payloads((m1, s1)), scope_id="a")
        b2 = NarrativeBatch(payloads=order_payloads((m2, s2)), scope_id="b")
        merged = merge_batches((b1, b2), scope_id="combined")
        self.assertEqual(merged.scope_id, "combined")
        self.assertEqual(merged.payloads, (s1, s2, m1, m2))
