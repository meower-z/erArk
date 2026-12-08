"""
event_priority_tier_registry 内核端到端集成测试
==============================================
验证通过 event_priority_tier_registry 登记的事件零包装保留 fn.__module__、精确整数进入内核事件表，
跨插件通过共享 DEFAULT_TABLE 保持统一优先级空间，并在真实 core.load 与 core.step 中严格按层级触发。
"""

from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core
from plugins import event_priority_tier_registry as tiers_mod
from plugins.event_priority_tier_registry import (
    ACTION_CHAIN,
    DAY_ROLLOVER,
    GENERAL_REACTIONS,
    PRESET_TIERS,
    STATE_CALIBRATION,
    SUMMARY_CLEANUP,
    TIME_SYNC,
    PriorityTierTable,
    TierTableFrozenError,
    compile_tiers,
)
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class EventPriorityTierRegistryKernelIntegrationTest(KernelTestCase):
    """验证 event_priority_tier_registry 与真实内核 @core.event、load 与 step 的端到端契约。"""

    def test_zero_wrapper_owner_preservation_and_firing_order(self) -> None:
        """验证零包装保留 fn.__module__、精确整数入表及跨插件无视载入序按层级触发。"""
        t = PriorityTierTable()
        t.register(
            "custom_mid", after=(DAY_ROLLOVER,), before=(STATE_CALIBRATION,)
        )
        early_mod, late_mod = Toy(), Toy()
        fired: list[str] = []

        def bind(
            mod: Toy, tag: str, tier: str, via_mod: bool
        ) -> tuple[core.Event[str], Any]:
            def check(g: core.GameState) -> str | None:
                return tag if core.value(g, None, tag) is True else None

            def body(_d: str) -> core.Effects:
                fired.append(tag)
                return (core.StateChange(None, tag, True, False),)

            mod.own(body)
            dec = (
                tiers_mod.event(mod.name(tag), check, tier=tier, tiers=t)
                if via_mod
                else t.event(mod.name(tag), check, tier=tier)
            )
            return dec(body), body

        specs = (
            (early_mod, "gen", GENERAL_REACTIONS, False),
            (early_mod, "sum", SUMMARY_CLEANUP, False),
            (early_mod, "act", ACTION_CHAIN, False),
            (late_mod, "cal", STATE_CALIBRATION, False),
            (late_mod, "mid", "custom_mid", True),
            (late_mod, "day", DAY_ROLLOVER, False),
            (late_mod, "time", TIME_SYNC, True),
        )
        bound = [(bind(m, tg, tr, v), tr) for m, tg, tr, v in specs]
        self.assertTrue(t.frozen)
        compiled = t.compile()
        for (ev, fn), tier in bound:
            self.assertIs(core._bodies[ev.name], fn)
            self.assertNotEqual(
                fn.__module__, "plugins.event_priority_tier_registry"
            )
            prio = core._event_specs[ev.name].priority
            self.assertIs(type(prio), int)
            self.assertEqual(prio, compiled.resolve(tier))

        tags = ("gen", "sum", "act", "cal", "mid", "day", "time")
        init = core.with_data(game(0, {"a": 10}), {k: True for k in tags})
        self.start(init, early_mod)
        for _ in range(3):
            core.step()
        self.assertEqual(fired, ["act", "sum", "gen"])

        fired.clear()
        self.start(init, early_mod, late_mod)
        for _ in range(7):
            core.step()
        self.assertEqual(
            fired, ["time", "day", "mid", "cal", "act", "sum", "gen"]
        )

    def test_shared_default_table_keeps_cross_plugin_priorities_consistent(
        self,
    ) -> None:
        """扩展自定义层级的插件与仅用预设的插件共享 DEFAULT_TABLE，全局优先级严格一致。"""
        ext_mod, preset_mod = Toy(), Toy()
        fired: list[str] = []

        def reg_flag(mod: Toy, tag: str, tier: str) -> None:
            def check(g: core.GameState) -> str | None:
                return tag if core.value(g, None, tag) is True else None

            @tiers_mod.event(mod.name(tag), check, tier=tier)
            @mod.own
            def body(_d: str) -> core.Effects:
                fired.append(tag)
                return (core.StateChange(None, tag, True, False),)

        with mock.patch.object(tiers_mod, "DEFAULT_TABLE", PriorityTierTable()):
            tiers_mod.register("tail_1", after=(GENERAL_REACTIONS,))
            tiers_mod.register("tail_2", after=("tail_1",))
            tiers_mod.register("tail_3", after=("tail_2",))
            reg_flag(ext_mod, "t3", "tail_3")
            reg_flag(ext_mod, "gen_ext", GENERAL_REACTIONS)
            reg_flag(preset_mod, "act_preset", ACTION_CHAIN)
            reg_flag(ext_mod, "t1", "tail_1")
            with self.assertRaises(TierTableFrozenError):
                tiers_mod.register("late_boom", after=(GENERAL_REACTIONS,))

        tags = ("t3", "gen_ext", "act_preset", "t1")
        init = core.with_data(game(0, {"a": 10}), {k: True for k in tags})
        self.start(init, ext_mod, preset_mod)
        for _ in range(4):
            core.step()
        self.assertEqual(fired, ["act_preset", "gen_ext", "t1", "t3"])

    def test_per_protagonist_order_key_and_cascading_quiescence(self) -> None:
        """验证 per-protagonist 的 order_key、高优先级静默前惰性求值与低层唤醒抢占。"""
        compiled = compile_tiers(PRESET_TIERS)
        toy = Toy()
        evals: list[str] = []
        fired: list[str] = []

        def check_flag(tag: str, key: str) -> core.Trigger[str]:
            def _check(g: core.GameState) -> str | None:
                evals.append(tag)
                return tag if g.data.get(key) else None

            return _check

        @compiled.event(
            toy.name("high"), check_flag("high", "high"), tier=TIME_SYNC
        )
        @toy.own
        def on_high(_d: str) -> core.Effects:
            fired.append("high")
            return (core.StateChange(None, "high", True, False),)

        def check_protag(g: core.GameState, who: str) -> str | None:
            evals.append(f"p:{who}")
            return who if core.value(g, who, "go") is True else None

        @tiers_mod.event(
            toy.name("protag"),
            check_protag,
            tier=ACTION_CHAIN,
            scope="per-protagonist",
            order_key=int,
            tiers=compiled,
        )
        @toy.own
        def on_protag(who: str) -> core.Effects:
            fired.append(f"p:{who}")
            clear = (core.StateChange(who, "go", True, False),)
            if who == "2":
                return clear + (core.StateChange(None, "high", False, True),)
            return clear

        @compiled.event(
            toy.name("low"), check_flag("low", "low"), tier=GENERAL_REACTIONS
        )
        @toy.own
        def on_low(_d: str) -> core.Effects:
            fired.append("low")
            return (core.StateChange(None, "low", True, False),)

        chars = Map(
            {
                w: core.Character(
                    core.Action(w, core.idle.name, None, 0, 10),
                    Map({"go": True}),
                )
                for w in ("10", "2")
            }
        )
        self.start(
            core.GameState(0, chars, Map({"high": True, "low": True})), toy
        )

        core.step()
        self.assertEqual((fired, set(evals)), (["high"], {"high"}))
        core.step()
        self.assertEqual(fired, ["high", "p:2"])
        self.assertNotIn("low", evals)
        core.step()
        self.assertEqual(fired, ["high", "p:2", "high"])
        self.assertNotIn("low", evals)
        core.step()
        self.assertEqual(fired, ["high", "p:2", "high", "p:10"])
        self.assertNotIn("low", evals)
        core.step()
        self.assertEqual(fired, ["high", "p:2", "high", "p:10", "low"])
