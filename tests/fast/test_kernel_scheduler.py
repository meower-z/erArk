"""
内核最小堆调度器语义与规模缩放测试
==================================
验证离散事件最小堆的纯字符串字典序、版本号懒删除、运行时上下文隔离、
异常回滚/换态重建以及 N=20 vs N=200 亚线性规模缩放回归锁。
"""

import dataclasses
import time

from immutables import Map

from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy, flag, game


def _noop(act: core.Action) -> core.Effects:
    return ()


def _char(
    who: str,
    act_id: str,
    dur: int,
    start: int = 0,
    data: core.StateData = core.EMPTY_DATA,
) -> core.Character:
    return core.Character(core.Action(who, act_id, None, start, dur), data)


def _record_end(
    toy: Toy, act_start: core.Start, out: list[tuple[str, str, int]]
) -> None:
    def on_end(act: core.Action) -> core.Effects:
        out.append(("end", act.who, core.instant()[0]))
        return ()

    core.action_end(act_start)(toy.own(on_end))


def _make_scaling_world(n_chars: int, action_name: str) -> core.GameState:
    chars_mut = core.EMPTY_CHARACTERS.mutate()
    for idx in range(n_chars):
        who = f"c{idx:04d}"
        chars_mut[who] = _char(who, action_name, 1 + (idx % 11))
    return core.GameState(0, chars_mut.finish(), core.EMPTY_DATA)


class SchedulerOrderAndTieBreakTest(KernelTestCase):
    """堆调度顺序与纯字符串字典序平手规则"""

    def test_pure_string_lex_tie_break_for_end_and_pick(self) -> None:
        """同时到期时收尾与选行动均严格按角色键字符串字典序，无数字解析且无 0 号特例"""
        toy = Toy()
        trace: list[tuple[str, str, int]] = []
        work = toy.action("Work")(_noop)
        rest = toy.action("Rest")(_noop)
        _record_end(toy, work, trace)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            trace.append(("pick", who, core.instant()[0]))
            return core.Intercept(core.new_action(rest, who, 50))

        keys = ("z", "10", "2", "0", "#first", "a", "B")
        chars = Map({who: _char(who, work.name, 5) for who in keys})
        self.start(core.GameState(0, chars), toy)
        for _ in range(1 + len(keys) * 2):
            core.step()
        expected = sorted(keys)
        self.assertEqual(expected, ["#first", "0", "10", "2", "B", "a", "z"])
        self.assertEqual(
            trace,
            [("end", who, 5) for who in expected]
            + [("pick", who, 5) for who in expected],
        )

    def test_future_heap_advances_to_each_earliest_end(self) -> None:
        """不同结束时刻的角色依次按最早结束分钟推进，带结束函数者总先于选行动"""
        toy = Toy()
        trace: list[tuple[str, str, int]] = []
        work = toy.action("Work")(_noop)
        long_act = toy.action("Long")(_noop)
        _record_end(toy, work, trace)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            trace.append(("pick", who, core.instant()[0]))
            return core.Intercept(core.new_action(long_act, who, 100))

        chars = Map(
            {
                "c": _char("c", work.name, 12),
                "b": _char("b", core.idle.name, 5),
                "a": _char("a", work.name, 5),
                "d": _char("d", core.idle.name, 9),
            }
        )
        self.start(core.GameState(0, chars), toy)
        for _ in range(9):
            core.step()
        self.assertEqual(
            trace,
            [
                ("end", "a", 5),
                ("pick", "a", 5),
                ("pick", "b", 5),
                ("pick", "d", 9),
                ("end", "c", 12),
                ("pick", "c", 12),
            ],
        )


