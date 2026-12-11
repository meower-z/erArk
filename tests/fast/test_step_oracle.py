# -*- coding: UTF-8 -*-
"""
每步轨迹预言机（tests.step_oracle）的快速单元测试
================================================
覆盖规范化摘要的类型严格性、派生 index 忽略、RNG 摘要、StepOracleRecorder 多步录制与
Rust/纯 Python 一致性、异常与正常退出时的钩子零残留还原、compare_traces 与 diff_states
首步分歧定位，以及确定性 gzipped JSONL 读写往返。
"""

from __future__ import annotations

import dataclasses
import random
import struct
import tempfile
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import _native, core
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.step_oracle import (
    MISSING,
    StepOracleRecorder,
    StepRecord,
    canonical_digest,
    compare_traces,
    diff_states,
    read_trace,
    read_trace_with_metadata,
    rng_digest,
    write_trace,
)
from tests.step_oracle_digest import value_digest


class _CustomUnsupported:
    """用于验证未知类型拒绝回落 repr 的自定义对象"""


class CanonicalDigestAndDiffTest(FastTestCase):
    """验证规范化摘要的类型严格性、容器归一化与状态差分精度"""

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
        from tests.step_oracle_digest import _diff_values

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


class StepOracleRecorderTest(KernelTestCase):
    """验证 StepOracleRecorder 在多步内核循环、双后端一致性、钩子清理与分歧检测下的行为"""

    def _make_toy_runner(
        self,
    ) -> Callable[..., tuple[list[StepRecord], list[core.GameState]]]:
        """构造可复用的确定性多步玩具插件及运行器（含事件、行动起止、时间流逝与 Notice）"""
        toy = Toy()
        counter_key = toy.name("counter")
        cfg: dict[str, Any] = {
            "seen_steps": 0,
            "extra_rng_step": None,
            "mutate_value": 1,
            "alt_notice": False,
            "alt_action_dur": 3,
        }

        @toy.own
        def on_notice(tag: str, who: str) -> None:
            return None

        notice_port = core.hook_only(toy.name("NoticePort"))(on_notice)

        @toy.rule("counter")
        def apply_counter(
            state: core.GameState, change: core.Change
        ) -> core.GameState:
            old = core.value(state, change.who, change.key)
            base = old if isinstance(old, int) else 0
            delta = change.operand if isinstance(change.operand, int) else 0
            return core.with_value(state, change.who, change.key, base + delta)

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            cfg["seen_steps"] += 1
            draw = random.randint(1, 100)
            if cfg["extra_rng_step"] == cfg["seen_steps"]:
                random.random()
            tag = "alt_start" if cfg["alt_notice"] else "start"
            return (
                core.Change(
                    act.who, counter_key, "add", cfg["mutate_value"] + draw
                ),
                core.Notice(notice_port, (tag, act.who)),
            )

        @core.action_end(work)
        @toy.own
        def work_end(act: core.Action) -> core.Effects:
            return (
                core.Change(act.who, counter_key, "add", 10),
                core.Notice(notice_port, ("end", act.who)),
            )

        @toy.event(
            "Ping",
            lambda g: "a" if core.value(g, "a", "ping") is True else None,
            priority=5,
        )
        def on_ping(who: str) -> core.Effects:
            return (
                core.StateChange(who, "ping", True, False),
                core.Change(who, counter_key, "add", 100),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(
                core.new_action(work, who, cfg["alt_action_dur"])
            )

        def run(
            *,
            extra_rng_step: int | None = None,
            mutate_value: int = 1,
            alt_notice: bool = False,
            alt_action_dur: int = 3,
        ) -> tuple[list[StepRecord], list[core.GameState]]:
            cfg["seen_steps"] = 0
            cfg["extra_rng_step"] = extra_rng_step
            cfg["mutate_value"] = mutate_value
            cfg["alt_notice"] = alt_notice
            cfg["alt_action_dur"] = alt_action_dur
            random.seed(12345)
            init_state = game(0, {"a": 0, "b": 2}, {"a": {"ping": True}})
            self.start(init_state, toy)
            rec = StepOracleRecorder(capture_states=True)
            with rec:
                for _ in range(8):
                    core.step()
            return rec.records, rec.states

        return run

    def test_multi_step_recording_causes_notices_and_clean_unhook(self) -> None:
        """录制器精确记录事件/行动起止/时间流逝/通知，且退出与异常后零钩子残留"""
        run = self._make_toy_runner()
        orig_step = core.step
        orig_reset = core.reset_state
        orig_bodies = dict(core._bodies)

        records, states = run()
        self.assertEqual(len(records), 8)
        self.assertEqual(len(states), 8)
        self.assertIs(core.step, orig_step)
        self.assertIs(core.reset_state, orig_reset)
        for name, body in orig_bodies.items():
            self.assertIs(core._bodies[name], body)

        causes = [r.cause for r in records]
        self.assertTrue(causes[0].startswith("event:"))
        self.assertTrue(any(c.startswith("action_start:a:") for c in causes))
        self.assertTrue(any(c.startswith("time_elapse:") for c in causes))
        self.assertTrue(
            any(
                c.startswith("action_end:b:") or c.startswith("action_end:a:")
                for c in causes
            )
        )
        self.assertTrue(any(r.notices for r in records))
        for rec, st in zip(records, states, strict=True):
            self.assertEqual(rec.state_digest, canonical_digest(st)[:32])

        before_exc_bodies = dict(core._bodies)
        with self.assertRaises(RuntimeError):
            with StepOracleRecorder():
                raise RuntimeError("boom")
        self.assertIs(core.step, orig_step)
        self.assertIs(core.reset_state, orig_reset)
        for name, body in before_exc_bodies.items():
            self.assertIs(core._bodies[name], body)

    def test_rust_and_python_fallback_traces_match_exactly(self) -> None:
        """启用 Rust 引擎（若已编译）与纯 Python 回退录制出的逐步轨迹完全一致，且未绕过原生本体"""
        run = self._make_toy_runner()
        if _native.load_native() is not None and core._engine is not None:
            core._engine.reset_stats()
            primary_records, _ = run()
            native_hits = core._engine.stats().get("native_body_hits", 0)
            self.assertGreater(native_hits, 0)
            with mock.patch.object(core, "_engine", None):
                fallback_records, _ = run()
            self.assertIsNone(compare_traces(primary_records, fallback_records))
        else:
            primary_records, _ = run()
            repeat_records, _ = run()
            self.assertIsNone(compare_traces(primary_records, repeat_records))

    def test_compare_traces_detects_first_divergence_kinds(self) -> None:
        """compare_traces 精确检出状态变异、额外抽随机、原因变化、通知变化与步数增减"""
        run = self._make_toy_runner()
        golden, _ = run()
        self.assertIsNone(compare_traces(golden, list(golden)))

        mutated_state, _ = run(mutate_value=2)
        m_state = compare_traces(golden, mutated_state)
        self.assertIsNotNone(m_state)
        assert m_state is not None
        self.assertEqual(m_state.step, 1)
        self.assertIn("state_digest", m_state.fields)

        extra_rng, _ = run(extra_rng_step=1)
        m_rng = compare_traces(golden, extra_rng)
        self.assertIsNotNone(m_rng)
        assert m_rng is not None
        self.assertEqual(m_rng.step, 1)
        self.assertIn("rng_digest", m_rng.fields)

        changed_notice, _ = run(alt_notice=True)
        m_notice = compare_traces(golden, changed_notice)
        self.assertIsNotNone(m_notice)
        assert m_notice is not None
        self.assertEqual(m_notice.step, 1)
        self.assertIn("notices", m_notice.fields)

        changed_cause = list(golden)
        changed_cause[2] = dataclasses.replace(
            changed_cause[2], cause="action_start:a:other"
        )
        m_cause = compare_traces(golden, changed_cause)
        self.assertIsNotNone(m_cause)
        assert m_cause is not None
        self.assertEqual(m_cause.step, 2)
        self.assertEqual(m_cause.fields, ("cause",))

        m_short = compare_traces(golden, golden[:-1])
        self.assertIsNotNone(m_short)
        assert m_short is not None
        self.assertEqual(m_short.step, len(golden) - 1)
        self.assertEqual(m_short.fields, ("length",))

        m_long = compare_traces(golden[:-1], golden)
        self.assertIsNotNone(m_long)
        assert m_long is not None
        self.assertEqual(m_long.step, len(golden) - 1)
        self.assertEqual(m_long.fields, ("length",))

    def test_rng_digest_tracks_random_state(self) -> None:
        """rng_digest 随 random 抽样确定性变化且同种子复现"""
        random.seed(99)
        d1 = rng_digest()
        random.random()
        d2 = rng_digest()
        random.seed(99)
        d3 = rng_digest()
        self.assertEqual(d1, d3)
        self.assertNotEqual(d1, d2)

    def test_recorder_capture_states_keeps_index_on_first_step(self) -> None:
        """capture_states=True 在首步非增量快照路径上同样保留派生索引 index"""
        toy = Toy()
        init_state = dataclasses.replace(
            game(0, {"a": 1}),
            index=core.frozen_data({"probe": {"a": 1}}),
        )
        self.start(init_state, toy)
        rec = StepOracleRecorder(capture_states=True)
        with rec:
            core.step()
            core.step()
        self.assertEqual(len(rec.states), 2)
        expected = core.frozen_data({"a": 1})
        self.assertEqual(rec.states[0].index.get("probe"), expected)
        self.assertEqual(rec.states[1].index.get("probe"), expected)

    def test_cli_compare_exit_codes(self) -> None:
        """CLI compare 子命令在轨迹一致时返回 0，存在分歧时返回 1"""
        import contextlib
        import io
        from tests.step_oracle import main

        r1 = [StepRecord(0, 10, 1, "action_start:a:work", "a" * 32, "b" * 32)]
        r2 = [StepRecord(0, 10, 1, "action_start:a:work", "c" * 32, "b" * 32)]
        with tempfile.TemporaryDirectory() as tmp:
            p1 = write_trace(Path(tmp) / "a.jsonl.gz", r1)
            p2 = write_trace(Path(tmp) / "b.jsonl.gz", r2)
            out = io.StringIO()
            err = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                ok_code = main(["compare", str(p1), str(p1)])
                bad_code = main(["compare", str(p1), str(p2)])
            self.assertEqual(ok_code, 0)
            self.assertEqual(bad_code, 1)
            self.assertIn("OK:", out.getvalue())
            self.assertIn("MISMATCH:", err.getvalue())
