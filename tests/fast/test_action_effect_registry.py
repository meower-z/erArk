from __future__ import annotations

import types
from typing import cast
from unittest import mock

from plugins import action_effect_registry
from Script.Config import game_config
from Script.Core import constant, game_type
from Script.Design import (
    behavior_effect_registry,
    game_time,
    settle_behavior,
)
from Script.Kernel import contract, core
from Script.Modules.domains import activity
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class ActionEffectRegistryUnitTest(FastTestCase):
    def test_context_and_registration_validation(self) -> None:
        with self.assertRaises(ValueError):
            action_effect_registry.ActionEffectContext("")
        with self.assertRaises(ValueError):
            action_effect_registry.ActionEffectContext("0", add_time=-1)
        with self.assertRaises(ValueError):
            action_effect_registry.ActionEffectContext(
                "0", add_time=cast(int, True)
            )
        with self.assertRaises(ValueError):
            action_effect_registry.ActionEffectContext("0", target="")

        reg = action_effect_registry.ActionEffectRegistry()
        with self.assertRaises(ValueError):
            reg.register("", lambda _v, _c: None, owner="alpha")
        with self.assertRaises(ValueError):
            reg.register(cast(int, True), lambda _v, _c: None, owner="alpha")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad",
                cast(action_effect_registry.EffectHandler, 123),
                owner="alpha",
            )
        with self.assertRaises(ValueError):
            reg.register("alpha.bad", lambda _v, _c: None, owner="")

        ctx = action_effect_registry.ActionEffectContext("0", add_time=5)
        with self.assertRaises(KeyError):
            reg.run_effect(
                "missing.effect", contract.WriteHandle(core.world()), ctx
            )

    def test_register_override_unregister_and_dispatch(self) -> None:
        reg = action_effect_registry.ActionEffectRegistry()
        full_changes = 0
        puts: list[action_effect_registry.EffectId] = []

        def on_full() -> None:
            nonlocal full_changes
            full_changes += 1

        def on_put(entry: action_effect_registry.EffectEntry) -> None:
            puts.append(entry.effect_id)

        reg.on_change(on_full, on_put=on_put)
        reg.on_change(on_full, on_put=on_put)
        self.assertEqual(full_changes, 2)
        full_changes = 0

        plugin = contract.Plugin("alpha")
        score = plugin.character_field(
            "alpha.score", contract.ValueKind.INT, default=0
        )

        reg.register(34, lambda _v, _c: None, owner="legacy")
        reg.register(
            34,
            lambda h, ctx: h.set(score, 99, ctx.who),
            owner="alpha",
        )
        reg.register(
            "alpha.boost",
            lambda h, ctx: h.add(score, ctx.add_time, ctx.who),
            owner="alpha",
        )
        self.assertEqual(full_changes, 0)
        self.assertEqual(puts, [34, 34, "alpha.boost"])

        self.assertTrue(reg.has(34))
        self.assertTrue(reg.has("alpha.boost"))
        entry_active = reg.get(34)
        assert entry_active is not None
        self.assertEqual(entry_active.owner, "alpha")

        self.world.chara(0)
        self.world.chara(1)
        before = core.state()
        contract.mount_plugins((plugin,))
        self.addCleanup(contract.mount_plugins, ())
        core.reset_state(before)
        handle = contract.WriteHandle(core.world())
        ctx = action_effect_registry.ActionEffectContext(
            "1", add_time=15, target="0"
        )
        reg.run_effect(34, handle, ctx)
        self.assertEqual(handle.get(score, "1"), 99)
        reg.run_effect("alpha.boost", handle, ctx)
        self.assertEqual(handle.get(score, "1"), 114)

        reg.unregister(34, owner="legacy")
        self.assertTrue(reg.has(34))
        reg.unregister(34, owner="alpha")
        self.assertFalse(reg.has(34))
        self.assertEqual(full_changes, 1)

    def test_nested_effect_uses_its_own_random_stream(self) -> None:
        reg = action_effect_registry.ActionEffectRegistry()
        draws: list[int] = []
        reg.register(
            "inner",
            lambda h, c: draws.append(h.rng("roll", c.who).next_u64()),
            owner="inner",
        )
        reg.register(
            "outer",
            lambda h, c: reg.run_effect("inner", h, c),
            owner="outer",
        )
        ctx = action_effect_registry.ActionEffectContext("0")
        handle = contract.WriteHandle(core.world(), plugin_id="caller", sub=7)
        reg.run_effect("outer", handle, ctx)
        expected = contract.ReadView(core.world(), plugin_id="inner", sub=7)
        self.assertEqual(draws, [expected.rng("roll", "0").next_u64()])

    def test_action_effect_registry_stays_within_infra_boundary(self) -> None:
        """action_effect_registry 仅绑定 Script.Kernel.contract 与标准库。"""
        imported_scripts = [
            val.__name__
            for val in vars(action_effect_registry).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported_scripts, ["Script.Kernel.contract"])


