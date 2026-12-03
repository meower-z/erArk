# -*- coding: UTF-8 -*-
"""
内核事件触发器三表惰性自动读追踪与规模缩放测试
==============================================
验证全局（global）与按主角（per-protagonist）事件作用域、自动读追踪（含 working.get 隐式读）、
动态分支依赖刷新、跨角色读取、优先级与平手序、懒求值早停以及 N=20 vs N=200 亚线性规模缩放。
"""

import time
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Modules.gameplay_resolution import working
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _char(
    who: str,
    act_id: str,
    dur: int,
    data: core.StateData = core.EMPTY_DATA,
) -> core.Character:
    return core.Character(core.Action(who, act_id, None, 0, dur), data)


class TriggerReadTrackingTest(KernelTestCase):
    """三表自动读追踪、作用域隔离、动态分支刷新与懒求值早停"""

    def test_per_protagonist_invalidates_only_touched_character(self) -> None:
        """改单名角色字段只重算该角色检查项，无关角色与全局事件均零重算"""
        toy = Toy()
        evals: list[tuple[str, str | None]] = []
        fired: list[str] = []

        def check_low(state: core.GameState, who: str) -> str | None:
            evals.append(("low", who))
            hp = core.value(state, who, "hp")
            return who if isinstance(hp, int) and hp <= 1 else None

        def check_global(state: core.GameState) -> bool | None:
            evals.append(("global", None))
            return True if core.value(state, None, "alarm") else None

        @core.event(toy.name("Low"), check_low, scope="per-protagonist")
        @toy.own
        def on_low(who: str) -> core.Effects:
            fired.append(who)
            return (core.StateChange(who, "hp", 1, 10),)

        @toy.event("Alarm", check_global)
        def on_alarm(_due: bool) -> core.Effects:
            return (core.StateChange(None, "alarm", True, False),)

        @toy.action("Poke")
        def poke(act: core.Action) -> core.Effects:
            if act.who == "a":
                return (core.StateChange("a", "hp", 10, 1),)
            return (core.StateChange(act.who, "other", 0, 1),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(poke, who, 20))

        chars = Map(
            {
                "a": _char("a", core.idle.name, 1, Map({"hp": 10, "other": 0})),
                "b": _char("b", core.idle.name, 5, Map({"hp": 10, "other": 0})),
                "c": _char("c", core.idle.name, 9, Map({"hp": 10, "other": 0})),
            }
        )
        self.start(core.GameState(0, chars, Map({"alarm": False})), toy)
        core.step()
        evals.clear()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        self.assertEqual(fired, ["a"])
        self.assertEqual(evals, [("low", "a"), ("low", "a")])
        evals.clear()
        core.step()
        self.assertEqual(evals, [])
        core.step()
        self.assertEqual(evals, [])

    def test_dynamic_branch_updates_subscriptions_and_drops_stale_keys(
        self,
    ) -> None:
        """重算走入不同分支时旧字段退订、新字段自动订阅并支持跨角色读取"""
        toy = Toy()
        calls: list[str] = []
        fired: list[str] = []

        def branch_check(state: core.GameState, who: str) -> str | None:
            calls.append(who)
            if who != "a":
                return None
            mode = core.value(state, "a", "mode")
            if mode == 0:
                return "a" if core.value(state, "a", "x") == 1 else None
            target = core.value(state, "a", "target")
            if isinstance(target, str) and core.value(state, target, "y") == 1:
                return "a"
            return None

        @core.event(toy.name("Branch"), branch_check, scope="per-protagonist")
        @toy.own
        def on_branch(who: str) -> core.Effects:
            fired.append(who)
            return (core.StateChange("b", "y", 1, 0),)

        step_no = [0]

        @toy.action("Driver")
        def driver(act: core.Action) -> core.Effects:
            step_no[0] += 1
            n = step_no[0]
            if n == 1:
                return (core.StateChange("b", "y", 0, 2),)
            if n == 2:
                return (core.StateChange("a", "mode", 0, 1),)
            if n == 3:
                return (core.StateChange("a", "x", 0, 1),)
            if n == 4:
                return (core.StateChange("b", "y", 2, 1),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        chars = Map(
            {
                "a": _char(
                    "a",
                    core.idle.name,
                    0,
                    Map({"mode": 0, "x": 0, "target": "b"}),
                ),
                "b": _char("b", core.idle.name, 99, Map({"y": 0})),
            }
        )
        self.start(core.GameState(0, chars), toy)
        core.step()
        calls.clear()
        core.step()
        core.step()
        self.assertEqual(calls, [])
        core.step()
        core.step()
        self.assertEqual(calls, ["a"])
        calls.clear()
        core.step()
        core.step()
        self.assertEqual(calls, [])
        core.step()
        core.step()
        self.assertEqual(fired, ["a"])

    def test_lazy_evaluation_stops_on_first_hit_and_respects_priority(
        self,
    ) -> None:
        """候选集按事件登记序与主角序逐个惰性求值，首个命中立刻停手，余项留待下一步"""
        toy = Toy()
        order: list[str] = []
        evals: list[tuple[str, str | None]] = []

        def check_num(state: core.GameState, who: str) -> str | None:
            evals.append(("num", who))
            return who if core.value(state, who, "go") else None

        def check_lex(state: core.GameState, who: str) -> str | None:
            evals.append(("lex", who))
            return who if core.value(state, who, "go2") else None

        @core.event(
            toy.name("Num"), check_num, scope="per-protagonist", order_key=int
        )
        @toy.own
        def on_num(who: str) -> core.Effects:
            order.append(f"num:{who}")
            return (core.StateChange(who, "go", True, False),)

        @core.event(toy.name("Lex"), check_lex, scope="per-protagonist")
        @toy.own
        def on_lex(who: str) -> core.Effects:
            order.append(f"lex:{who}")
            return (core.StateChange(who, "go2", True, False),)

        chars = Map(
            {
                "10": _char(
                    "10", core.idle.name, 9, Map({"go": True, "go2": True})
                ),
                "2": _char(
                    "2", core.idle.name, 9, Map({"go": True, "go2": True})
                ),
            }
        )
        self.start(core.GameState(0, chars), toy)
        core.step()
        self.assertEqual(order, ["num:2"])
        self.assertEqual(evals, [("num", "2"), ("num", "2")])
        for _ in range(3):
            core.step()
        self.assertEqual(order, ["num:2", "num:10", "lex:10", "lex:2"])

    def test_implicit_working_read_is_tracked_and_state_identity_preserved(
        self,
    ) -> None:
        """触发函数内未传 game 的 working.get 仍自动追踪，且 core.state() 维持原快照对象"""
        self.enterContext(mock.patch.dict(working._keys))
        toy = Toy()
        key = toy.name("flag")
        working.register(key, False)
        seen_state: list[core.GameState] = []
        fired: list[str] = []

        def check_implicit(state: core.GameState, who: str) -> str | None:
            seen_state.append(core.state())
            return who if working.get(who, key) else None

        @core.event(
            toy.name("Implicit"), check_implicit, scope="per-protagonist"
        )
        @toy.own
        def on_implicit(who: str) -> core.Effects:
            fired.append(who)
            working.put(who, key, False)
            return ()

        @toy.action("Flip")
        def flip(act: core.Action) -> core.Effects:
            working.put(act.who, key, True)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(flip, who, 20))

        core.load((working, toy.module))
        init = game(0, {"a": 1})
        core.reset_state(init)
        boundary = core.state()
        core.step()
        self.assertTrue(all(s is boundary for s in seen_state))
        core.step()
        core.step()
        self.assertEqual(fired, ["a"])

    def test_invalid_scope_and_order_key_rejected(self) -> None:
        """非法作用域或给 global 事件传 order_key 均立刻抛 ValueError"""
        ev_fn: Any = core.event
        with self.assertRaises(ValueError):
            ev_fn("bad.scope", lambda g: None, scope="invalid")
        with self.assertRaises(ValueError):
            ev_fn(
                "bad.key",
                lambda g: None,
                scope="global",
                order_key=int,
            )


