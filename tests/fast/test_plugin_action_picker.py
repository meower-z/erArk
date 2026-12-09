"""
行动选择器门控插件快速测试
==========================
验证 plugins.action_picker 的 core.seal 单所有者封口与卸载隔离、固定阶段优先级、
同阶段按插件载入逆序覆盖、未载入插件隔离与重载更新、主角/NPC 自由选择通道隔离、
选定后只读观察者永不被吞、运行时返回值校验、纯只读 preview/explain 以及 core.step 端到端闭环。
"""

from __future__ import annotations

from typing import Any

from plugins import action_picker as ap
from Script.Kernel import core
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _noop(toy: Toy, suffix: str) -> core.Start:
    """在 toy 名下登记一个无副作用的测试行动。"""

    @toy.action(suffix)
    def _fn(act: core.Action) -> core.Effects:
        return ()

    return _fn


def _act(
    start: core.Start,
    who: str,
    clock: int,
    duration: int = 5,
    data: core.JSON = None,
) -> core.Action:
    """构造指定开始时刻与持续时间的测试行动。"""
    return core.Action(who, start.name, data, clock, duration)


class ActionPickerSealTest(KernelTestCase):
    """验证 core.seal 封口护栏与未载入时的遗留测试隔离。"""

    def test_seal_rejects_raw_bypass_hooks_and_isolates_when_unloaded(
        self,
    ) -> None:
        """载入 action_picker 时拒绝原始输入/输出钩子，卸载后允许遗留钩子照常运行。"""
        rogue_in, rogue_out, baseline = Toy(), Toy(), Toy()
        rogue_act = _noop(rogue_in, "RogueIn")

        @rogue_in.input_hook(core.pick_next_action)
        def bypass_in(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(rogue_act, who, 3))

        @rogue_out.output_hook(core.pick_next_action)
        def bypass_out(act: core.Action) -> core.Action:
            return act

        for rogue in (rogue_in, rogue_out):
            with self.assertRaises(core.HookSealed):
                core.load((ap, rogue.module))
            core.unload()

        core.load((ap, baseline.module))
        with self.assertRaises(core.HookSealed):

            @baseline.input_hook(core.pick_next_action)
            def late_bypass(who: str) -> tuple[str]:
                return (who,)

        core.unload()
        other_owner = Toy()
        core.seal(core.pick_next_action, other_owner.module.__name__)
        core.unseal(core.pick_next_action, other_owner.module.__name__)
        core.load((rogue_in.module,))
        core.reset_state(game(0, {"alice": 0}))
        core.step()
        self.assertEqual(
            core.state().characters["alice"].action.action_id, rogue_act.name
        )
        with self.assertRaises(core.HookSealed):
            core.load((ap, rogue_in.module))
        core.unload()


