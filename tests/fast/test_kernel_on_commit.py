"""
内核提交期派生维护钩子（core.on_commit）测试
============================================
覆盖常规 apply_effects、顶层与嵌套 preview、Reset 钩子内 preview、直接 AddCharacter/RemoveCharacter、
维护钩子细子键写入对触发器的精准唤醒、未载入模块隔离与边界参数校验。
"""

from collections.abc import Mapping
from dataclasses import FrozenInstanceError, replace
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state, triggers
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _index_by_tag(g: core.GameState, tag_key: str) -> core.StateData:
    buckets: dict[str, list[str]] = {}
    for who, char in g.characters.items():
        tag = char.data.get(tag_key)
        if isinstance(tag, str):
            buckets.setdefault(tag, []).append(who)
    return core.frozen_data(
        {tag: tuple(sorted(whos)) for tag, whos in buckets.items()}
    )


def _sync_tag_index(
    tag_key: str,
    idx_key: str,
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> core.GameState:
    touched = set(delta.char_keys.get(tag_key, ())) | set(delta.roster_touched)
    if not touched:
        return after
    raw = after.data.get(idx_key)
    if not kernel_state.is_persistent_map(raw):
        return core.with_value(
            after, None, idx_key, _index_by_tag(after, tag_key)
        )
    affected_tags: set[str] = set()
    for who in touched:
        old_c = before.characters.get(who)
        new_c = after.characters.get(who)
        if old_c is not None:
            old_t = old_c.data.get(tag_key)
            if isinstance(old_t, str):
                affected_tags.add(old_t)
        if new_c is not None:
            new_t = new_c.data.get(tag_key)
            if isinstance(new_t, str):
                affected_tags.add(new_t)
    updates: dict[str, core.JSON | kernel_state._DeleteSentinel] = {}
    for tag in affected_tags:
        members = tuple(
            sorted(
                who
                for who, char in after.characters.items()
                if char.data.get(tag_key) == tag
            )
        )
        updates[tag] = members if members else core.DELETE
    return core.with_map_updates(after, None, idx_key, updates)


class KernelOnCommitTest(KernelTestCase):
    """提交期派生维护钩子的调度、隔离与触发器联动测试"""

    def test_apply_effects_direct_roster_and_fine_trigger_wakeups(self) -> None:
        """常规 apply_effects 与直接角色增删原子维护派生表，细槽写入精准唤醒订阅触发器"""
        toy = Toy()
        tag_key = toy.name("tag")
        idx_key = toy.name("by_tag")
        calls: list[core.CommitDelta] = []
        evals: list[str] = []
        fired: list[str] = []

        @toy.on_commit(char_keys=(tag_key,), roster=True)
        def maintain(
            before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            calls.append(delta)
            return _sync_tag_index(tag_key, idx_key, before, after, delta)

        def watch_bucket(name: str, target_len: int) -> core.Trigger[str]:
            def check(g: core.GameState) -> str | None:
                evals.append(name)
                idx = g.data.get(idx_key)
                if idx is None:
                    return None
                assert isinstance(idx, Mapping)
                members = idx.get(name, ())
                assert isinstance(members, tuple)
                if len(members) == target_len and not g.data.get(f"ack_{name}"):
                    return name
                return None

            return check

        def check_presence(g: core.GameState) -> bool | None:
            evals.append("presence")
            return True if g.data.get(idx_key) is None else None

        @toy.event("OnAlpha", watch_bucket("alpha", 2))
        def on_alpha(name: str) -> core.Effects:
            fired.append(name)
            return (core.StateChange(None, f"ack_{name}", None, True),)

        @toy.event("OnBeta", watch_bucket("beta", 2))
        def on_beta(name: str) -> core.Effects:
            fired.append(name)
            return (core.StateChange(None, f"ack_{name}", None, True),)

        @toy.event("OnGamma", watch_bucket("gamma", 2))
        def on_gamma(name: str) -> core.Effects:
            fired.append(name)
            return (core.StateChange(None, f"ack_{name}", None, True),)

        @toy.event("OnPresence", check_presence)
        def on_presence(_v: bool) -> core.Effects:
            fired.append("presence")
            return ()

        step_no = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                return (core.StateChange("b", tag_key, "beta", "alpha"),)
            if step_no[0] == 2:
                return (core.AddCharacter("c", {tag_key: "beta"}),)
            if step_no[0] == 3:
                return (core.RemoveCharacter("a"),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        base = game(
            0,
            {"a": 0, "b": 10},
            {"a": {tag_key: "alpha"}, "b": {tag_key: "beta"}},
        )
        init = core.with_value(
            base, None, idx_key, _index_by_tag(base, tag_key)
        )
        self.start(init, toy)

        rebuilds = 0
        orig = triggers.TriggerTracker.rebuild

        def count_rebuild(
            inst: triggers.TriggerTracker,
            g: core.GameState,
            evs: list[str],
            specs: Mapping[str, triggers.EventSpec],
        ) -> None:
            nonlocal rebuilds
            rebuilds += 1
            orig(inst, g, evs, specs)

        with mock.patch.object(
            triggers.TriggerTracker, "rebuild", count_rebuild
        ):
            core.step()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].char_keys, {tag_key: frozenset({"b"})})
            self.assertEqual(calls[0].roster_touched, frozenset())
            self.assertEqual(
                core.value(core.state(), None, idx_key),
                Map({"alpha": ("a", "b")}),
            )

            evals.clear()
            core.step()
            self.assertEqual(fired, ["alpha"])
            self.assertIn("alpha", evals)
            self.assertNotIn("gamma", evals)
            self.assertNotIn("presence", evals)

            core.step()
            evals.clear()
            core.step()
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1].roster_touched, frozenset({"c"}))
            self.assertEqual(
                core.value(core.state(), None, idx_key),
                Map({"alpha": ("a", "b"), "beta": ("c",)}),
            )

            core.step()
            core.step()
            self.assertEqual(
                core.value(core.state(), None, idx_key),
                Map({"alpha": ("b",), "beta": ("c",)}),
            )

        self.assertEqual(rebuilds, 1)

    def test_preview_reset_nested_preview_and_bypassed_rule_fallback(
        self,
    ) -> None:
        """顶层 preview、Reset 内 preview、规则内嵌套 preview 与绕过规则均正确触发维护并保留槽追踪"""
        toy = Toy()
        tag_key = toy.name("tag")
        idx_key = toy.name("by_tag")
        nested_key = toy.name("nested")
        bypass_key = toy.name("bypass")
        fired: list[str] = []

        @toy.on_commit(char_keys=(tag_key,), roster=True)
        def maintain(
            before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            return _sync_tag_index(tag_key, idx_key, before, after, delta)

        @toy.rule("nested")
        def nested_rule(g: core.GameState, ch: core.Change) -> core.GameState:
            assert isinstance(ch.operand, str)
            return core.preview(
                g,
                (
                    core.StateChange(
                        "a",
                        tag_key,
                        core.value(g, "a", tag_key),
                        ch.operand,
                    ),
                ),
            )

        @toy.rule("bypass")
        def bypass_rule(g: core.GameState, ch: core.Change) -> core.GameState:
            assert isinstance(ch.operand, str)
            char = g.characters["a"]
            new_c = replace(char, data=char.data.set(tag_key, ch.operand))
            return replace(g, characters=g.characters.set("a", new_c))

        @toy.input_hook(core.reset)
        def on_reset(
            new: core.GameState, why: core.Data
        ) -> tuple[core.GameState, core.Data]:
            if why.get("cause") == "seed":
                patched = core.preview(
                    new, (core.StateChange("a", tag_key, "init", "boot"),)
                )
                return (patched, why)
            return (new, why)

        def check_nested(g: core.GameState) -> str | None:
            idx = g.data.get(idx_key)
            if (
                isinstance(idx, Mapping)
                and idx.get("moved") == ("a",)
                and not g.data.get("ack")
            ):
                return "ok"
            return None

        @toy.event("OnNested", check_nested)
        def on_nested(_v: str) -> core.Effects:
            fired.append("nested")
            return (core.StateChange(None, "ack", None, True),)

        @toy.action("TriggerNested")
        def run_nested(_act: core.Action) -> core.Effects:
            return (core.Change(None, nested_key, "go", "moved"),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(run_nested, who, 5))

        base = game(0, {"a": 0}, {"a": {tag_key: "init"}})
        core.load((toy.module,))

        outside = core.preview(
            base, (core.StateChange("a", tag_key, "init", "out"),)
        )
        self.assertEqual(
            core.value(outside, None, idx_key), Map({"out": ("a",)})
        )

        bypassed = core.preview(
            base, (core.Change(None, bypass_key, "raw", "via_bypass"),)
        )
        self.assertEqual(
            core.value(bypassed, None, idx_key), Map({"via_bypass": ("a",)})
        )

        core.reset_state(base, {"cause": "seed"})
        self.assertEqual(
            core.value(core.state(), None, idx_key), Map({"boot": ("a",)})
        )

        core.step()
        core.step()
        self.assertEqual(fired, ["nested"])
        self.assertEqual(
            core.value(core.state(), None, idx_key), Map({"moved": ("a",)})
        )

    def test_unloaded_module_isolation_order_and_single_run_per_round(
        self,
    ) -> None:
        """未载入模块的维护钩子绝不执行；已载入模块按载入序各执行一次，动态注册即时生效"""
        inner = Toy()
        outer = Toy()
        unloaded = Toy()
        trace: list[str] = []

        @unloaded.on_commit(char_keys=("k",), global_keys=("g",), roster=True)
        def never_run(
            _b: core.GameState, after: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            trace.append("unloaded")
            return after

        @inner.on_commit(char_keys=("k",), global_keys=("g",), roster=True)
        def run_inner(
            _b: core.GameState, after: core.GameState, delta: core.CommitDelta
        ) -> core.GameState:
            trace.append("inner")
            self.assertEqual(delta.char_keys, {"k": frozenset({"a"})})
            self.assertEqual(delta.global_keys, frozenset({"g"}))
            self.assertEqual(delta.roster_touched, frozenset({"b"}))
            return core.with_value(after, None, "seq", ("inner",))

        @outer.on_commit(global_keys=("g",))
        def run_outer(
            _b: core.GameState, after: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            trace.append("outer")
            prev = after.data.get("seq", ())
            assert isinstance(prev, tuple)
            return core.with_value(after, None, "seq", (*prev, "outer"))

        base = game(0, {"a": 10}, {"a": {"k": 0}})
        core.load((inner.module, outer.module))
        out = core.preview(
            base,
            (
                core.StateChange("a", "k", 0, 1),
                core.StateChange(None, "g", None, 2),
                core.AddCharacter("b"),
            ),
        )
        self.assertEqual(trace, ["inner", "outer"])
        self.assertEqual(core.value(out, None, "seq"), ("inner", "outer"))

        @outer.on_commit(global_keys=("dyn",))
        def dynamic_hook(
            _b: core.GameState, after: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            trace.append("dynamic")
            return core.with_value(after, None, "dyn_seen", True)

        out2 = core.preview(base, (core.StateChange(None, "dyn", None, 1),))
        self.assertEqual(trace, ["inner", "outer", "dynamic"])
        self.assertTrue(core.value(out2, None, "dyn_seen"))

    def test_validation_and_contract_errors(self) -> None:
        """空监听、字符串参数、非 GameState 返回与改写时钟均立即报错"""
        with self.assertRaises(ValueError):
            core.on_commit()
        with self.assertRaises(TypeError):
            core.on_commit(char_keys="not_iterable_of_keys")
        with self.assertRaises(TypeError):
            core.on_commit(global_keys="not_iterable_of_keys")

        bad_ret = Toy()

        @bad_ret.on_commit(global_keys=("x",))
        def returns_none(
            _b: core.GameState, _a: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            return cast(core.GameState, None)

        core.load((bad_ret.module,))
        with self.assertRaisesRegex(RuntimeError, "returned None"):
            core.preview(
                game(0, {"a": 1}), (core.StateChange(None, "x", None, 1),)
            )

        bad_clock = Toy()

        @bad_clock.on_commit(global_keys=("x",))
        def mutates_clock(
            _b: core.GameState, after: core.GameState, _d: core.CommitDelta
        ) -> core.GameState:
            return replace(after, clock=after.clock + 1)

        core.load((bad_clock.module,))
        with self.assertRaisesRegex(RuntimeError, "changed the clock"):
            core.preview(
                game(0, {"a": 1}), (core.StateChange(None, "x", None, 1),)
            )

    def test_commit_delta_cause_propagation_and_router_parity(self) -> None:
        """验证 action_start/action_end/event/time_elapse/direct 精确传播及 Rust/Python 路由等价"""
        default_delta = core.CommitDelta({}, frozenset(), frozenset())
        self.assertEqual(default_delta.cause, "direct")
        with self.assertRaises(FrozenInstanceError):
            cast(Any, default_delta).cause = "event"

        def run_sequence() -> list[tuple[core.CommitCause, object]]:
            toy = Toy()
            mark = toy.name("mark")
            seen: list[tuple[core.CommitCause, object]] = []
            picked = [False]
            elapsed_once = [False]

            @toy.on_commit(global_keys=(mark,))
            def record(
                _b: core.GameState,
                after: core.GameState,
                delta: core.CommitDelta,
            ) -> core.GameState:
                seen.append((delta.cause, after.data.get(mark)))
                return after

            @toy.action("Work")
            def work(_act: core.Action) -> core.Effects:
                cur = core.state()
                core.preview(
                    cur,
                    (
                        core.StateChange(
                            None, mark, cur.data.get(mark), "inner_preview"
                        ),
                    ),
                )
                return (
                    core.StateChange(None, mark, cur.data.get(mark), "started"),
                )

            @core.action_end(work)
            @toy.own
            def work_end(_act: core.Action) -> core.Effects:
                cur = core.state()
                return (
                    core.StateChange(None, mark, cur.data.get(mark), "ended"),
                )

            @toy.event("Ping", lambda g: "go" if g.data.get("ping") else None)
            def on_ping(_v: str) -> core.Effects:
                cur = core.state()
                return (
                    core.StateChange(None, "ping", True, False),
                    core.StateChange(None, mark, cur.data.get(mark), "ev"),
                )

            @toy.input_hook(core.pick_next_action)
            def pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
                if not picked[0]:
                    picked[0] = True
                    return core.Intercept(core.new_action(work, who, 2))
                return (who,)

            @toy.output_hook(core.time_elapse)
            def on_elapse(
                result: tuple[int, core.Effects],
            ) -> tuple[int, core.Effects]:
                end, effects = result
                if not elapsed_once[0]:
                    elapsed_once[0] = True
                    cur = core.state()
                    return (
                        end,
                        (
                            *effects,
                            core.StateChange(
                                None, mark, cur.data.get(mark), "elapsed"
                            ),
                        ),
                    )
                return result

            init = core.with_value(game(0, {"a": 0}), None, "ping", True)
            core.load((toy.module,))
            core.reset_state(init)

            core.preview(init, (core.StateChange(None, mark, None, "preview"),))
            synced_after = core.with_value(init, None, mark, "snapshot")
            core.sync_snapshot(init, synced_after, {("g", mark)}, set())
            core._loop_calls(
                core.apply_effects,
                (core.StateChange(None, mark, None, "direct_apply"),),
            )
            core.reset_state(init)

            for _ in range(4):
                core.step()
            return seen

        rust_seen = run_sequence()
        with mock.patch.object(core._commit_hooks, "_router", None):
            py_seen = run_sequence()

        expected: list[tuple[core.CommitCause, object]] = [
            ("direct", "preview"),
            ("direct", "snapshot"),
            ("direct", "direct_apply"),
            ("event", "ev"),
            ("direct", "inner_preview"),
            ("action_start", "started"),
            ("time_elapse", "elapsed"),
            ("action_end", "ended"),
        ]
        self.assertEqual(rust_seen, expected)
        self.assertEqual(py_seen, expected)