class ActionEffectSessionIntegrationTest(FastTestCase):
    """集成校验：settle_behavior_effect_data 随会话重建并贯通行为与事件结算"""

    TEST_LEGACY_ID = 998101
    TEST_SCOPED_ID = "test_effect_plugin.scoped"
    TEST_EVENT_ID = "test_effect_plugin.event_effect"

    def tearDown(self) -> None:
        behavior_effect_registry.unregister_settle_behavior_effect(
            self.TEST_LEGACY_ID
        )
        action_effect_registry.unregister_effect(self.TEST_SCOPED_ID)
        action_effect_registry.unregister_effect(self.TEST_EVENT_ID)
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def test_legacy_and_plugin_effects_sync_and_dispatch(self) -> None:
        """旧版效果与契约插件效果同步至 settle_behavior_effect_data 并贯通行为与事件结算。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        self.world.chara(2, "乙")
        called_legacy: list[tuple[int, int]] = []

        @settle_behavior.add_settle_behavior_effect(self.TEST_LEGACY_ID)
        def _legacy_effect(
            character_id: int,
            add_time: int,
            _change: game_type.CharacterStatusChange,
            _now: object,
        ) -> None:
            called_legacy.append((character_id, add_time))

        self.assertIn(self.TEST_LEGACY_ID, constant.settle_behavior_effect_data)
        self.assertTrue(action_effect_registry.has_effect(self.TEST_LEGACY_ID))

        plugin = contract.Plugin("test_effect_plugin")
        meter = plugin.character_field(
            "test_effect_plugin.meter", contract.ValueKind.INT, default=0
        )

        def _plugin_effect(
            handle: contract.WriteHandle,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> None:
            target = ctx.target or ctx.who
            handle.add(meter, ctx.add_time, ctx.who)
            handle.add(meter, 1, target)

        action_effect_registry.register_effect(
            self.TEST_SCOPED_ID, _plugin_effect, owner="test_effect_plugin"
        )
        action_effect_registry.register_effect(
            self.TEST_EVENT_ID,
            lambda h, ctx: h.add(meter, 7, ctx.who),
            owner="test_effect_plugin",
        )
        before = core.state()
        contract.mount_plugins((plugin,))
        core.reset_state(before)
        self.assertIn(self.TEST_SCOPED_ID, constant.settle_behavior_effect_data)
        self.assertIn(self.TEST_EVENT_ID, constant.settle_behavior_effect_data)

        now = game_time.now()
        with kernel_data.scratch():
            behave(1, behavior_id="probe_eff")
            activity.set_target(1, 2)
            change_data = game_type.CharacterStatusChange()
            with mock.patch.dict(
                game_config.config_behavior_effect_data,
                {"probe_eff": [self.TEST_LEGACY_ID, self.TEST_SCOPED_ID]},
            ):
                with (
                    mock.patch.object(settle_behavior.talk, "handle_talk"),
                    mock.patch.object(
                        settle_behavior.second_behavior, "check_second_effect"
                    ),
                    mock.patch.object(settle_behavior, "extra_exp_settle"),
                ):
                    settle_behavior.handle_instruct_data(
                        1, "probe_eff", now, 10, change_data
                    )
            self.assertEqual(called_legacy, [(1, 10)])
            view_after = contract.ReadView(core.world())
            self.assertEqual(view_after.get(meter, "1"), 10)
            self.assertEqual(view_after.get(meter, "2"), 1)

            ev = types.SimpleNamespace(effect=[self.TEST_EVENT_ID])
            with mock.patch.dict(game_config.config_event, {"probe_ev": ev}):
                settle_behavior.handle_event_data(
                    "probe_ev", 1, 5, change_data, now
                )
            self.assertEqual(view_after.get(meter, "1"), 17)

        action_effect_registry.unregister_effect(self.TEST_SCOPED_ID)
        action_effect_registry.unregister_effect(self.TEST_EVENT_ID)
        self.assertNotIn(
            self.TEST_SCOPED_ID, constant.settle_behavior_effect_data
        )
        self.assertNotIn(
            self.TEST_EVENT_ID, constant.settle_behavior_effect_data
        )
        self.assertIn(self.TEST_LEGACY_ID, constant.settle_behavior_effect_data)

    def test_replacement_and_invalid_decorator_safety(self) -> None:
        """经 register_effect 替换旧版效果时派发新处理函数，非法装饰器不污染表。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        legacy_hits: list[int] = []
        replaced_hits: list[str] = []

        @settle_behavior.add_settle_behavior_effect(self.TEST_LEGACY_ID)
        def _old_legacy(
            character_id: int,
            _add_time: int,
            _change: game_type.CharacterStatusChange,
            _now: object,
        ) -> None:
            legacy_hits.append(character_id)

        def _replacement(
            _handle: contract.WriteHandle,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> None:
            replaced_hits.append(ctx.who)

        action_effect_registry.register_effect(
            self.TEST_LEGACY_ID,
            _replacement,
            owner="replacement_owner",
        )
        with kernel_data.scratch():
            behave(1, behavior_id="rest")
            constant.settle_behavior_effect_data[self.TEST_LEGACY_ID](
                1, 5, game_type.CharacterStatusChange(), game_time.now()
            )
        self.assertEqual(legacy_hits, [])
        self.assertEqual(replaced_hits, ["1"])

        before_one = constant.settle_behavior_effect_data.get(1)
        with self.assertRaises(ValueError):

            @settle_behavior.add_settle_behavior_effect(cast(int, True))
            def _bad_bool_effect(
                _cid: int, _t: int, _c: object, _n: object
            ) -> None:
                return None

        self.assertIs(constant.settle_behavior_effect_data.get(1), before_one)

    def test_handle_event_data_skips_unregistered_effect(self) -> None:
        """事件引用未注册的行为效果编号时，handle_event_data 跳过该项并继续执行其余已注册效果。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        hits: list[int] = []

        @settle_behavior.add_settle_behavior_effect(self.TEST_LEGACY_ID)
        def _registered_effect(
            character_id: int,
            _add_time: int,
            _change: game_type.CharacterStatusChange,
            _now: object,
        ) -> None:
            hits.append(character_id)

        ev = types.SimpleNamespace(
            effect=[
                "998999",
                "unregistered_plugin.effect",
                str(self.TEST_LEGACY_ID),
            ]
        )
        with kernel_data.scratch():
            behave(1, behavior_id="rest")
            with mock.patch.dict(game_config.config_event, {"skip_ev": ev}):
                settle_behavior.handle_event_data(
                    "skip_ev",
                    1,
                    5,
                    game_type.CharacterStatusChange(),
                    game_time.now(),
                )
        self.assertEqual(hits, [1])

    def test_run_behavior_effect_soft_dispatch_and_instruct_skip(self) -> None:
        """run_behavior_effect 派发已登记效果并静默跳过未登记效果，指令结算同样跳过未登记效果。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        hits: list[tuple[int, int]] = []

        @settle_behavior.add_settle_behavior_effect(self.TEST_LEGACY_ID)
        def _registered(
            character_id: int,
            add_time: int,
            _change: game_type.CharacterStatusChange,
            _now: object,
        ) -> None:
            hits.append((character_id, add_time))

        now = game_time.now()
        change = game_type.CharacterStatusChange()
        with kernel_data.scratch():
            behave(1, behavior_id="probe_soft")
            self.assertFalse(
                behavior_effect_registry.run_behavior_effect(
                    998999, 1, 5, change, now
                )
            )
            self.assertTrue(
                behavior_effect_registry.run_behavior_effect(
                    self.TEST_LEGACY_ID, 1, 5, change, now
                )
            )
            with (
                mock.patch.dict(
                    game_config.config_behavior_effect_data,
                    {"probe_soft": [998999, self.TEST_LEGACY_ID]},
                ),
                mock.patch.object(settle_behavior.talk, "handle_talk"),
                mock.patch.object(
                    settle_behavior.second_behavior, "check_second_effect"
                ),
                mock.patch.object(settle_behavior, "extra_exp_settle"),
            ):
                settle_behavior.handle_instruct_data(
                    1, "probe_soft", now, 7, change
                )
        self.assertEqual(hits, [(1, 5), (1, 7)])
