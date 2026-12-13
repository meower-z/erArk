"""
plugins.status_tag_registry 角色状态标识登记表与 status_tag_service 接入测试
========================================================================
验证 StatusTagRegistry 的参数校验、排序位与会话活跃归属重建、SyntheticView 纯函数收集、
infra 导入边界，以及与 status_tag_service、core.load 和 contract.mount_plugins 的联动。
"""

from __future__ import annotations

import types
from typing import cast
from unittest import mock

from plugins import status_tag_registry
from Script.Config import normal_config
from Script.Kernel import contract, core
from Script.Modules.gameplay_resolution import status_tag_service
from tests import kernel_data
from tests.fast.base import FastTestCase


class StatusTagRegistryUnitTest(FastTestCase):
    """纯单元校验：无需内核启动的登记、排序、过滤与 SyntheticView 收集"""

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

        bad_handler = cast(
            status_tag_registry.StatusTagHandler, lambda _v, _w: "not-a-tag"
        )
        reg.register("alpha.wrong", bad_handler, owner="alpha")
        view = contract.SyntheticView(clock=10, characters={"0": {}})
        with self.assertRaises(ValueError):
            reg.collect_tags(view, "")
        with self.assertRaises(TypeError):
            reg.collect_tags(view, "0")
        for bad_groups in ("vitals", b"vitals", 123, [17]):
            with self.assertRaises(TypeError):
                reg.collect_tags(
                    view, "0", hidden_groups=cast(tuple[str, ...], bad_groups)
                )
            with self.assertRaises(TypeError):
                reg.status_tags(
                    "0", hidden_groups=cast(tuple[str, ...], bad_groups)
                )
        with self.assertRaises(ValueError):
            reg.collect_tags(view, "0", hidden_groups=("",))
        with self.assertRaises(ValueError):
            reg.status_tags("0", hidden_groups=("",))

    def test_orders_by_order_then_registration_and_collects_synthetic(
        self,
    ) -> None:
        """按 order 与登记顺序排列，纯 SyntheticView 收集并跳过 None。"""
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
            lambda v, w: (
                status_tag_registry.StatusTag(" <高>", "gold", "tip")
                if cast(int, v.get(level_a, w)) >= 5
                else None
            ),
            owner="alpha",
            order=20,
        )

        self.assertEqual(
            reg.tag_names(),
            ("legacy.first", "beta.same_order", "alpha.mid", "legacy.third"),
        )

        view_low = contract.SyntheticView(
            clock=10, characters={"1": {"alpha.level": 2}}
        )
        self.assertEqual(
            [t.text for t in reg.collect_tags(view_low, "1")],
            [" <旧1>", " <乙>", " <旧3>"],
        )

        view_high = contract.SyntheticView(
            clock=10, characters={"1": {"alpha.level": 8}}
        )
        self.assertEqual(
            [t.text for t in reg.collect_tags(view_high, "1")],
            [" <旧1>", " <乙>", " <高>", " <旧3>"],
        )

        reg.unregister("beta.same_order")
        self.assertEqual(
            reg.tag_names(), ("legacy.first", "alpha.mid", "legacy.third")
        )

        reg.unregister("alpha.mid")
        self.assertEqual(reg.tag_names(), ("legacy.first", "legacy.third"))

    def test_collect_tags_filters_hidden_display_groups_without_calling_handler(
        self,
    ) -> None:
        """collect_tags 跳过隐藏分组项且不调用其处理函数，未分组与其他分组项保留。"""
        reg = status_tag_registry.StatusTagRegistry()
        called: list[str] = []

        def _vital(
            _v: contract.BaseView, _w: str
        ) -> status_tag_registry.StatusTag:
            called.append("vital")
            return status_tag_registry.StatusTag(" <生>", "beige", "vital")

        def _other(
            _v: contract.BaseView, _w: str
        ) -> status_tag_registry.StatusTag:
            called.append("other")
            return status_tag_registry.StatusTag(" <他>", "coral", "other")

        def _plain(
            _v: contract.BaseView, _w: str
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

        view = contract.SyntheticView(clock=10, characters={"0": {}})
        self.assertEqual(
            [t.text for t in reg.collect_tags(view, "0")],
            [" <生>", " <他>", " <无>"],
        )
        self.assertEqual(called, ["vital", "other", "plain"])

        called.clear()
        self.assertEqual(
            [
                t.text
                for t in reg.collect_tags(view, "0", hidden_groups=("vitals",))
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
                for t in reg.collect_tags(view, "0", hidden_groups=("vitals",))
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
    """集成校验：旧版 18 项标识首位接入与契约插件挂载/卸载隔离"""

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
        """旧版 18 项标识顺序不变；登记的插件标识按 order 插槽定位并正确求值。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        self.assertIs(
            status_tag_service.StatusTag, status_tag_registry.StatusTag
        )
        self.assertEqual(len(status_tag_registry.tag_names()), 18)
        self.assertEqual(status_tag_registry.tag_names()[3], "legacy.hunger")

        plugin = contract.Plugin("test_tag_plugin")
        flag = plugin.character_field(
            "test_tag_plugin.active", contract.ValueKind.BOOL, default=False
        )
        status_tag_registry.register_tag(
            "test_tag_plugin.marker",
            lambda view, who: (
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识")
                if view.get(flag, who)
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
            names.index("legacy.hunger"),
            names.index("test_tag_plugin.marker") + 1,
        )

        with kernel_data.scratch():
            contract.submit((flag.set("1", True),))
            tags = status_tag_service.status_tags(1)
            self.assertEqual(len(tags), 19)
            self.assertEqual(
                tags[names.index("test_tag_plugin.marker")],
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识"),
            )

        status_tag_registry.unregister_tag("test_tag_plugin.marker")
        self.assertNotIn(
            "test_tag_plugin.marker", status_tag_registry.tag_names()
        )
        self.assertEqual(len(status_tag_service.status_tags(1)), 18)

    def test_status_tags_filters_display_groups_and_localizes_safely(
        self,
    ) -> None:
        """registry.status_tags 与 status_tag_service 一致遵循分组过滤，且仅本地化非空文本与提示。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        plugin = contract.Plugin("test_tag_plugin")
        vital_calls: list[str] = []

        def _vital_tag(
            _view: contract.BaseView, who: str
        ) -> status_tag_registry.StatusTag:
            vital_calls.append(who)
            return status_tag_registry.StatusTag(" <测生>", "beige", "生理提示")

        status_tag_registry.register_tag(
            "test_tag_plugin.vital",
            _vital_tag,
            owner="test_tag_plugin",
            order=45,
            display_group=status_tag_service.DISPLAY_GROUP_VITALS,
        )
        status_tag_registry.register_tag(
            "test_tag_plugin.partial",
            lambda _v, _w: status_tag_registry.StatusTag(
                " <测标>", "coral", ""
            ),
            owner="test_tag_plugin",
            order=46,
        )
        contract.mount_plugins((plugin,))

        with kernel_data.scratch():
            reg_hidden = status_tag_registry.status_tags(
                "0", hidden_groups=(status_tag_service.DISPLAY_GROUP_VITALS,)
            )
            self.assertNotIn(" <测生>", [t.text for t in reg_hidden])
            self.assertIn(" <测标>", [t.text for t in reg_hidden])
            self.assertEqual(vital_calls, [])

            with mock.patch.dict(
                normal_config.system_setting.draw_setting, {17: 0}
            ):
                player_hidden = status_tag_service.status_tags(0)
                npc_visible = status_tag_service.status_tags(1)
            self.assertNotIn(" <测生>", [t.text for t in player_hidden])
            self.assertIn(" <测标>", [t.text for t in player_hidden])
            self.assertIn(" <测生>", [t.text for t in npc_visible])
            self.assertEqual(vital_calls, ["1"])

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
