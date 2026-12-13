# -*- coding: UTF-8 -*-
"""
每步轨迹预言机（tests.step_oracle）的快速单元测试
================================================
覆盖 StepOracleRecorder 多步录制与确定性复现、异常与正常退出时的钩子零残留还原、
compare_traces 首步分歧定位、ScenarioSpec 注册表与 CLI 默认参数解析。
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import random
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import core
from tests import step_oracle
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.step_oracle import (
    SCENARIO_SPECS,
    ScenarioSpec,
    StepOracleRecorder,
    StepRecord,
    canonical_digest,
    compare_traces,
    read_trace_with_metadata,
    resolve_scenario_options,
    rng_digest,
    write_trace,
)
from tests.step_oracle_scenarios import (
    run_npc_hunger_24h_scenario,
    run_player_eat_scenario,
    run_rest_scenario,
)


class StepOracleRecorderTest(KernelTestCase):
    """验证 StepOracleRecorder 在多步内核循环、钩子清理与分歧检测下的行为"""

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

        def add_counter(who: str, delta: int) -> None:
            w = core.world()
            old = w.get_table(who, counter_key)
            base = old if isinstance(old, int) else 0
            w.set_table(who, counter_key, base + delta)

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            cfg["seen_steps"] += 1
            draw = random.randint(1, 100)
            if cfg["extra_rng_step"] == cfg["seen_steps"]:
                random.random()
            tag = "alt_start" if cfg["alt_notice"] else "start"
            add_counter(act.who, cfg["mutate_value"] + draw)
            return (core.Notice(notice_port, (tag, act.who)),)

        @core.action_end(work)
        @toy.own
        def work_end(act: core.Action) -> core.Effects:
            add_counter(act.who, 10)
            return (core.Notice(notice_port, ("end", act.who)),)

        @toy.event(
            "Ping",
            lambda v: "a" if v.get_table("a", "ping") is True else None,
            priority=5,
        )
        def on_ping(who: str) -> core.Effects:
            add_counter(who, 100)
            return (core.StateChange(who, "ping", True, False),)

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

    def test_step_oracle_repeat_traces_match_exactly(self) -> None:
        """同场景重复录制出的逐步轨迹完全一致"""
        run = self._make_toy_runner()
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
                ok_code = step_oracle.main(["compare", str(p1), str(p1)])
                bad_code = step_oracle.main(["compare", str(p1), str(p2)])
            self.assertEqual(ok_code, 0)
            self.assertEqual(bad_code, 1)
            self.assertIn("OK:", out.getvalue())
            self.assertIn("MISMATCH:", err.getvalue())


class ScenarioRegistryAndCliTest(FastTestCase):
    """验证 ScenarioSpec 注册表与 CLI 默认参数及元数据回填"""

    def test_scenario_registry_specs(self) -> None:
        """所有内置场景注册项字段有效且绑定对应运行函数"""
        self.assertEqual(
            set(SCENARIO_SPECS),
            {
                "normal_rest_n12",
                "forced_1min_n12",
                "npc_hunger_24h_n6",
                "player_eat_n6",
            },
        )
        for name, spec in SCENARIO_SPECS.items():
            self.assertIsInstance(spec, ScenarioSpec)
            self.assertEqual(spec.name, name)
            self.assertGreater(spec.npc_count, 0)
            self.assertGreater(spec.default_minutes, 0)
            self.assertEqual(spec.default_minutes % 5, 0)
            self.assertTrue(spec.snapshot_name.endswith(".jsonl.gz"))
        self.assertIs(
            SCENARIO_SPECS["normal_rest_n12"].runner, run_rest_scenario
        )
        self.assertIs(
            SCENARIO_SPECS["forced_1min_n12"].runner, run_rest_scenario
        )
        self.assertIs(
            SCENARIO_SPECS["npc_hunger_24h_n6"].runner,
            run_npc_hunger_24h_scenario,
        )
        self.assertIs(
            SCENARIO_SPECS["player_eat_n6"].runner, run_player_eat_scenario
        )

    def test_resolve_scenario_options_defaults_and_overrides(self) -> None:
        """resolve_scenario_options 缺省时回填场景默认值，显式传入时按覆盖值解析"""
        spec, minutes, npc_count, forced = resolve_scenario_options(
            "npc_hunger_24h_n6"
        )
        self.assertEqual(spec.name, "npc_hunger_24h_n6")
        self.assertEqual((minutes, npc_count, forced), (1440, 6, False))

        _spec2, minutes2, npc_count2, forced2 = resolve_scenario_options(
            "player_eat_n6", minutes=30, npc_count=4, forced_1min=True
        )
        self.assertEqual((minutes2, npc_count2, forced2), (30, 4, True))

        _spec3, minutes3, npc_count3, forced3 = resolve_scenario_options(
            "forced_1min_n12"
        )
        self.assertEqual((minutes3, npc_count3, forced3), (60, 12, True))

    def test_cli_record_uses_scenario_default_minutes_in_metadata(self) -> None:
        """CLI record 未传 --minutes 时采用场景默认分钟数并写入轨迹元数据"""
        fake_records = [
            StepRecord(0, 600, 1, "action_start:0:eat_food", "a" * 32, "b" * 32)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "trace.jsonl.gz"
            out_buf = io.StringIO()
            with (
                mock.patch.object(
                    step_oracle, "_run_cli_scenario", return_value=fake_records
                ) as run_mock,
                contextlib.redirect_stdout(out_buf),
            ):
                code = step_oracle.main(
                    [
                        "record",
                        "--scenario",
                        "npc_hunger_24h_n6",
                        "--out",
                        str(out_file),
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(run_mock.call_count, 1)
            parsed_args = run_mock.call_args.args[0]
            self.assertIsNone(parsed_args.minutes)
            loaded, meta = read_trace_with_metadata(out_file)
            self.assertEqual(loaded, fake_records)
            self.assertIsNotNone(meta)
            assert meta is not None
            self.assertEqual(meta["scenario"], "npc_hunger_24h_n6")
            self.assertEqual(meta["minutes"], 1440)
            self.assertEqual(meta["npc_count"], 6)
            self.assertFalse(meta["forced_1min"])
            self.assertEqual(meta["steps"], 1)

    def test_cli_record_save_slot_omits_unapplied_npc_count(self) -> None:
        """CLI record 传 --save-slot 且未传 --npc-count 时不写默认 npc_count，显式传入时写入"""
        fake_records = [
            StepRecord(0, 600, 1, "action_start:0:eat_food", "a" * 32, "b" * 32)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_keep = Path(tmp) / "keep.jsonl.gz"
            out_override = Path(tmp) / "override.jsonl.gz"
            with (
                mock.patch.object(
                    step_oracle, "_run_cli_scenario", return_value=fake_records
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    step_oracle.main(
                        [
                            "record",
                            "--scenario",
                            "npc_hunger_24h_n6",
                            "--save-slot",
                            "99",
                            "--out",
                            str(out_keep),
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    step_oracle.main(
                        [
                            "record",
                            "--scenario",
                            "npc_hunger_24h_n6",
                            "--save-slot",
                            "99",
                            "--npc-count",
                            "4",
                            "--out",
                            str(out_override),
                        ]
                    ),
                    0,
                )
            _, meta_keep = read_trace_with_metadata(out_keep)
            _, meta_override = read_trace_with_metadata(out_override)
            assert meta_keep is not None and meta_override is not None
            self.assertNotIn("npc_count", meta_keep)
            self.assertEqual(meta_override["npc_count"], 4)