class TriggerScalingTest(KernelTestCase):
    """事件触发器规模回归锁：验证 20 人到 200 人单步触发求值数与 CPU 均呈亚线性"""

    def test_event_triggers_scale_sublinearly_from_20_to_200_chars(
        self,
    ) -> None:
        """5 条单主角事件加 1 条全局时钟事件，20 人与 200 人各跑 400 步呈亚线性"""
        toy = Toy()
        eval_count = [0]
        seq = [0]

        for idx in range(5):
            key = f"k{idx}"

            def make_check(k: str):
                def check(state: core.GameState, who: str) -> str | None:
                    eval_count[0] += 1
                    val = core.value(state, who, k)
                    return who if isinstance(val, int) and val >= 3 else None

                return check

            def make_body(k: str):
                def body(who: str) -> core.Effects:
                    return (core.StateChange(who, k, 3, 0),)

                return body

            core.event(
                toy.name(f"E{idx}"),
                make_check(key),
                scope="per-protagonist",
            )(toy.own(make_body(key)))

        def tick_due(g: core.GameState) -> bool | None:
            eval_count[0] += 1
            last = g.data.get("t", 0)
            assert isinstance(last, int)
            return True if g.clock - last >= 5 else None

        @toy.event("Tick", tick_due)
        def on_tick(_due: bool) -> core.Effects:
            g = core.state()
            return (core.StateChange(None, "t", g.data.get("t", 0), g.clock),)

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            cur = core.value(core.state(), act.who, "k0")
            assert isinstance(cur, int)
            return (core.StateChange(act.who, "k0", cur, cur + 1),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            seq[0] += 1
            return core.Intercept(core.new_action(work, who, 1 + (seq[0] % 5)))

        def measure(n_chars: int, steps: int) -> tuple[float, int]:
            chars_mut = core.EMPTY_CHARACTERS.mutate()
            char_data = Map({f"k{i}": 0 for i in range(5)})
            for i in range(n_chars):
                who = f"c{i:04d}"
                chars_mut[who] = _char(who, work.name, 1 + (i % 7), char_data)
            init = core.GameState(0, chars_mut.finish(), Map({"t": 0}))
            seq[0] = 0
            self.start(init, toy)
            for _ in range(40):
                core.step()
            eval_count[0] = 0
            t0 = time.process_time()
            for _ in range(steps):
                core.step()
            return time.process_time() - t0, eval_count[0]

        cpu20, evals20 = measure(20, 400)
        cpu200, evals200 = measure(200, 400)
        self.assertLess(
            evals200 / max(evals20, 1),
            1.5,
            f"evals20={evals20} evals200={evals200}",
        )
        self.assertLess(
            cpu200 / max(cpu20, 1e-6),
            3.0,
            f"cpu20={cpu20:.6f}s cpu200={cpu200:.6f}s",
        )
