"""
内核调度器规则变更探测与重入安全测试
====================================
验证 Change 规则在改写其他角色行动、输入/输出钩子改写目标角色、等长替换角色表、
嵌套重入规则调用、返回旧快照与异常退出时的调度器一致性，以及纯数据规则零重建。
"""

import time
from dataclasses import replace
from unittest import mock

from Script.Kernel import core, scheduler, state
from tests.fast.kernel_toys import KernelTestCase, Toy, flag, game


def _make_rule_world(n_chars: int, action_name: str) -> core.GameState:
    chars_mut = core.EMPTY_CHARACTERS.mutate()
    for idx in range(n_chars):
        who = f"c{idx:04d}"
        chars_mut[who] = core.Character(
            core.Action(who, action_name, None, 0, 1 + (idx % 11)),
            core.EMPTY_DATA,
        )
    return core.GameState(0, chars_mut.finish(), core.EMPTY_DATA)


class SchedulerRuleDeltaTest(KernelTestCase):
    """覆盖 Change 规则与钩子在调度器中的边界与重入正确性"""

    def test_rule_mutating_other_character_action_resyncs_scheduler(
        self,
    ) -> None:
        """角色 a 的规则改动角色 b 的行动后再调用 with_value，调度器仍可靠重建"""
        toy = Toy()
        picked: list[tuple[str, int]] = []

        @toy.rule("cross")
        def cross(g: core.GameState, ch: core.Change) -> core.GameState:
            b_act = g.characters["b"].action
            g2 = core.with_action(g, "b", replace(b_act, duration=1))
            return core.with_value(g2, ch.who, ch.key, ch.operand)

        @toy.event("fire", flag("go"))
        def fire(who: str) -> core.Effects:
            return (
                core.StateChange(who, "go", True, False),
                core.Change("a", toy.name("cross"), "set", 1),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(core.idle, who, 50))

        self.start(game(0, {"a": 10, "b": 10}, {"a": {"go": True}}), toy)
        for _ in range(5):
            core.step()
        self.assertEqual(picked, [("b", 1), ("a", 10)])

    def test_input_and_output_hooks_rewriting_target_action_resync(
        self,
    ) -> None:
        """input_hook 改写 who 或 output_hook 改写行动时，调度器均不会失步"""
        toy = Toy()
        picked: list[tuple[str, int]] = []

        @toy.rule("redir")
        def redir(g: core.GameState, ch: core.Change) -> core.GameState:
            assert ch.who is not None
            act = g.characters[ch.who].action
            return core.with_action(g, ch.who, replace(act, duration=1))

        @toy.input_hook(redir)
        def rewrite_who(
            g: core.GameState, ch: core.Change
        ) -> tuple[core.GameState, core.Change]:
            return (g, replace(ch, who="b"))

        @toy.rule("wrap")
        def wrap(g: core.GameState, ch: core.Change) -> core.GameState:
            return core.with_value(g, ch.who, ch.key, ch.operand)

        @toy.output_hook(wrap)
        def mutate_out(res: core.GameState) -> core.GameState:
            c_act = res.characters["c"].action
            return core.with_action(res, "c", replace(c_act, duration=2))

        @toy.event("fire", flag("go"))
        def fire(who: str) -> core.Effects:
            return (
                core.StateChange(who, "go", True, False),
                core.Change("a", toy.name("redir"), "set", 1),
                core.Change("a", toy.name("wrap"), "set", 2),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(core.idle, who, 50))

        self.start(
            game(0, {"a": 10, "b": 10, "c": 10}, {"a": {"go": True}}), toy
        )
        for _ in range(7):
            core.step()
        self.assertEqual(picked, [("b", 1), ("c", 2), ("a", 10)])

    def test_rule_swapping_characters_preserving_len_resyncs_cleanly(
        self,
    ) -> None:
        """规则在单次返回中删 b 添 c 保持角色总数不变时，推进时钟不报 KeyError 且调度 c"""
        toy = Toy()
        picked: list[tuple[str, int]] = []

        @toy.rule("swap")
        def swap(g: core.GameState, ch: core.Change) -> core.GameState:
            new_c = core.Character(
                core.Action("c", core.idle.name, None, g.clock, 8),
                core.EMPTY_DATA,
            )
            chars = g.characters.delete("b").set("c", new_c)
            return replace(g, characters=chars)

        @toy.event("fire", flag("go"))
        def fire(who: str) -> core.Effects:
            return (
                core.StateChange(who, "go", True, False),
                core.Change("a", toy.name("swap"), "set", 1),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(core.idle, who, 50))

        self.start(game(0, {"a": 15, "b": 5}, {"a": {"go": True}}), toy)
        for _ in range(5):
            core.step()
        self.assertEqual(picked, [("c", 8), ("a", 15)])

    def test_reentrant_preview_rule_preserves_and_invalidates_soundly(
        self,
    ) -> None:
        """规则内重入 preview：纯数据变更保持零重建，含打断再改数据必须触发重建"""
        toy = Toy()
        picked: list[tuple[str, int]] = []

        @toy.rule("inner")
        def inner(g: core.GameState, ch: core.Change) -> core.GameState:
            return core.with_value(g, ch.who, ch.key, ch.operand)

        @toy.rule("outer_pure")
        def outer_pure(g: core.GameState, ch: core.Change) -> core.GameState:
            return core.preview(
                g, (core.Change("b", toy.name("inner"), "set", ch.operand),)
            )

        @toy.rule("outer_mut")
        def outer_mut(g: core.GameState, ch: core.Change) -> core.GameState:
            return core.preview(
                g,
                (
                    core.Interrupt("b"),
                    core.Change("a", toy.name("inner"), "set", ch.operand),
                ),
            )

        @toy.event("step_pure", flag("p"))
        def step_pure(who: str) -> core.Effects:
            return (
                core.StateChange(who, "p", True, False),
                core.Change("a", toy.name("outer_pure"), "set", 7),
            )

        @toy.event("step_mut", flag("m"))
        def step_mut(who: str) -> core.Effects:
            return (
                core.StateChange(who, "m", True, False),
                core.Change("a", toy.name("outer_mut"), "set", 9),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(core.idle, who, 50))

        self.start(
            game(0, {"a": 10, "b": 10}, {"a": {"p": True, "m": False}}), toy
        )
        rebuilds = 0
        orig_rebuild = scheduler.ActionScheduler.rebuild

        def count_rebuild(
            inst: scheduler.ActionScheduler,
            g: core.GameState,
            ends: set[str],
        ) -> None:
            nonlocal rebuilds
            rebuilds += 1
            orig_rebuild(inst, g, ends)

        with mock.patch.object(
            scheduler.ActionScheduler, "rebuild", count_rebuild
        ):
            core.step()
            self.assertEqual(rebuilds, 0)
            self.assertEqual(
                core.value(core.state(), "b", toy.name("inner")), 7
            )

        self.start(
            game(0, {"a": 10, "b": 10}, {"a": {"p": False, "m": True}}), toy
        )
        core.step()
        core.step()
        self.assertEqual(picked, [("b", 0)])

    def test_rule_returning_cached_state_or_raising_stays_sound(self) -> None:
        """规则返回早期缓存状态会重建调度器，规则抛错后谱系栈不泄漏"""
        toy = Toy()
        saved: list[core.GameState] = []
        picked: list[tuple[str, int]] = []

        @toy.rule("restore")
        def restore(g: core.GameState, ch: core.Change) -> core.GameState:
            if ch.op == "boom":
                raise RuntimeError("rule failed")
            return saved[0]

        @toy.event("do_restore", flag("go"))
        def do_restore(who: str) -> core.Effects:
            return (
                core.StateChange(who, "go", True, False),
                core.Change("a", toy.name("restore"), "restore", 1),
            )

        @toy.event("do_boom", flag("boom"))
        def do_boom(who: str) -> core.Effects:
            return (
                core.StateChange(who, "boom", True, False),
                core.Change("a", toy.name("restore"), "boom", 1),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(core.idle, who, 50))

        cached = core.with_value(
            game(0, {"a": 10, "b": 2}, {"a": {"go": False, "boom": False}}),
            "a",
            "tag",
            1,
        )
        saved.append(cached)
        self.start(
            game(0, {"a": 10, "b": 20}, {"a": {"go": True, "boom": False}}), toy
        )
        core.step()
        core.step()
        core.step()
        self.assertEqual(picked, [("b", 2)])

        self.start(game(0, {"a": 10}, {"a": {"go": False, "boom": True}}), toy)
        with self.assertRaisesRegex(RuntimeError, "rule failed"):
            core.step()
        self.assertEqual(state._data_only_frames, [])

    def test_pure_data_rules_zero_rebuilds_and_sublinear_scaling(self) -> None:
        """纯数据规则（with_value/with_data/StateBatch 及重定向 who）零重建且维持亚线性缩放"""
        toy = Toy()

        @toy.rule("val")
        def val_rule(g: core.GameState, ch: core.Change) -> core.GameState:
            g1 = core.with_value(g, ch.who, ch.key, ch.operand)
            g2 = core.with_data(g1, {"last": ch.who})
            batch = core.StateBatch(g2)
            batch.set_value(ch.who, "seen", True)
            return batch.finish()

        @toy.input_hook(val_rule)
        def redirect_pure(
            g: core.GameState, ch: core.Change
        ) -> tuple[core.GameState, core.Change]:
            if ch.op == "redir":
                return (g, replace(ch, who="b"))
            return (g, ch)

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            return (core.Change(act.who, toy.name("val"), "set", act.start),)

        seq = [0]

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seq[0] += 1
            return core.Intercept(core.new_action(work, who, 1 + (seq[0] % 7)))

        @toy.event("redir_ev", flag("go"))
        def redir_ev(who: str) -> core.Effects:
            return (
                core.StateChange(who, "go", True, False),
                core.Change("a", toy.name("val"), "redir", 42),
            )

        self.start(game(0, {"a": 5, "b": 8}, {"a": {"go": True}}), toy)
        rebuilds = 0
        orig_rebuild = scheduler.ActionScheduler.rebuild

        def count_rebuild(
            inst: scheduler.ActionScheduler,
            g: core.GameState,
            ends: set[str],
        ) -> None:
            nonlocal rebuilds
            rebuilds += 1
            orig_rebuild(inst, g, ends)

        with mock.patch.object(
            scheduler.ActionScheduler, "rebuild", count_rebuild
        ):
            core.step()
            self.assertEqual(core.value(core.state(), "b", toy.name("val")), 42)
            for _ in range(9):
                core.step()
            self.assertEqual(rebuilds, 0)

        def measure(n_chars: int, steps: int) -> float:
            init = _make_rule_world(n_chars, work.name)
            seq[0] = 0
            self.start(init, toy)
            for _ in range(50):
                core.step()
            seq[0] = 0
            core.reset_state(init)
            t0 = time.process_time()
            for _ in range(steps):
                core.step()
            return time.process_time() - t0

        c20, c200 = measure(20, 300), measure(200, 300)
        self.assertLess(
            c200 / max(c20, 1e-6), 3.0, f"n20={c20:.6f}s n200={c200:.6f}s"
        )
