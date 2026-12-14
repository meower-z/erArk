from __future__ import annotations

import types
from typing import cast
from unittest import mock

from plugins import status_tag_registry
from Script.Config import normal_config
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import status_tag_service
from tests import kernel_data
from tests.fast.base import FastTestCase


class StatusTagRegistryUnitTest(FastTestCase):
    def test_validates_inputs_and_return_types(self) -> None:
        """非法名称、归属、排序位、角色键与非法返回值在边界立即报错。"""
        reg = status_tag_registry.StatusTagRegistry()
        with self.assertRaises(ValueError):
            reg.register("", lambda _v, _w: None, owner="alpha")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad",
                cast(status_tag_registry.StatusTagHandler, 123),
                owner="alpha",
            )
        with self.assertRaises(ValueError):
            reg.register("alpha.bad", lambda _v, _w: None, owner="")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad",
                lambda _v, _w: None,
                owner="alpha",
                order=cast(int, True),
            )
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad",
                lambda _v, _w: None,
                owner="alpha",
                display_group=cast(str, 17),
            )
        with self.assertRaises(ValueError):
            reg.register(
                "alpha.bad",
                lambda _v, _w: None,
                owner="alpha",
                display_group="",
            )

        with self.assertRaises(ValueError):
            status_tag_registry.StatusTagContext("")
        with self.assertRaises(TypeError):
            status_tag_registry.StatusTagContext("0", is_player=cast(bool, 1))
        with self.assertRaises(TypeError):
            status_tag_registry.StatusTagContext(
                "0", action_start=cast(int, True)
            )
        with self.assertRaises(TypeError):
            status_tag_registry.StatusTagContext(
                "0", action_start=cast(int, "12")
            )
        with self.assertRaises(ValueError):
            status_tag_registry.StatusTagContext("0", action_start=-1)
        self.assertEqual(
            status_tag_registry.StatusTagContext("0", action_start=0),
            status_tag_registry.StatusTagContext("0", False, 0),
        )

        bad_handler = cast(
            status_tag_registry.StatusTagHandler, lambda _v, _c: "not-a-tag"
        )
        reg.register("alpha.wrong", bad_handler, owner="alpha")
        view = contract.ReadView(core.World(clock=10))
        ctx_zero = status_tag_registry.StatusTagContext("0", is_player=True)
        with self.assertRaises(TypeError):
            reg.collect_tags(
                view, cast(status_tag_registry.StatusTagContext, "0")
            )
        with self.assertRaises(TypeError):
            reg.collect_tags(view, ctx_zero)
        for bad_groups in ("vitals", b"vitals", 123, [17]):
            with self.assertRaises(TypeError):
                reg.collect_tags(
                    view,
                    ctx_zero,
                    hidden_groups=cast(tuple[str, ...], bad_groups),
                )
        with self.assertRaises(ValueError):
            reg.collect_tags(view, ctx_zero, hidden_groups=("",))

    def test_orders_by_order_then_registration_and_reads_live_fields(
        self,
    ) -> None:
        reg = status_tag_registry.StatusTagRegistry()
        plugin_a = contract.Plugin("alpha")
        level_a = plugin_a.character_field(
            "alpha.level", contract.ValueKind.INT, default=0
        )

        reg.register(
            "legacy.first",
            lambda _v, _w: status_tag_registry.StatusTag(" <旧1>", "red", ""),
            owner="legacy",
            order=10,
        )
        reg.register(
            "legacy.third",
            lambda _v, _w: status_tag_registry.StatusTag(" <旧3>", "blue", ""),
            owner="legacy",
            order=30,
        )
        reg.register(
            "beta.same_order",
            lambda _v, _w: status_tag_registry.StatusTag(" <乙>", "green", ""),
            owner="beta",
            order=20,
        )
        reg.register(
            "alpha.mid",
            lambda v, c: (
                status_tag_registry.StatusTag(" <高>", "gold", "tip")
                if cast(int, v.get(level_a, c.who)) >= 5
                else None
            ),
            owner="alpha",
            order=20,
        )

        self.assertEqual(
            reg.tag_names(),
            ("legacy.first", "beta.same_order", "alpha.mid", "legacy.third"),
        )

        world = core.World(clock=10)
        world.add_character("1")
        handle = contract.WriteHandle(world)
        view = contract.ReadView(world)
        ctx = status_tag_registry.StatusTagContext("1", action_start=12 * 60)
        handle.set(level_a, 2, "1")
        self.assertEqual(
            [t.text for t in reg.collect_tags(view, ctx)],
            [" <旧1>", " <乙>", " <旧3>"],
        )

        handle.set(level_a, 8, "1")
        self.assertEqual(
            [t.text for t in reg.collect_tags(view, ctx)],
            [" <旧1>", " <乙>", " <高>", " <旧3>"],
        )

        reg.unregister("beta.same_order")
        self.assertEqual(
            reg.tag_names(), ("legacy.first", "alpha.mid", "legacy.third")
        )

        reg.unregister("alpha.mid")
        self.assertEqual(reg.tag_names(), ("legacy.first", "legacy.third"))

    def test_handlers_get_their_own_read_only_random_stream(self) -> None:
        reg = status_tag_registry.StatusTagRegistry()
        world = core.World(clock=10)
        draws: list[int] = []
        seen: list[status_tag_registry.StatusTagContext] = []

        def record(
            view: contract.ReadView,
            context: status_tag_registry.StatusTagContext,
        ) -> None:
            self.assertFalse(hasattr(view, "set"))
            seen.append(context)
            draws.append(view.rng("roll", context.who).next_u64())

        owners = ("alpha", "beta", "alpha")
        for i, owner in enumerate(owners):
            reg.register(str(i), record, owner=owner)
        ctx = status_tag_registry.StatusTagContext(
            "1", is_player=False, action_start=720
        )
        reg.collect_tags(contract.ReadView(world, plugin_id="caller"), ctx)
        self.assertEqual(seen, [ctx, ctx, ctx])
        self.assertEqual(
            draws,
            [
                contract.ReadView(world, plugin_id=owner)
                .rng("roll", "1")
                .next_u64()
                for owner in owners
            ],
        )

    def test_collect_tags_filters_hidden_display_groups_without_calling_handler(
        self,
    ) -> None:
        """collect_tags 跳过隐藏分组项且不调用其处理函数，未分组与其他分组项保留。"""
        reg = status_tag_registry.StatusTagRegistry()
        called: list[str] = []

        def _vital(
            _v: contract.ReadView, _c: status_tag_registry.StatusTagContext
        ) -> status_tag_registry.StatusTag:
            called.append("vital")
            return status_tag_registry.StatusTag(" <生>", "beige", "vital")

        def _other(
            _v: contract.ReadView, _c: status_tag_registry.StatusTagContext
        ) -> status_tag_registry.StatusTag:
            called.append("other")
            return status_tag_registry.StatusTag(" <他>", "coral", "other")

        def _plain(
            _v: contract.ReadView, _c: status_tag_registry.StatusTagContext
        ) -> status_tag_registry.StatusTag:
            called.append("plain")
            return status_tag_registry.StatusTag(" <无>", "standard", "")

        reg.register(
            "alpha.vital",
            _vital,
            owner="alpha",
            order=10,
            display_group="vitals",
        )
        reg.register(
            "alpha.other",
            _other,
            owner="alpha",
            order=20,
            display_group="extra",
        )
        reg.register("alpha.plain", _plain, owner="alpha", order=30)

        view = contract.ReadView(core.World(clock=10))
        ctx = status_tag_registry.StatusTagContext("0", is_player=True)
        self.assertEqual(
            [t.text for t in reg.collect_tags(view, ctx)],
            [" <生>", " <他>", " <无>"],
        )
        self.assertEqual(called, ["vital", "other", "plain"])

        called.clear()
        self.assertEqual(
            [
                t.text
                for t in reg.collect_tags(view, ctx, hidden_groups=("vitals",))
            ],
            [" <他>", " <无>"],
        )
        self.assertEqual(called, ["other", "plain"])

        called.clear()
        reg.register(
            "alpha.vital",
            _vital,
            owner="alpha",
            order=10,
            display_group="extra",
        )
        self.assertEqual(
            [
                t.text
                for t in reg.collect_tags(view, ctx, hidden_groups=("vitals",))
            ],
            [" <生>", " <他>", " <无>"],
        )
        self.assertEqual(called, ["vital", "other", "plain"])

    def test_status_tag_registry_stays_within_infra_boundary(self) -> None:
        """status_tag_registry 仅绑定 Script.Kernel.contract 与标准库。"""
        imported_scripts = [
            val.__name__
            for val in vars(status_tag_registry).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported_scripts, ["Script.Kernel.contract"])


