# -*- coding: UTF-8 -*-
"""
内核实时 World + Journal 运行时与增量快照单元测试
================================================
验证 incremental_snapshot 脏行重建与位级一致、实时 World 生命周期等价、三条护栏、
步异常回滚、pick 内 reset_state（_PickAborted）、on_world_commit 与 world_trigger。
"""

from collections.abc import Callable, Mapping
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import _world_codec, core, journal, schema, world as kworld
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _try_setitem(target: Any, key: Any, value: Any) -> None:
    target[key] = value


def _record_ro(fn: Callable[[], object], out: list[str], tag: str) -> None:
    try:
        fn()
    except core.ReadOnlyViolationError:
        out.append(tag)


def _build_test_schema() -> schema.Schema:
    reg = schema.Schema()
    reg.declare_scalar("c.hp", "character", schema.Int(10))
    reg.declare_struct(
        "c.box", "character", {"x": schema.Int(0), "flag": schema.Bool(False)}
    )
    reg.declare_family("c.fam", "character", schema.Int(0))
    reg.declare_bag("c.bag", "character", default=None)
    reg.declare_scalar("g.tick", "global", schema.Int(0))
    return reg


class KernelWorldRuntimeTest(KernelTestCase):
    """覆盖增量快照、实时 World 同步、三条护栏、回滚、on_world_commit 与 world_trigger"""

    def test_incremental_snapshot_dirty_rows_and_parity(self) -> None:
        """验证 incremental_snapshot 仅重建脏行、保留 index 且跨回滚/投机/增删位级一致"""
        w = kworld.World(_build_test_schema(), clock=5)
        r_a, r_b = w.add_character("a"), w.add_character("b")
        w.add_character("c")
        hp = w.layout.character.column_index[("c.hp", None)]
        w.set_col(r_a, hp, 100)
        w.set_col(r_b, hp, 200)
        w.set_table(None, "g.tick", 7)
        e0 = w.bump_epoch()
        idx = core.frozen_data({"idx_k": 42})
        raw = w.to_game_state()
        s0 = core.GameState(raw.clock, raw.characters, raw.data, idx)
        rebuilt: list[tuple[bool, int]] = []
        orig = _world_codec.build_row_data

        def spy(store: Any, row: int) -> core.StateData:
            rebuilt.append((store is w._global_store, row))
            return orig(store, row)

        with mock.patch.object(_world_codec, "build_row_data", spy):
            self.assertIs(w.incremental_snapshot(s0, e0), s0)
            self.assertEqual(rebuilt, [])
            w.set_col(r_a, hp, 111)
            s1 = w.incremental_snapshot(s0, e0)
            self.assertEqual(rebuilt, [(False, r_a)])
            self.assertEqual((s1, s1.index), (w.to_game_state(), idx))

            rebuilt.clear()
            e1 = w.bump_epoch()
            act_b = core.Action("b", core.idle.name, None, 5, 3)
            w.set_action("b", act_b)
            s2 = w.incremental_snapshot(s1, e1)
            self.assertEqual(rebuilt, [])
            self.assertEqual(s2, w.to_game_state())
            self.assertEqual(s2.characters["b"].action, act_b)

            e2 = w.bump_epoch()
            with w.speculate():
                w.set_col(r_b, hp, 999)
                w.remove_character("c")
                w.add_character("d")
                w.set_table(None, "g.tick", 99)
            s3 = w.incremental_snapshot(s2, e2)
            self.assertEqual((s3, s3, s3.index), (w.to_game_state(), s2, idx))

            e3 = w.bump_epoch()
            with w.transaction():
                w.remove_character("c")
                w.set_col(w.add_character("d"), hp, 333)
                w.set_clock(12)
            s4 = w.incremental_snapshot(s3, e3)
            self.assertNotIn("c", s4.characters)
            self.assertEqual(s4, w.to_game_state())
            self.assertEqual(s4.characters["d"].data["c.hp"], 333)
            self.assertEqual((s4.clock, s4.index), (12, idx))

    def test_live_world_parity_across_step_lifecycle_and_effects(self) -> None:
        """验证纯 Python 循环中 reset/start/end/time_elapse/全类效果与实时 World 一致"""
        with mock.patch.object(core, "_engine", None):
            toy = Toy()
            score_k, note_k, n = toy.name("score"), toy.name("note"), [0]

            @toy.rule("score")
            def apply_score(
                g: core.GameState, ch: core.Change
            ) -> core.GameState:
                cur = core.value(g, ch.who, ch.key)
                base = cur if isinstance(cur, int) else 0
                delta = ch.operand if isinstance(ch.operand, int) else 0
                return core.with_value(g, ch.who, ch.key, base + delta)

            @toy.action("Work")
            def work(act: core.Action) -> core.Effects:
                n[0] += 1
                if n[0] == 1:
                    return (
                        core.StateChange(act.who, note_k, None, "started"),
                        core.Change(act.who, score_k, "add", 5),
                        core.AddCharacter("c", {note_k: "newbie"}),
                    )
                if n[0] == 2:
                    return (
                        core.Interrupt("b"),
                        core.StateChange(None, "g_flag", None, {"k": (1, 2)}),
                    )
                return (core.RemoveCharacter("c"),) if n[0] == 3 else ()

            core.action_end(work)(
                toy.own(lambda act: (core.Change(act.who, score_k, "add", 1),))
            )
            toy.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(
                    core.new_action(work, who, 2)
                    if who == "a"
                    else core.new_action(core.idle, who, 5)
                )
            )

            @toy.input_hook(core.time_elapse)
            def _elapse(
                start: int, end: int
            ) -> tuple[int, int] | core.Intercept[core.Effects]:
                cur = core.value(core.state(), None, "elapsed")
                base = cur if isinstance(cur, int) else 0
                return core.Intercept(
                    (
                        core.StateChange(
                            None, "elapsed", cur, base + (end - start)
                        ),
                    )
                )

            self.start(game(0, {"a": 0, "b": 4}), toy)
            self.assertEqual(core.world().to_game_state(), core.state())
            for _ in range(10):
                core.step()
                self.assertEqual(core.world().to_game_state(), core.state())
                self.assertEqual(core.clock(), core.state().clock)
            self.assertGreater(core.clock(), 0)
            self.assertNotIn("c", core.state().characters)
            self.assertEqual(core.world().get_table("a", note_k), "started")

    def test_three_guardrails_live_inside_core_step(self) -> None:
        """验证三条 Python 防呆护栏在 core.step() 的只读阶段、冷读取与视图失效中生效"""
        with mock.patch.object(core, "_engine", None):
            toy = Toy()
            views: list[core.ReadOnlyWorldView] = []
            ro_hits: list[str] = []
            cold_hits: list[str] = []
            clock_stale = [False]

            @toy.input_hook(core.pick_next_action)
            def _pick(who: str) -> core.Intercept[core.Action]:
                v = core.read_only_world()
                views.append(v)
                _record_ro(
                    lambda: core.world().set_table(who, "x", 1), ro_hits, "pick"
                )
                cold = v.get_table(None, "cold_bag")
                assert isinstance(cold, Mapping)
                try:
                    _try_setitem(cold, "hack", 1)
                except TypeError:
                    cold_hits.append("cold")
                return core.Intercept(core.new_action(core.idle, who, 3))

            @toy.input_hook(core.clamp_time_elapse)
            def _clamp(start: int, end: int) -> tuple[int, int]:
                views.append(core.read_only_world())
                _record_ro(
                    lambda: core.world().set_clock(start + 1), ro_hits, "clamp"
                )
                return (start, end)

            @toy.input_hook(core.time_elapse)
            def _elapse(start: int, end: int) -> tuple[int, int]:
                if views:
                    try:
                        _ = views[-1].clock
                    except core.StaleViewError:
                        clock_stale[0] = True
                return (start, end)

            def _wt_check(v: core.ReadOnlyWorldView) -> None:
                views.append(v)
                _record_ro(
                    lambda: core.world().set_table(None, "x", 1), ro_hits, "wt"
                )
                return None

            core.event(
                toy.name("RoCheck"),
                lambda _g: None,
                world_trigger=_wt_check,
                read_clock=True,
            )(toy.own(lambda _d: ()))

            base = game(0, {"a": 0})
            self.start(
                core.GameState(
                    base.clock,
                    base.characters,
                    Map({"cold_bag": Map({"nested": (1, 2)})}),
                ),
                toy,
            )
            core.step()
            self.assertTrue({"wt", "pick"}.issubset(ro_hits))
            self.assertEqual(cold_hits, ["cold"])
            for v in views:
                with self.assertRaises(core.StaleViewError):
                    _ = v.clock
            views.clear()
            core.step()
            self.assertTrue("clamp" in ro_hits and clock_stale[0])
            for v in views:
                with self.assertRaises(core.StaleViewError):
                    _ = v.character_keys()

    def test_step_rollback_restores_direct_world_writes(self) -> None:
        """验证步异常回滚通过 Journal 位级复原直接 core.world() 写入并令捕获视图失效"""
        with mock.patch.object(core, "_engine", None):
            toy = Toy()
            captured: list[core.ReadOnlyWorldView] = []
            should_fail = [True]

            @toy.action("Mutate")
            def mutate(act: core.Action) -> core.Effects:
                w = core.world()
                captured.append(core.read_only_world())
                w.set_table(act.who, "direct_k", 777)
                w.set_table(None, "direct_g", "changed")
                w.add_character("ghost")
                if should_fail[0]:
                    raise RuntimeError("boom after direct write")
                return ()

            toy.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(core.new_action(mutate, who, 1))
            )
            self.start(game(0, {"a": 0}, {"a": {"direct_k": 1}}), toy)
            before = core.state()
            with self.assertRaisesRegex(RuntimeError, "boom"):
                core.step()
            self.assertEqual(core.state(), before)
            self.assertEqual(core.world().to_game_state(), before)
            self.assertFalse(core.world().has_character("ghost"))
            self.assertEqual(core.world().get_table("a", "direct_k"), 1)
            with self.assertRaises(core.StaleViewError):
                _ = captured[0].clock

            should_fail[0] = False
            core.step()
            self.assertEqual(core.world().to_game_state(), core.state())
            self.assertTrue(core.world().has_character("ghost"))
            self.assertEqual(core.state().characters["a"].data["direct_k"], 777)
            self.assertEqual(core.state().data["direct_g"], "changed")

    def test_reset_state_inside_pick_aborts_and_replaces_world(self) -> None:
        """验证 pick 内调用 reset_state 不触发只读报错，替换新 World 并使旧视图过期"""
        with mock.patch.object(core, "_engine", None):
            toy = Toy()
            old_views: list[core.ReadOnlyWorldView] = []
            reloaded = game(99, {"x": 105}, {"x": {"tag": "loaded"}})

            @toy.input_hook(core.pick_next_action)
            def _pick(who: str) -> core.Intercept[core.Action]:
                old_views.append(core.read_only_world())
                core.reset_state(reloaded, {"reason": "load_save"})
                return core.Intercept(core.new_action(core.idle, who, 1))

            self.start(game(0, {"a": 0}), toy)
            core.step()
            self.assertEqual(core.state(), reloaded)
            self.assertEqual(core.world().to_game_state(), reloaded)
            self.assertEqual(
                (core.world().read_only_depth, core.clock()), (0, 99)
            )
            with self.assertRaises(core.StaleViewError):
                _ = old_views[0].clock
            core.world().set_table("x", "writable_after_abort", True)
            self.assertTrue(
                core.state().characters["x"].data["writable_after_abort"]
            )

    def test_on_world_commit_lifecycle_and_filtering(self) -> None:
        """验证 on_world_commit 随 load/unload 启停、按表名与名册过滤并交付准确 feed"""
        with mock.patch.object(core, "_engine", None):
            toy_a, toy_b = Toy(), Toy()
            watched_k, other_k = toy_a.name("watched"), toy_a.name("other")
            seen_a: list[tuple[int, frozenset[str], core.CommitCause]] = []
            seen_b: list[str] = []
            seen_roster: list[frozenset[str]] = []

            @core.on_world_commit(tables=(watched_k,))
            @toy_a.own
            def _on_w(
                _w: core.World,
                feed: tuple[tuple[int, int, int], ...],
                roster: frozenset[str],
                cause: core.CommitCause,
            ) -> None:
                self.assertGreater(len(feed), 0)
                seen_a.append((len(feed), roster, cause))

            @core.on_world_commit(roster=True)
            @toy_a.own
            def _on_r(
                _w: core.World,
                feed: tuple[tuple[int, int, int], ...],
                roster: frozenset[str],
                _c: core.CommitCause,
            ) -> None:
                self.assertTrue(
                    any(sc == journal.SCOPE_ROSTER for sc, _, _ in feed)
                )
                seen_roster.append(roster)

            core.on_world_commit(tables=(watched_k,))(
                toy_b.own(lambda *_args: seen_b.append("ran"))
            )
            idx = [0]

            @toy_a.action("Act")
            def act_fn(act: core.Action) -> core.Effects:
                idx[0] += 1
                if idx[0] == 1:
                    return (core.StateChange(act.who, other_k, None, 1),)
                if idx[0] == 2:
                    return (core.StateChange(act.who, watched_k, None, 2),)
                return (core.AddCharacter("b"),)

            toy_a.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(core.new_action(act_fn, who, 0))
            )
            self.start(game(0, {"a": 0}), toy_a)
            core.step()
            self.assertEqual((seen_a, seen_roster), ([], []))
            core.step()
            self.assertEqual(
                (len(seen_a), seen_a[0][2], seen_roster, seen_b),
                (1, "action_start", [], []),
            )
            core.step()
            self.assertEqual((seen_roster, seen_b), ([frozenset({"b"})], []))
            core.unload()
            self.assertFalse(core._world_commit_hooks.has_loaded())

    def test_world_trigger_deps_priority_still_true_and_hook_fallback(
        self,
    ) -> None:
        """验证 world_trigger 静态依赖跳过、优先级/order_key、EventStillTrue 与钩子回退"""
        with mock.patch.object(core, "_engine", None):
            toy, hook_toy = Toy(), Toy()
            hp_k, noise_k = toy.name("hp"), toy.name("noise")
            evals: list[tuple[str, str | None]] = []
            fired: list[str] = []
            legacy_hits: list[str] = []

            def wt_high(v: core.ReadOnlyWorldView, who: str) -> str | None:
                evals.append(("high", who))
                val = v.get_table(who, hp_k)
                return who if isinstance(val, int) and val < 5 else None

            def legacy_high(g: core.GameState, who: str) -> str | None:
                legacy_hits.append(f"legacy:{who}")
                val = g.characters[who].data.get(hp_k)
                return who if isinstance(val, int) and val < 5 else None

            @core.event(
                toy.name("LowHp"),
                legacy_high,
                scope="per-protagonist",
                order_key=int,
                priority=10,
                world_trigger=wt_high,
                read_tables=(hp_k,),
            )
            @toy.own
            def on_low_hp(who: str) -> core.Effects:
                fired.append(f"high:{who}")
                cur = core.value(core.state(), who, hp_k)
                return (core.StateChange(who, hp_k, cur, 10),)

            @core.event(
                toy.name("GlobalArm"),
                lambda _g: None,
                priority=1,
                world_trigger=lambda v: (
                    evals.append(("low", None)),
                    "go" if v.get_table(None, "arm") else None,
                )[1],
                read_tables=("arm",),
            )
            @toy.own
            def _on_arm(_d: str) -> core.Effects:
                fired.append("low")
                return (core.StateChange(None, "arm", True, False),)

            @toy.action("Noise")
            def noise(act: core.Action) -> core.Effects:
                cur = core.value(core.state(), act.who, noise_k)
                nxt = (cur if isinstance(cur, int) else 0) + 1
                return (core.StateChange(act.who, noise_k, cur, nxt),)

            toy.input_hook(core.pick_next_action)(
                lambda who: core.Intercept(core.new_action(noise, who, 1))
            )
            self.start(
                core.with_value(
                    game(
                        0, {"10": 0, "2": 5}, {"10": {hp_k: 1}, "2": {hp_k: 1}}
                    ),
                    None,
                    "arm",
                    True,
                ),
                toy,
            )
            for _ in range(3):
                core.step()
            self.assertEqual(
                (fired, legacy_hits), (["high:2", "high:10", "low"], [])
            )
            evals.clear()
            core.step()
            self.assertEqual(evals, [])

            hook_toy.output_hook(core.trigger(on_low_hp))(lambda res: res)
            core.load((toy.module, hook_toy.module))
            core.reset_state(game(0, {"2": 5}, {"2": {hp_k: 1}}))
            core.step()
            self.assertIn("legacy:2", legacy_hits)

            stuck_toy = Toy()
            core.event(
                stuck_toy.name("StuckWT"),
                lambda _g: None,
                world_trigger=lambda v: (
                    "stuck" if v.get_table(None, "s") else None
                ),
                read_tables=("s",),
            )(stuck_toy.own(lambda _d: ()))
            s_init = core.with_value(game(0, {"a": 5}), None, "s", True)
            self.start(s_init, stuck_toy)
            with self.assertRaises(core.EventStillTrue):
                core.step()
            self.assertEqual(core.world().to_game_state(), s_init)
