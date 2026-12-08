"""
行动状态变动插件（plugins.action_state_deltas）边界、退化与双后端一致性测试
==========================================================================
验证 time_elapse 排斥与异常回滚恢复、可见性短路与局部过滤、可选 #6/#1 缺失退化、
非有限浮点与复合值安全摘要、Rust/Python 回退完全等价以及原生 RustGameState 热路径与错误校验。
"""

from __future__ import annotations

import importlib
from fractions import Fraction
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from plugins import action_state_deltas as asd
from plugins import event_priority_tiers as ept
from plugins import narrative_stream_protocol as nsp
from plugins.action_state_deltas import _model, _summary
from tests.fast.kernel_toys import KernelTestCase, Toy, game

SC = core.StateChange
DP = asd.DeltaPair


def _make_import_blocker(blocked: str) -> Any:
    """构造仅阻断指定模块名的 importlib.import_module 替身函数。"""
    real_import = importlib.import_module

    def _blocked(name: str, package: str | None = None) -> Any:
        if name == blocked or name.startswith(blocked + "."):
            raise ImportError(f"blocked optional module {name}")
        return real_import(name, package)

    return _blocked


def _attach_picker(toy: Toy, actor: str = "alice") -> list[core.Action]:
    """在玩具插件上挂接单角色行动队列选路钩子并返回队列列表。"""
    q: list[core.Action] = []

    @toy.input_hook(core.pick_next_action)
    def _pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
        return core.Intercept(q.pop(0)) if who == actor and q else (who,)

    return q


