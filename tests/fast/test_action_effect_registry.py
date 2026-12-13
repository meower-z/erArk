"""
plugins.action_effect_registry 行动结算效果登记表与 settle_behavior 接入测试
==========================================================================
验证 ActionEffectContext 与 EffectId 边界约束、ActionEffectRegistry 会话重建与覆盖还原、
SyntheticView 纯函数收集、infra 导入边界，以及 constant.settle_behavior_effect_data 与
handle_behavior_data / handle_event_data 的真实联动。
"""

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
    """纯单元校验：边界校验、会话覆盖与还原、SyntheticView 收集与 infra 边界"""

    def test_context_and_registration_validation(self) -> None:
        """非法角色键、负时长、空目标、布尔效果 id 或非法返回值立即报错。"""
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
            reg.register("", lambda _v, _c: (), owner="alpha")
        with self.assertRaises(ValueError):
            reg.register(cast(int, True), lambda _v, _c: (), owner="alpha")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad",
                cast(action_effect_registry.EffectHandler, 123),
                owner="alpha",
            )
        with self.assertRaises(ValueError):
            reg.register("alpha.bad", lambda _v, _c: (), owner="")

        bad_handler = cast(
            action_effect_registry.EffectHandler, lambda _v, _c: []
        )
        reg.register("alpha.wrong", bad_handler, owner="alpha")
        reg.rebuild(("alpha",))
        view = contract.SyntheticView(clock=10, characters={"0": {}})
        ctx = action_effect_registry.ActionEffectContext("0", add_time=5)
        with self.assertRaises(TypeError):
            reg.collect_effect("alpha.wrong", view, ctx)
        with self.assertRaises(KeyError):
            reg.collect_effect("missing.effect", view, ctx)

    def test_rebuild_override_restore_and_synthetic_collect(self) -> None:
        """插件效果可按会话覆盖常驻旧版效果，卸载后自动还原，且支持 SyntheticView 收集。"""
        reg = action_effect_registry.ActionEffectRegistry()
        rebuilds: list[tuple[action_effect_registry.EffectId, ...]] = []

        def listener() -> None:
            rebuilds.append(reg.effect_ids())

        reg.on_rebuild(listener)
        reg.on_rebuild(listener)
        rebuilds.clear()
        reg.rebuild(())
        self.assertEqual(rebuilds, [()])

        plugin = contract.Plugin("alpha")
        score = plugin.character_field(
            "alpha.score", contract.ValueKind.INT, default=0
        )

        reg.register(
            34,
            lambda _v, _c: (),
            owner="legacy",
            always_on=True,
        )
        reg.register(
            34,
            lambda _v, ctx: (score.set(ctx.who, 99),),
            owner="alpha",
        )
        reg.register(
            "alpha.boost",
            lambda _v, ctx: (score.add(ctx.who, ctx.add_time),),
            owner="alpha",
        )

        self.assertTrue(reg.has(34))
        self.assertFalse(reg.has("alpha.boost"))
        entry_before = reg.get(34)
        self.assertIsNotNone(entry_before)
        assert entry_before is not None
        self.assertTrue(entry_before.always_on)

        reg.rebuild(("alpha",))
        self.assertTrue(reg.has("alpha.boost"))
        entry_active = reg.get(34)
        assert entry_active is not None
        self.assertEqual(entry_active.owner, "alpha")
        self.assertFalse(entry_active.always_on)

        view = contract.SyntheticView(clock=10, characters={"1": {}})
        ctx = action_effect_registry.ActionEffectContext(
            "1", add_time=15, target="0"
        )
        self.assertEqual(
            reg.collect_effect(34, view, ctx), (score.set("1", 99),)
        )
        self.assertEqual(
            reg.collect_effect("alpha.boost", view, ctx),
            (score.add("1", 15),),
        )

        reg.rebuild(())
        self.assertFalse(reg.has("alpha.boost"))
        entry_restored = reg.get(34)
        assert entry_restored is not None
        self.assertTrue(entry_restored.always_on)

        reg.unregister(34, owner="legacy")
        self.assertFalse(reg.has(34))

    def test_always_on_incremental_put_and_mode_flip_cleanup(self) -> None:
        """常驻登记走增量 on_put 避免全量重建，同一归属切换 always_on 自动清理旧表。"""
        reg = action_effect_registry.ActionEffectRegistry()
        full_rebuilds = 0
        puts: list[action_effect_registry.EffectId] = []

        def on_full() -> None:
            nonlocal full_rebuilds
            full_rebuilds += 1

        def on_put(entry: action_effect_registry.EffectEntry) -> None:
            puts.append(entry.effect_id)

        reg.on_rebuild(on_full, on_put=on_put)
        self.assertEqual(full_rebuilds, 1)
        reg.register(101, lambda _v, _c: (), owner="legacy", always_on=True)
        reg.register(102, lambda _v, _c: (), owner="legacy", always_on=True)
        self.assertEqual(full_rebuilds, 1)
        self.assertEqual(puts, [101, 102])

        plugin = contract.Plugin("beta")
        counter = plugin.character_field(
            "beta.counter", contract.ValueKind.INT, default=0
        )
        view = contract.SyntheticView(clock=10, characters={"1": {}})
        ctx = action_effect_registry.ActionEffectContext("1", add_time=1)

        reg.register(
            "beta.x",
            lambda _v, c: (counter.set(c.who, 1),),
            owner="beta",
            always_on=False,
        )
        reg.rebuild(("beta",))
        reg.register(
            "beta.x",
            lambda _v, c: (counter.set(c.who, 2),),
            owner="beta",
            always_on=True,
        )
        reg.rebuild(("beta",))
        self.assertEqual(
            reg.collect_effect("beta.x", view, ctx), (counter.set("1", 2),)
        )

        reg.register(
            "beta.x",
            lambda _v, c: (counter.set(c.who, 3),),
            owner="beta",
            always_on=False,
        )
        reg.rebuild(())
        self.assertFalse(reg.has("beta.x"))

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
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_legacy_and_plugin_effects_sync_and_dispatch(self) -> None:
        """旧版效果与契约插件效果同步至 settle_behavior_effect_data 并于卸载后隔离。"""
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
            _view: contract.BaseView,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> contract.Changes:
            target = ctx.target or ctx.who
            return (
                meter.add(ctx.who, ctx.add_time),
                meter.add(target, 1),
            )

        action_effect_registry.register_effect(
            self.TEST_SCOPED_ID, _plugin_effect, owner="test_effect_plugin"
        )
        action_effect_registry.register_effect(
            self.TEST_EVENT_ID,
            lambda _v, ctx: (meter.add(ctx.who, 7),),
            owner="test_effect_plugin",
        )

        self.assertNotIn(
            self.TEST_SCOPED_ID, constant.settle_behavior_effect_data
        )
        self.assertNotIn(
            self.TEST_EVENT_ID, constant.settle_behavior_effect_data
        )

        contract.mount_plugins((plugin,))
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
            view_after = contract.view("test_effect_plugin")
            self.assertEqual(view_after.get(meter, "1"), 10)
            self.assertEqual(view_after.get(meter, "2"), 1)

            ev = types.SimpleNamespace(effect=[self.TEST_EVENT_ID])
            with mock.patch.dict(game_config.config_event, {"probe_ev": ev}):
                settle_behavior.handle_event_data(
                    "probe_ev", 1, 5, change_data, now
                )
            self.assertEqual(
                contract.view("test_effect_plugin").get(meter, "1"), 17
            )

        contract.unmount_plugins()
        self.assertNotIn(
            self.TEST_SCOPED_ID, constant.settle_behavior_effect_data
        )
        self.assertNotIn(
            self.TEST_EVENT_ID, constant.settle_behavior_effect_data
        )
        self.assertIn(self.TEST_LEGACY_ID, constant.settle_behavior_effect_data)

    def test_always_on_replacement_and_invalid_decorator_safety(self) -> None:
        """经 register_effect 替换常驻旧版效果时派发新处理函数，非法装饰器不污染表。"""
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
            _view: contract.BaseView,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> contract.Changes:
            replaced_hits.append(ctx.who)
            return ()

        action_effect_registry.register_effect(
            self.TEST_LEGACY_ID,
            _replacement,
            owner="replacement_owner",
            always_on=True,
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