class SchedulerLazyDeletionTest(KernelTestCase):
    """版本号懒删除：打断、替换、增删角色与重复打断压缩"""

    def test_interrupt_invalidates_stale_future_entry(self) -> None:
        """打断长行动后立即在当前分钟收尾，后续时钟越过原结束时间时不再重复触发"""
        toy = Toy()
        ended: list[tuple[str, int, int, int, core.ActionStatus]] = []
        picked: list[tuple[str, int]] = []
        work = toy.action("Work")(_noop)
        hold = toy.action("Hold")(_noop)

        def end_work(act: core.Action) -> core.Effects:
            ended.append(
                (
                    act.who,
                    core.instant()[0],
                    act.duration,
                    act.elapsed,
                    act.status,
                )
            )
            return ()

        core.action_end(work)(toy.own(end_work))

        @toy.event("Cut", flag("cut"))
        def cut(who: str) -> core.Effects:
            return (
                core.StateChange(who, "cut", True, False),
                core.Interrupt("target"),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(hold, who, 40))

        @toy.input_hook(core.time_elapse)
        def trigger_cut(
            start: int, end: int
        ) -> tuple[int, int] | core.Intercept[core.Effects]:
            if end != 5:
                return (start, end)
            return core.Intercept(
                (core.StateChange("driver", "cut", False, True),)
            )

        chars = Map(
            {
                "driver": _char(
                    "driver", core.idle.name, 5, 0, Map({"cut": False})
                ),
                "target": _char("target", work.name, 20),
            }
        )
        self.start(core.GameState(0, chars), toy)
        for _ in range(10):
            core.step()
        self.assertEqual(
            ended, [("target", 5, 20, 5, core.ActionStatus.INTERRUPTED)]
        )
        self.assertEqual(picked[:2], [("driver", 5), ("target", 5)])
        self.assertGreater(core.world().clock, 20)

    def test_remove_and_readd_same_key_has_no_aba_collision(self) -> None:
        """移除角色后重新加入同名角色，原未来堆里的旧版本项不会在原结束时刻误触发"""
        toy = Toy()
        ended: list[tuple[str, str, int]] = []
        picked: list[tuple[str, int]] = []
        work = toy.action("Work")(_noop)
        _record_end(toy, work, ended)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(work, who, 50))

        @toy.input_hook(core.time_elapse)
        def churn(
            start: int, end: int
        ) -> tuple[int, int] | core.Intercept[core.Effects]:
            if end == 2:
                return core.Intercept((core.RemoveCharacter("x"),))
            if end == 4:
                return core.Intercept((core.AddCharacter("x"),))
            return (start, end)

        chars = Map(
            {
                "driver": _char("driver", core.idle.name, 2),
                "pacer": _char("pacer", core.idle.name, 4),
                "x": _char("x", work.name, 10),
            }
        )
        self.start(core.GameState(0, chars), toy)
        for _ in range(12):
            core.step()
        self.assertEqual(
            ended,
            [("end", "driver", 52), ("end", "pacer", 54), ("end", "x", 54)],
        )
        self.assertIn(("x", 4), picked)
        self.assertNotIn(("x", 10), picked)

    def test_repeated_interrupts_compact_heap_memory(self) -> None:
        """同一角色反复被打断超过压缩阈值时自动重建堆，不积累无限陈旧条目"""
        toy = Toy()
        interrupts = 0

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            return (
                (core.StateChange(act.who, "poke", False, True),)
                if interrupts < 80
                else ()
            )

        @toy.event("Poke", flag("poke"))
        def poke(who: str) -> core.Effects:
            nonlocal interrupts
            interrupts += 1
            return (
                core.StateChange(who, "poke", True, False),
                core.Interrupt("a"),
            )

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(work, who, 100))

        self.start(game(0, {"a": 0}, {"a": {"poke": False}}), toy)
        for _ in range(165):
            core.step()
        self.assertEqual(interrupts, 80)
        sched = core._context.scheduler
        self.assertLessEqual(
            len(sched._future) + len(sched._ready_end) + len(sched._ready_pick),
            64,
        )

    def test_removing_all_characters_raises_on_time_elapse(self) -> None:
        """移除最后一名角色后尝试时间流逝仍按原契约抛出 ValueError"""
        toy = Toy()

        @toy.event("Clear", flag("gone"))
        def clear(who: str) -> core.Effects:
            return (core.RemoveCharacter(who),)

        self.start(game(0, {"a": 10}, {"a": {"gone": True}}), toy)
        core.step()
        self.assertEqual(len(core.world().character_keys()), 0)
        with self.assertRaises(ValueError):
            core.step()