class ActionStateDeltasEdgesTest(KernelTestCase):
    """覆盖 time_elapse 排斥、可见性短路、可选依赖退化与 Rust/Python 双后端等价性。"""

    def setUp(self) -> None:
        """重置白名单、可见性与叙事流全局配置。"""
        super().setUp()
        self._reset_cfg()

    def tearDown(self) -> None:
        """恢复插件配置并卸载测试插件，防止跨用例污染。"""
        self._reset_cfg()
        super().tearDown()

    def _reset_cfg(self) -> None:
        asd.clear_whitelist()
        asd.set_visibility_predicate(None)
        asd.set_summary_stream(None)
        asd.set_summary_enabled(True)
        asd.set_summary_title("")

    def test_time_elapse_exclusion_and_failure_recovery(self) -> None:
        """验证 time_elapse 自然演化不打开窗口，异常回滚复位标记后正常行动仍打开窗口。"""
        asd.register_char_attribute("fatigue")
        toy = Toy()
        flags = {"fail": False}

        @toy.output_hook(core.time_elapse)
        def _tick(
            res: tuple[int, core.Effects],
        ) -> tuple[int, core.Effects]:
            end, effs = res
            if flags["fail"]:
                flags["fail"] = False
                raise RuntimeError("elapse boom")
            cur = core.value(core.state(), "alice", "fatigue")
            assert isinstance(cur, int)
            return (end, (*effs, SC("alice", "fatigue", cur, cur + 5)))

        work = toy.action("work")(
            lambda a: (
                SC(
                    "alice",
                    "fatigue",
                    core.value(core.state(), "alice", "fatigue"),
                    20,
                ),
            )
        )
        q = _attach_picker(toy)
        core.load((toy.module, asd))
        core.reset_state(game(0, {"alice": 3}, {"alice": {"fatigue": 0}}))
        core.step()
        self.assertEqual(core.state().clock, 3)
        self.assertEqual(core.value(core.state(), "alice", "fatigue"), 5)
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)

        flags["fail"] = True
        core.reset_state(game(0, {"alice": 2}, {"alice": {"fatigue": 5}}))
        with self.assertRaisesRegex(RuntimeError, "elapse boom"):
            core.step()
        self.assertFalse(asd._in_time_elapse)

        core.reset_state(game(0, {"alice": 0}, {"alice": {"fatigue": 5}}))
        q.append(core.new_action(work, "alice", 4))
        core.step()
        self.assertEqual(
            asd.char_delta(core.state(), "alice", "fatigue"), DP(5, 20)
        )

    def test_visibility_short_circuit_and_partial_filtering(self) -> None:
        """验证全不可见时清理前即短路不格式化也不导 #6，局部可见仅输出可见主体。"""
        asd.register_attributes(char_keys=("hp",), global_keys=("alarm",))
        stream = nsp.NarrativeStream()
        asd.set_summary_stream(stream)
        toy = Toy()
        act_both = toy.action("both")(
            lambda a: (
                SC("alice", "hp", 100, 80),
                SC("npc", "hp", 50, 30),
                SC(None, "alarm", False, True),
            )
        )
        chain_seen: list[tuple[str, ...]] = []
        prio = ept.DEFAULT_TABLE.compile().resolve(ept.ACTION_CHAIN)

        @toy.event(
            "observe_offscreen",
            lambda st: (
                "ok"
                if asd.has_open_window(st)
                and core.value(st, None, "observed") is None
                else None
            ),
            priority=prio,
        )
        def _observe(_: str) -> core.Effects:
            chain_seen.append(asd.affected_characters(core.state()))
            return (SC(None, "observed", None, True),)

        q = _attach_picker(toy)
        vis_toy = Toy()
        vis_mode = {"hide": True}

        @vis_toy.input_hook(asd.is_visible)
        def _vis(
            st: core.GameState, target: str | None
        ) -> tuple[core.GameState, str | None] | core.Intercept[bool]:
            return core.Intercept(False) if vis_mode["hide"] else (st, target)

        core.load((toy.module, asd, vis_toy.module))
        c0 = {"alice": {"hp": 100}, "npc": {"hp": 50}}
        init_st = core.GameState(
            0,
            game(0, {"alice": 0, "npc": 100}, c0).characters,
            core.frozen_data({"alarm": False}),
        )
        core.reset_state(init_st)
        q.append(core.new_action(act_both, "alice", 5))
        core.step()
        core.step()
        self.assertEqual(chain_seen, [("alice", "npc")])
        with (
            mock.patch.object(
                asd, "build_summary_payload", side_effect=AssertionError("fmt")
            ),
            mock.patch.object(
                asd, "filter_raw_window", side_effect=AssertionError("filter")
            ),
        ):
            core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        self.assertEqual(stream.pending(), ())

        vis_mode["hide"] = False
        asd.set_visibility_predicate(lambda st, who: who == "alice")
        core.reset_state(init_st)
        q.append(core.new_action(act_both, "alice", 5))
        core.step()
        core.step()
        core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        summary = stream.flush().payloads[0]
        assert isinstance(summary, nsp.DeltaSummaryPayload)
        rows = [
            (e.target, e.attribute, e.before, e.after) for e in summary.entries
        ]
        self.assertEqual(rows, [("alice", "hp", 100, 80)])

    def test_optional_narrative_and_priority_tiers_degradation(self) -> None:
        """验证关闭摘要、缺少 #6/#1 时的优雅退化、自定义层级表与复合值摘要安全化。"""
        asd.register_attributes(
            char_keys=("hp", "meta"), global_keys=("bad_f",)
        )
        stream = nsp.NarrativeStream()
        asd.set_summary_stream(stream)
        toy = Toy()
        act_chg = toy.action("chg")(
            lambda a: (
                SC("alice", "hp", 100, 90),
                SC("alice", "meta", {"a": 1}, ("x", 2)),
                SC(None, "bad_f", 1.0, float("nan")),
            )
        )
        q = _attach_picker(toy)
        core.load((toy.module, asd))
        c0 = {"alice": {"hp": 100, "meta": {"a": 1}}}
        init_st = core.GameState(
            0,
            game(0, {"alice": 0}, c0).characters,
            core.frozen_data({"bad_f": 1.0}),
        )
        core.reset_state(init_st)
        q.append(core.new_action(act_chg, "alice", 5))
        core.step()
        core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        summary = stream.flush().payloads[0]
        assert isinstance(summary, nsp.DeltaSummaryPayload)
        self.assertEqual(
            (len(summary.entries), summary.entries[2].after), (3, "nan")
        )

        asd.set_summary_enabled(False)
        core.reset_state(init_st)
        q.append(core.new_action(act_chg, "alice", 5))
        core.step()
        core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        self.assertEqual(stream.pending(), ())
        asd.set_summary_enabled(True)

        blk_nsp = _make_import_blocker("plugins.narrative_stream_protocol")
        with mock.patch.object(importlib, "import_module", side_effect=blk_nsp):
            asd.set_summary_stream(None)
            core.reset_state(init_st)
            q.append(core.new_action(act_chg, "alice", 5))
            core.step()
            core.step()
            self.assertNotIn(asd.WINDOW_KEY, core.state().data)
            self.assertFalse(asd.emit_summary_payload(object()))

        blk_ept = _make_import_blocker("plugins.event_priority_tiers")
        with mock.patch.object(importlib, "import_module", side_effect=blk_ept):
            self.assertEqual(
                asd.resolve_cleanup_priority(), asd.FALLBACK_CLEANUP_PRIORITY
            )

        custom = ept.PriorityTierTable()
        custom.register("post_tail", after=(ept.GENERAL_REACTIONS,))
        self.assertEqual(asd.resolve_cleanup_priority(custom), 200)
        self.assertIs(_summary.coerce_delta_value(True), True)
        self.assertEqual(_summary.coerce_delta_value(float("inf")), "inf")

    def test_rust_and_python_fallback_parity(self) -> None:
        """验证原生 Rust 路径、_rust=None 与过期模块回退在全套接口与内核步进上完全一致。"""
        asd.register_attributes(char_keys=("hp", "mood"), global_keys=("gold",))
        toy = Toy()
        act_step = toy.action("step_act")(
            lambda a: (
                SC("alice", "hp", 100, 75),
                SC("bob", "mood", "ok", "sad"),
                SC(None, "gold", 5, 12),
            )
        )
        q = _attach_picker(toy)

        def _run_all() -> tuple[Any, ...]:
            c0 = {"alice": {"hp": 100}, "bob": {"mood": "ok"}}
            s0 = core.GameState(
                0,
                game(0, {"alice": 0, "bob": 100}, c0).characters,
                core.frozen_data({"gold": 5}),
            )
            s1 = core.with_value(
                core.with_value(s0, "alice", "hp", 75), None, "gold", 12
            )
            delta = core.CommitDelta(
                {"hp": frozenset({"alice"})}, frozenset({"gold"}), frozenset()
            )
            changed, raw = _model.merge_commit_into_window(
                None, s0, s1, delta, frozenset({"hp"}), frozenset({"gold"})
            )
            filt = _model.filter_raw_window(
                raw, ("alice",), include_globals=False
            )
            stream = nsp.NarrativeStream()
            asd.set_summary_stream(stream)
            core.load((toy.module, asd))
            core.reset_state(s0)
            q.append(core.new_action(act_step, "alice", 5))
            core.step()
            open_win = asd.current_window(core.state())
            core.step()
            return (
                asd.validate_attribute_key("hp"),
                changed,
                _model.decode_window(raw),
                _model.decode_window(filt),
                asd.diff_commit(s0, s1, delta),
                asd.diff_game_states(s0, s1),
                (
                    asd.numeric_delta(10, 25),
                    asd.numeric_delta(Fraction(1, 3), 2),
                    asd.numeric_delta(1.5, 4.0),
                    asd.numeric_delta(True, False),
                ),
                asd.plugin_info(),
                open_win,
                asd.WINDOW_KEY not in core.state().data,
                stream.flush().plain_text,
            )

        rust_out = _run_all()
        with mock.patch.object(_model, "_rust", None):
            py_out = _run_all()
        with mock.patch.object(_model, "_rust", object()):
            stale_out = _run_all()
        self.assertEqual(rust_out, py_out)
        self.assertEqual(rust_out, stale_out)

    def test_rust_state_bridge_and_malformed_window_errors(self) -> None:
        """验证原生 RustGameState 热路径接口、损坏窗口双后端报错及批量注册校验。"""
        with self.assertRaises(TypeError):
            asd.register_attributes(char_keys="hp")
        with self.assertRaises(ValueError):
            asd.register_attributes(
                char_keys=(asd.AttributeSpec("gold", asd.DeltaScope.GLOBAL),)
            )

        bad_windows: list[Any] = [
            42,
            {"chars": {}, "globals": {}, "extra": 1},
            {"chars": {}},
            {"globals": {}},
            {"chars": {"alice": {}}, "globals": {}},
            {"chars": {"alice": {"hp": (5, 5)}}, "globals": {}},
            {"chars": {"alice": {"hp": (5,)}}, "globals": {}},
            {"chars": {}, "globals": {asd.WINDOW_KEY: (1, 2)}},
        ]
        for patch_val in (_model._rust, None):
            with mock.patch.object(_model, "_rust", patch_val):
                for raw in bad_windows:
                    self.assertRaises(ValueError, _model.decode_window, raw)
                    self.assertRaises(
                        ValueError, _model.filter_raw_window, raw, ("alice",)
                    )

        rust: Any = _native.load_native()
        if rust is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")

        a0 = rust.RustCharacter(
            rust.RustAction("alice", "kernel.Idle", None, 0, 1), {"hp": 100}
        )
        a1 = rust.RustCharacter(
            rust.RustAction("alice", "kernel.Idle", None, 0, 1), {"hp": 80}
        )
        r0 = rust.RustGameState(0, {"alice": a0}, {"gold": 1})
        r1 = rust.RustGameState(0, {"alice": a1}, {"gold": 4})
        raw_win = rust.action_state_deltas_diff_commit_state(
            r0, r1, {"hp": ["alice"]}, ["gold"], ["hp"], ["gold"]
        )
        decoded = _model.decode_window(raw_win)
        self.assertEqual(decoded.char_delta("alice", "hp"), DP(100, 80))
        self.assertEqual(decoded.global_delta("gold"), DP(1, 4))
        r2 = rust.action_state_deltas_apply_commit_state(
            r0, r1, {"hp": ["alice"]}, ["gold"], ["hp"], ["gold"]
        )
        self.assertEqual(_model.decode_window(r2.data[asd.WINDOW_KEY]), decoded)