class ActionPickerPipelineTest(KernelTestCase):
    """验证固定阶段优先级、同阶段载入逆序覆盖、未载入隔离、通道隔离与观察者语义。"""

    def test_stage_precedence_and_short_circuit_to_fallback(self) -> None:
        """验证 forced > partner_hold > continuation > free_choice > fallback 顺序与短路。"""
        mod = Toy()
        calls: list[str] = []
        f, h, c, n = (
            ap.FORCED_TAKEOVER,
            ap.PARTNER_HOLD,
            ap.ONGOING_CONTINUATION,
            ap.NPC_CHOICE,
        )
        stages = (
            (f, ap.register_forced),
            (h, ap.register_partner_hold),
            (c, ap.register_continuation),
            (n, ap.register_npc_choice),
        )
        enabled: dict[str, bool] = {stage: True for stage, _ in stages}
        acts: dict[str, core.Start] = {
            stage: _noop(mod, stage) for stage, _ in stages
        }

        for stage, reg in stages:

            def _make(st: str = stage) -> ap.PickHandler:
                @mod.own
                def _h(g: core.GameState, who: str) -> core.Action | None:
                    calls.append(st)
                    return (
                        _act(acts[st], who, g.clock, 2) if enabled[st] else None
                    )

                return _h

            reg(_make())

        @ap.set_protagonist_predicate
        @mod.own
        def check_pc(g: core.GameState, who: str) -> bool:
            calls.append("is_protagonist")
            return False

        core.load((ap, mod.module))
        state = game(10, {"npc": 10})
        full = [f, h, c, "is_protagonist", n]
        expected = (
            (f, acts[f].name, [f]),
            (h, acts[h].name, [f, h]),
            (c, acts[c].name, [f, h, c]),
            (n, acts[n].name, full),
            (ap.FALLBACK, core.idle.name, full),
        )
        for stage, action_id, expected_calls in expected:
            calls.clear()
            decision = ap.explain_pick(state, "npc")
            self.assertEqual(decision.stage, stage)
            self.assertEqual(decision.action.action_id, action_id)
            self.assertEqual(decision.action.start, 10)
            self.assertEqual(calls, expected_calls)
            if stage in enabled:
                enabled[stage] = False

    def test_later_loaded_wins_same_stage_and_reload_swaps_winner(self) -> None:
        """同阶段后载入模块覆盖先载入模块，交换 load 顺序或返回 None 时立即切换胜者。"""
        mod_a, mod_b, unloaded = Toy(), Toy(), Toy()
        b_active = [True]
        act_a1, act_a2 = _noop(mod_a, "A1"), _noop(mod_a, "A2")
        act_b = _noop(mod_b, "B")

        @ap.register_forced
        @mod_a.own
        def forced_a1(g: core.GameState, who: str) -> core.Action | None:
            return _act(act_a1, who, g.clock, 2)

        @ap.register_forced
        @mod_a.own
        def forced_a2(g: core.GameState, who: str) -> core.Action | None:
            return _act(act_a2, who, g.clock, 2)

        @ap.register_forced
        @mod_b.own
        def forced_b(g: core.GameState, who: str) -> core.Action | None:
            return _act(act_b, who, g.clock, 3) if b_active[0] else None

        @ap.register_forced
        @unloaded.own
        def forced_u(g: core.GameState, who: str) -> core.Action | None:
            raise AssertionError("unloaded plugin handler must never run")

        state = game(0, {"alice": 0})
        core.load((ap, mod_a.module, mod_b.module))
        self.assertEqual(
            ap.active_handlers(ap.FORCED_TAKEOVER),
            (forced_b, forced_a2, forced_a1),
        )
        self.assertEqual(ap.preview_pick(state, "alice").action_id, act_b.name)

        b_active[0] = False
        dec = ap.explain_pick(state, "alice")
        self.assertEqual(dec.action.action_id, act_a2.name)
        self.assertEqual(dec.module, mod_a.module.__name__)
        self.assertEqual(
            [m for _, m, _ in dec.checked],
            [mod_b.module.__name__, mod_a.module.__name__],
        )

        b_active[0] = True
        core.load((ap, mod_b.module, mod_a.module))
        self.assertEqual(ap.preview_pick(state, "alice").action_id, act_a2.name)

        act_late = _noop(mod_a, "Late")

        @ap.register_forced
        @mod_a.own
        def forced_late(g: core.GameState, who: str) -> core.Action | None:
            return _act(act_late, who, g.clock, 1)

        self.assertEqual(
            ap.preview_pick(state, "alice").action_id, act_late.name
        )
        core.load((ap, mod_b.module))
        self.assertEqual(ap.preview_pick(state, "alice").action_id, act_b.name)

    def test_player_and_npc_channel_isolation_and_protagonist_predicate(
        self,
    ) -> None:
        """主角仅走 player_choice，NPC 仅走 npc_choice，缺省无主角谓词时均为 False。"""
        mod_p, mod_n, mod_pc_a, mod_pc_b = Toy(), Toy(), Toy(), Toy()
        player_none = [False]
        seen: list[tuple[str, str]] = []
        act_p, act_n = _noop(mod_p, "PlayerPick"), _noop(mod_n, "NpcPick")

        @ap.register_player_choice
        @mod_p.own
        def pick_player(g: core.GameState, who: str) -> core.Action | None:
            seen.append(("player", who))
            return None if player_none[0] else _act(act_p, who, g.clock)

        @ap.register_npc_choice
        @mod_n.own
        def pick_npc(g: core.GameState, who: str) -> core.Action | None:
            seen.append(("npc", who))
            return _act(act_n, who, g.clock, 6)

        @ap.set_protagonist_predicate
        @mod_pc_a.own
        def pc_zero(g: core.GameState, who: str) -> bool:
            return who == "0"

        @ap.set_protagonist_predicate
        @mod_pc_b.own
        def pc_hero(g: core.GameState, who: str) -> bool:
            return who == "hero"

        state = game(0, {"0": 0, "hero": 0, "npc": 0})
        core.load((ap, mod_p.module, mod_n.module))
        self.assertFalse(ap.is_protagonist(state, "0"))
        self.assertEqual(ap.preview_pick(state, "0").action_id, act_n.name)
        self.assertEqual(seen, [("npc", "0")])

        seen.clear()
        core.load((ap, mod_p.module, mod_n.module, mod_pc_a.module))
        self.assertTrue(ap.is_protagonist(state, "0"))
        self.assertFalse(ap.is_protagonist(state, "npc"))
        self.assertEqual(ap.explain_pick(state, "0").stage, ap.PLAYER_CHOICE)
        self.assertEqual(ap.explain_pick(state, "npc").stage, ap.NPC_CHOICE)
        self.assertEqual(seen, [("player", "0"), ("npc", "npc")])

        seen.clear()
        player_none[0] = True
        dec = ap.explain_pick(state, "0")
        self.assertEqual(dec.stage, ap.FALLBACK)
        self.assertEqual(dec.action.action_id, core.idle.name)
        self.assertEqual(seen, [("player", "0")])

        player_none[0] = False
        core.load(
            (ap, mod_p.module, mod_n.module, mod_pc_a.module, mod_pc_b.module)
        )
        self.assertFalse(ap.is_protagonist(state, "0"))
        self.assertTrue(ap.is_protagonist(state, "hero"))
        self.assertEqual(
            ap.explain_pick(state, "hero").protagonist_module,
            mod_pc_b.module.__name__,
        )

    def test_observers_always_run_in_load_order_and_never_during_preview(
        self,
    ) -> None:
        """选定后观察者按载入顺序全部运行且不被早期命中吞掉，preview/explain 不触发观察者。"""
        mod_a, mod_b, mod_unloaded = Toy(), Toy(), Toy()
        observed: list[tuple[str, str, str, str]] = []
        act_faint = _noop(mod_a, "Faint")

        @ap.register_forced
        @mod_a.own
        def force_faint(g: core.GameState, who: str) -> core.Action | None:
            if core.value(g, who, "fainted") is True:
                return _act(act_faint, who, g.clock, 4)
            return None

        def _make_obs(tag: str, toy: Toy) -> ap.PickObserver:
            @ap.register_observer
            @toy.own
            def _obs(
                g: core.GameState,
                who: str,
                act: core.Action,
                st: ap.PickOutcomeStage,
            ) -> None:
                observed.append((tag, who, act.action_id, st))

            return _obs

        obs_a = _make_obs("a", mod_a)
        obs_b = _make_obs("b", mod_b)

        @ap.register_observer
        @mod_unloaded.own
        def obs_u(
            g: core.GameState,
            who: str,
            act: core.Action,
            st: ap.PickOutcomeStage,
        ) -> None:
            raise AssertionError("unloaded observer must never run")

        core.load((ap, mod_a.module, mod_b.module))
        self.assertEqual(ap.active_observers(), (obs_a, obs_b))
        initial = game(
            0,
            {"alice": 0, "bob": 0},
            {"alice": {"fainted": True}, "bob": {"fainted": False}},
        )
        self.assertEqual(
            ap.preview_pick(initial, "alice").action_id, act_faint.name
        )
        self.assertEqual(observed, [])

        core.reset_state(initial)
        core.step()
        core.step()
        self.assertEqual(
            observed,
            [
                ("a", "alice", act_faint.name, ap.FORCED_TAKEOVER),
                ("b", "alice", act_faint.name, ap.FORCED_TAKEOVER),
                ("a", "bob", core.idle.name, ap.FALLBACK),
                ("b", "bob", core.idle.name, ap.FALLBACK),
            ],
        )

    def test_runtime_validation_and_registration_guards(self) -> None:
        """非 Action 返回值、错角色 Action、非 bool 主角谓词及非法登记参数均立即报错。"""
        mod_type, mod_who, mod_pc = Toy(), Toy(), Toy()
        observer_ran = [False]
        act_wrong = _noop(mod_who, "WrongWho")

        @ap.register_forced
        @mod_type.own
        def return_str(g: core.GameState, who: str) -> Any:
            return "not_an_action"

        @ap.register_forced
        @mod_who.own
        def return_other(g: core.GameState, who: str) -> core.Action:
            return _act(act_wrong, "other", g.clock, 1)

        @ap.set_protagonist_predicate
        @mod_pc.own
        def return_truthy(g: core.GameState, who: str) -> Any:
            return "0"

        @ap.register_observer
        @mod_type.own
        def obs(
            g: core.GameState,
            who: str,
            act: core.Action,
            stage: ap.PickOutcomeStage,
        ) -> None:
            observer_ran[0] = True

        state = game(0, {"alice": 0})
        core.load((ap, mod_type.module))
        with self.assertRaises(TypeError):
            ap.preview_pick(state, "alice")
        core.reset_state(state)
        with self.assertRaises(TypeError):
            core.step()
        self.assertFalse(observer_ran[0])

        core.load((ap, mod_who.module))
        with self.assertRaises(ValueError):
            ap.preview_pick(state, "alice")
        core.reset_state(state)
        with self.assertRaises(ValueError):
            core.step()

        core.load((ap, mod_pc.module))
        with self.assertRaises(TypeError):
            ap.is_protagonist(state, "alice")
        with self.assertRaises(TypeError):
            ap.preview_pick(state, "alice")

        picker = ap.ActionPicker()
        bad_stage: Any = "nonexistent_stage"
        bad_fn: Any = 123
        with self.assertRaises(ValueError):
            picker.register(bad_stage, lambda g, w: None)
        with self.assertRaises(TypeError):
            picker.register(ap.FORCED_TAKEOVER, bad_fn)
        with self.assertRaises(TypeError):
            picker.register_observer(bad_fn)
        with self.assertRaises(TypeError):
            picker.set_protagonist_predicate(bad_fn)

    def test_end_to_end_core_step_multistage_flow(self) -> None:
        """端到端驱动 core.step() 走通强制接管、续行、主角/NPC 通道、回退与观察者。"""
        mod = Toy()
        trace: list[tuple[int, str, str, str]] = []

        @mod.action("Recover")
        def act_recover(act: core.Action) -> core.Effects:
            return (core.StateChange(act.who, "stunned", True, False),)

        @mod.action("WalkStep")
        def act_walk(act: core.Action) -> core.Effects:
            rem = (
                int(act.action_data) if isinstance(act.action_data, int) else 0
            )
            return (core.StateChange(act.who, "steps_left", rem, rem - 1),)

        act_player, act_npc = _noop(mod, "PlayerWork"), _noop(mod, "NpcPatrol")

        @ap.set_protagonist_predicate
        @mod.own
        def is_pc(g: core.GameState, who: str) -> bool:
            return who == "0"

        @ap.register_forced
        @mod.own
        def forced_recover(g: core.GameState, who: str) -> core.Action | None:
            if core.value(g, who, "stunned") is True:
                return core.new_action(act_recover, who, 2)
            return None

        @ap.register_continuation
        @mod.own
        def walk_continue(g: core.GameState, who: str) -> core.Action | None:
            rem = core.value(g, who, "steps_left")
            if isinstance(rem, int) and rem > 0:
                return core.new_action(act_walk, who, 3, rem)
            return None

        @ap.register_player_choice
        @mod.own
        def player_work(g: core.GameState, who: str) -> core.Action | None:
            return core.new_action(act_player, who, 5)

        @ap.register_npc_choice
        @mod.own
        def npc_patrol(g: core.GameState, who: str) -> core.Action | None:
            return core.new_action(act_npc, who, 4)

        @ap.register_observer
        @mod.own
        def log_pick(
            g: core.GameState,
            who: str,
            act: core.Action,
            stage: ap.PickOutcomeStage,
        ) -> None:
            trace.append((g.clock, who, act.action_id, stage))

        core.load((ap, mod.module))
        core.reset_state(
            game(
                0,
                {"0": 0, "npc": 0},
                {"0": {"stunned": True, "steps_left": 1}, "npc": {}},
            )
        )
        for _ in range(7):
            core.step()
        self.assertEqual(
            trace,
            [
                (0, "0", act_recover.name, ap.FORCED_TAKEOVER),
                (0, "npc", act_npc.name, ap.NPC_CHOICE),
                (2, "0", act_walk.name, ap.ONGOING_CONTINUATION),
                (4, "npc", act_npc.name, ap.NPC_CHOICE),
            ],
        )
        core.step()
        core.step()
        self.assertEqual(trace[-1], (5, "0", act_player.name, ap.PLAYER_CHOICE))