class SchedulerIsolationAndRecoveryTest(KernelTestCase):
    """运行时上下文隔离、换态重建、异常回滚与边缘状态恢复"""

    def test_gamestate_holds_no_scheduler_state(self) -> None:
        """不可变 GameState 仅含 clock、characters、data 与 index，不携带任何调度器字段"""
        names = tuple(f.name for f in dataclasses.fields(core.GameState))
        self.assertEqual(names, ("clock", "characters", "data", "index"))
        state = game(10, {"a": 15, "b": 20})
        self.start(state, Toy())
        self.assertEqual(core.world().snapshot_with_index(), state)
        self.assertEqual(hash(core.world().snapshot_with_index()), hash(state))

    def test_reset_and_step_exception_rollback_rebuild_cleanly(self) -> None:
        """reset_state 换入更早时钟世界、以及行动开始抛错回滚后，调度均完全一致"""
        toy = Toy()
        fail_once = [True]
        picked: list[tuple[str, int]] = []

        @toy.action("Fragile")
        def fragile(act: core.Action) -> core.Effects:
            if fail_once[0]:
                fail_once[0] = False
                raise RuntimeError("boom")
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append((who, core.instant()[0]))
            return core.Intercept(core.new_action(fragile, who, 7))

        self.start(game(50, {"z": 50, "m": 60}), toy)
        before = core.world().snapshot_with_index()
        with self.assertRaisesRegex(RuntimeError, "boom"):
            core.step()
        self.assertEqual(core.world().snapshot_with_index(), before)
        core.step()
        self.assertEqual(picked, [("z", 50), ("z", 50)])
        self.assertEqual(core.world().action("z").duration, 7)

        core.reset_state(game(5, {"b": 8, "a": 5}))
        picked.clear()
        for _ in range(3):
            core.step()
        self.assertEqual(picked, [("a", 5), ("b", 8)])

    def test_failed_apply_effects_batch_does_not_leak_added_character(
        self,
    ) -> None:
        """批次内 AddCharacter 之后触发异常回滚，调度器不会保留未提交的新角色"""
        toy = Toy()
        fail_once = [True]
        picked: list[str] = []

        @toy.event("BadAdd", flag("bad"))
        def bad_add(who: str) -> core.Effects:
            if fail_once[0]:
                fail_once[0] = False
                return (
                    core.AddCharacter("ghost"),
                    core.StateChange(who, "bad", "wrong_old", False),
                )
            return (core.StateChange(who, "bad", True, False),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append(who)
            return core.Intercept(core.new_action(core.idle, who, 5))

        self.start(game(0, {"a": 10}, {"a": {"bad": True}}), toy)
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.step()
        for _ in range(3):
            core.step()
        self.assertEqual(picked, ["a"])
        self.assertNotIn("ghost", core.world().character_keys())

    def test_backward_clock_elapse_and_late_action_end_rebuild(self) -> None:
        """clamp_time_elapse 拒绝时钟倒拨，调度器对时钟倒拨与延迟登记 action_end 自动重建"""
        toy = Toy()
        ended: list[str] = []
        jumped = [False]
        work = toy.action("Work")(_noop)

        @toy.input_hook(core.clamp_time_elapse)
        def rewind(
            start: int, end: int
        ) -> tuple[int, int] | core.Intercept[int]:
            if jumped[0]:
                return (start, end)
            jumped[0] = True
            return core.Intercept(start - 5)

        init = core.GameState(10, Map({"a": _char("a", work.name, 5, 10)}))
        self.start(init, toy)
        with self.assertRaisesRegex(RuntimeError, "clamp_time_elapse"):
            core.step()
        self.assertEqual(core.world().clock, 10)

        rewound, expired = core._context.scheduler.on_clock_change(
            init, dataclasses.replace(init, clock=5), core._ends
        )
        self.assertEqual((rewound.clock, expired), (5, []))
        core.reset_state(rewound)
        core.action_end(work)(
            toy.own(lambda act: (ended.append(act.who), ())[1])
        )
        core.step()
        self.assertEqual(core.world().clock, 15)
        core.step()
        self.assertEqual(ended, ["a"])


class SchedulerScalingTest(KernelTestCase):
    """调度器规模回归锁：验证单步调度不随角色数 N 线性退化"""

    def test_step_scheduling_scales_sublinearly_from_20_to_200_chars(
        self,
    ) -> None:
        """20 人与 200 人（10 倍规模）各跑 400 步，CPU 耗时比远低于线性增长"""
        toy = Toy()
        seq = [0]
        work = toy.action("Work")(_noop)
        core.action_end(work)(toy.own(_noop))

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seq[0] += 1
            return core.Intercept(core.new_action(work, who, 1 + (seq[0] % 7)))

        def measure(n_chars: int, steps: int) -> float:
            init = _make_scaling_world(n_chars, work.name)
            seq[0] = 0
            self.start(init, toy)
            for _ in range(60):
                core.step()
            seq[0] = 0
            core.reset_state(init)
            t0 = time.process_time()
            for _ in range(steps):
                core.step()
            return time.process_time() - t0

        c20, c200 = measure(20, 400), measure(200, 400)
        self.assertLess(
            c200 / max(c20, 1e-6), 3.0, f"n20={c20:.6f}s n200={c200:.6f}s"
        )
