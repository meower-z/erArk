# -*- coding: UTF-8 -*-
"""
每步轨迹预言机摘要与差分（tests.step_oracle_digest）的快速单元测试
==================================================================
覆盖规范化摘要的类型严格性、派生 index 忽略、diff_states 精确路径与限额，
以及确定性 gzipped JSONL 轨迹读写往返。
"""

from __future__ import annotations

import dataclasses
import struct
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from immutables import Map

from Script.Kernel import core
from tests.fast.base import FastTestCase
from tests.step_oracle import (
    MISSING,
    StepRecord,
    canonical_digest,
    diff_states,
    read_trace,
    read_trace_with_metadata,
    write_trace,
)
from tests.step_oracle_digest import _diff_values, value_digest
from tests.fast.kernel_toys import game


class _CustomUnsupported:
    """用于验证未知类型拒绝回落 repr 的自定义对象"""


class CanonicalDigestAndDiffTest(FastTestCase):
    """验证规范化摘要的类型严格性、容器归一化、状态差分精度与轨迹读写往返"""

    def test_type_distinctions_and_fraction_normalization(self) -> None:
        """True、1、1.0、Fraction(1, 1) 与 -0.0/0.0 严格区分，等值分数归一，未知类型抛 TypeError"""
        distinct = [
            value_digest(None),
            value_digest(True),
            value_digest(False),
            value_digest(1),
            value_digest(1.0),
            value_digest(Fraction(1, 1)),
            value_digest("1"),
        ]
        self.assertEqual(len(set(distinct)), len(distinct))
        self.assertNotEqual(value_digest(0.0), value_digest(-0.0))
        self.assertEqual(
            value_digest(Fraction(1, 2)), value_digest(Fraction(2, 4))
        )
        self.assertEqual(value_digest([1, "a"]), value_digest((1, "a")))
        self.assertEqual(
            value_digest({2, "a", "b"}),
            value_digest(frozenset(("b", 2, "a"))),
        )
        self.assertNotEqual(value_digest({1}), value_digest({True}))
        crafted_double = struct.unpack("!d", b"nan;S6:X")[0]
        self.assertNotEqual(
            value_digest([float("nan"), "XL1:N;"]),
            value_digest([crafted_double, [None]]),
        )
        self.assertNotEqual(
            value_digest([float("nan"), "abcN"]),
            value_digest([struct.unpack("!d", b"N;S4:abc")[0], None]),
        )
        self.assertEqual(
            value_digest(float("nan")),
            value_digest(
                struct.unpack("!d", b"\x7f\xf8\x00\x00\x00\x00\x00\x01")[0]
            ),
        )
        with self.assertRaises(TypeError):
            value_digest(_CustomUnsupported())

    def test_nested_maps_and_index_ignored_in_canonical_digest(self) -> None:
        """嵌套持久化 Map 与普通 dict 摘要一致，且 GameState.index 不影响语义摘要"""
        plain_nested: dict[str, core.JSON] = {
            "b": {"x": 1, "y": Fraction(3, 2)},
            "a": (True, 0.0),
        }
        frozen_nested = core.frozen_data(plain_nested)
        self.assertEqual(
            value_digest(
                {"b": {"x": 1, "y": Fraction(3, 2)}, "a": [True, 0.0]}
            ),
            value_digest(plain_nested),
        )
        self.assertEqual(
            value_digest(plain_nested),
            value_digest(Map(a=(True, 0.0), b=Map(y=Fraction(6, 4), x=1))),
        )
        self.assertEqual(
            value_digest(plain_nested), value_digest(frozen_nested)
        )

        base = game(10, {"a": 12}, {"a": {"hp": Fraction(1, 2)}})
        with_idx = dataclasses.replace(
            base, index=core.frozen_data({"derived": {"a": 1}})
        )
        self.assertEqual(canonical_digest(base), canonical_digest(with_idx))
        self.assertEqual(diff_states(base, with_idx), [])

    def test_diff_states_reports_exact_paths_and_limits(self) -> None:
        """diff_states 精确报告时钟、角色增删、行动字段与严格类型差异，并遵守 limit"""
        s1 = game(
            10,
            {"a": 15, "b": 20},
            {"a": {"flag": True, "zero": 0.0, "nested": {"k": 1}}},
        )
        s2 = dataclasses.replace(
            s1,
            clock=11,
            characters=s1.characters.set(
                "a",
                core.Character(
                    dataclasses.replace(s1.characters["a"].action, duration=6),
                    core.frozen_data(
                        {"flag": 1, "zero": -0.0, "nested": {"k": 2, "m": 3}}
                    ),
                ),
            ).delete("b"),
            data=core.frozen_data({"global_k": "v"}),
        )
        diffs = diff_states(s1, s2, limit=50)
        by_path = {path: (exp, act) for path, exp, act in diffs}
        self.assertEqual(by_path["clock"], (10, 11))
        self.assertEqual(by_path["characters.a.action.duration"], (5, 6))
        self.assertEqual(by_path["characters.a.data.flag"], (True, 1))
        self.assertEqual(by_path["characters.a.data.nested.k"], (1, 2))
        self.assertEqual(by_path["characters.a.data.nested.m"], (MISSING, 3))
        self.assertIn("characters.a.data.zero", by_path)
        self.assertEqual(by_path["characters.b"][1], MISSING)
        self.assertEqual(by_path["data.global_k"], (MISSING, "v"))
        self.assertEqual(len(diff_states(s1, s2, limit=3)), 3)

    def test_diff_values_distinguishes_equal_hash_key_types(self) -> None:
        """_diff_values 对仅键类型或负零不同的映射能报出差异而非空列表"""
        diffs_bool_int: list[tuple[str, Any, Any]] = []
        _diff_values("m", {True: 1}, {1: 1}, diffs_bool_int, 10)
        self.assertEqual(len(diffs_bool_int), 2)

        diffs_zero: list[tuple[str, Any, Any]] = []
        _diff_values("m", {0.0: "a"}, {-0.0: "a"}, diffs_zero, 10)
        self.assertEqual(len(diffs_zero), 2)

    def test_gzip_jsonl_round_trip_and_determinism(self) -> None:
        """gzipped JSONL 读写完整还原记录与元数据，且重复写出字节完全一致"""
        records = [
            StepRecord(0, 10, 1, "action_start:a:work", "aa" * 32, "bb" * 32),
            StepRecord(
                1,
                12,
                0,
                "time_elapse:10->12",
                "cc" * 32,
                "dd" * 32,
                ("notice:p:1234",),
            ),
        ]
        meta = {"scenario": "unit", "steps": 2}
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "t1.jsonl.gz"
            p2 = Path(tmp) / "t2.jsonl.gz"
            write_trace(p1, records, metadata=meta)
            write_trace(p2, records, metadata=meta)
            self.assertEqual(p1.read_bytes(), p2.read_bytes())
            loaded, loaded_meta = read_trace_with_metadata(p1)
            self.assertEqual(loaded, records)
            self.assertEqual(loaded_meta, meta)
            self.assertEqual(read_trace(p1), records)