class StatusTagSessionIntegrationTest(FastTestCase):
    """核对旧版标识与饥饿插件标识的登记排序及插件挂载隔离。"""

    def tearDown(self) -> None:
        status_tag_registry.unregister_tag("test_tag_plugin.marker")
        status_tag_registry.unregister_tag("test_tag_plugin.vital")
        status_tag_registry.unregister_tag("test_tag_plugin.partial")
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def test_legacy_tags_and_plugin_tag_order_and_evaluation(
        self,
    ) -> None:
        """核对内置标识与饥饿插件标识顺序不变，新登记插件标识按排序位插入并生效。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        self.assertIs(
            status_tag_service.StatusTag, status_tag_registry.StatusTag
        )
        self.assertEqual(len(status_tag_registry.tag_names()), 18)
        self.assertEqual(status_tag_registry.tag_names()[3], "hunger.hungry")

        plugin = contract.Plugin("test_tag_plugin")
        flag = plugin.character_field(
            "test_tag_plugin.active", contract.ValueKind.BOOL, default=False
        )
        status_tag_registry.register_tag(
            "test_tag_plugin.marker",
            lambda view, ctx: (
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识")
                if view.get(flag, ctx.who)
                else status_tag_registry.StatusTag(style="coral")
            ),
            owner="test_tag_plugin",
            order=35,
        )
        contract.mount_plugins((plugin,))
        names = status_tag_registry.tag_names()
        self.assertIn("test_tag_plugin.marker", names)
        self.assertEqual(
            names.index("test_tag_plugin.marker"),
            names.index("legacy.angry") + 1,
        )
        self.assertEqual(
            names.index("hunger.hungry"),
            names.index("test_tag_plugin.marker") + 1,
        )

        with kernel_data.scratch() as world:
            contract.WriteHandle(world).set(flag, True, "1")
            tags = status_tag_service.status_tags(1)
            self.assertEqual(len(tags), 18)
            self.assertEqual(
                tags[names.index("test_tag_plugin.marker")],
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识"),
            )

        status_tag_registry.unregister_tag("test_tag_plugin.marker")
        self.assertNotIn(
            "test_tag_plugin.marker", status_tag_registry.tag_names()
        )
        self.assertEqual(len(status_tag_service.status_tags(1)), 17)

    def test_status_tags_filters_display_groups_and_localizes_safely(
        self,
    ) -> None:
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        plugin = contract.Plugin("test_tag_plugin")
        vital_calls: list[str] = []
        partial_contexts: list[status_tag_registry.StatusTagContext] = []

        def _vital_tag(
            _view: contract.ReadView,
            context: status_tag_registry.StatusTagContext,
        ) -> status_tag_registry.StatusTag:
            vital_calls.append(context.who)
            return status_tag_registry.StatusTag(" <测生>", "beige", "生理提示")

        def _partial_tag(
            _view: contract.ReadView,
            context: status_tag_registry.StatusTagContext,
        ) -> status_tag_registry.StatusTag:
            partial_contexts.append(context)
            return status_tag_registry.StatusTag(" <测标>", "coral", "")

        status_tag_registry.register_tag(
            "test_tag_plugin.vital",
            _vital_tag,
            owner="test_tag_plugin",
            order=45,
            display_group=status_tag_service.DISPLAY_GROUP_VITALS,
        )
        status_tag_registry.register_tag(
            "test_tag_plugin.partial",
            _partial_tag,
            owner="test_tag_plugin",
            order=46,
        )
        contract.mount_plugins((plugin,))

        with kernel_data.scratch() as world:
            reg_hidden = status_tag_registry.collect_tags(
                contract.ReadView(world),
                status_tag_registry.StatusTagContext("0", is_player=True),
                hidden_groups=(status_tag_service.DISPLAY_GROUP_VITALS,),
            )
            self.assertNotIn(" <测生>", [t.text for t in reg_hidden])
            self.assertIn(" <测标>", [t.text for t in reg_hidden])
            self.assertEqual(vital_calls, [])

            partial_contexts.clear()
            start_dt = game_time.now().replace(hour=12, minute=30)
            activity.update_behavior(0, start_time=start_dt)
            with mock.patch.dict(
                normal_config.system_setting.draw_setting, {17: 0}
            ):
                player_hidden = status_tag_service.status_tags(0)
                npc_visible = status_tag_service.status_tags(1)
            self.assertNotIn(" <测生>", [t.text for t in player_hidden])
            self.assertIn(" <测标>", [t.text for t in player_hidden])
            self.assertIn(" <测生>", [t.text for t in npc_visible])
            self.assertEqual(vital_calls, ["1"])
            self.assertEqual(
                partial_contexts,
                [
                    status_tag_registry.StatusTagContext(
                        "0",
                        is_player=True,
                        action_start=game_time.minutes(start_dt),
                    ),
                    status_tag_registry.StatusTagContext(
                        "1",
                        is_player=False,
                        action_start=game_time.minutes(
                            activity.start_datetime(1)
                        ),
                    ),
                ],
            )

            translated_calls: list[str] = []
            translations = {
                " <测生>": " <Vital>",
                "生理提示": "Vital tooltip",
                " <测标>": " <Badge>",
            }

            def _strict_translate(message: str) -> str:
                if not message:
                    raise AssertionError("_('') must not be called")
                translated_calls.append(message)
                return translations.get(message, message)

            with (
                mock.patch.dict(
                    normal_config.system_setting.draw_setting, {17: 1}
                ),
                mock.patch.object(status_tag_service, "_", _strict_translate),
            ):
                localized = status_tag_service.status_tags(0)
            self.assertIn(
                status_tag_registry.StatusTag(
                    " <Vital>", "beige", "Vital tooltip"
                ),
                localized,
            )
            self.assertIn(
                status_tag_registry.StatusTag(" <Badge>", "coral", ""),
                localized,
            )
            self.assertNotIn("", translated_calls)
