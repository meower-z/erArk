"""
plugins.status_tag_registry 角色状态标识登记表与 status_tag_service 接入测试
========================================================================
验证 StatusTagRegistry 的参数校验、排序位与会话活跃归属重建、SyntheticView 纯函数收集、
infra 导入边界，以及与 status_tag_service、core.load 和 contract.mount_plugins 的联动。
"""

from __future__ import annotations

import types
from typing import cast
from unittest.mock import call, patch

from plugins import status_tag_registry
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
                always_on=cast(bool, 1),
            )

        bad_handler = cast(
            status_tag_registry.StatusTagHandler, lambda _v, _w: "not-a-tag"
        )
        reg.register("alpha.wrong", bad_handler, owner="alpha")
        reg.rebuild(("alpha",))
        view = contract.SyntheticView(clock=10, characters={"0": {}})
        with self.assertRaises(ValueError):
            reg.collect_tags(view, "")
        with self.assertRaises(TypeError):
            reg.collect_tags(view, "0")

    def test_rebuilds_in_order_and_collects_with_synthetic_view(self) -> None:
        """按 order、常驻优先与活跃归属顺序重建，纯 SyntheticView 收集并跳过 None。"""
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
            always_on=True,
        )
        reg.register(
            "legacy.third",
            lambda _v, _w: status_tag_registry.StatusTag(" <旧3>", "blue", ""),
            owner="legacy",
            order=30,
            always_on=True,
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
        reg.register(
            "beta.same_order",
            lambda _v, _w: status_tag_registry.StatusTag(" <乙>", "green", ""),
            owner="beta",
            order=20,
        )

        self.assertEqual(reg.tag_names(), ("legacy.first", "legacy.third"))

        reg.rebuild(("beta", "alpha", "beta"))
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

        reg.rebuild(("alpha",))
        self.assertEqual(
            reg.tag_names(), ("legacy.first", "alpha.mid", "legacy.third")
        )

        reg.unregister("alpha.mid")
        self.assertEqual(reg.tag_names(), ("legacy.first", "legacy.third"))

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
        status_tag_registry.unregister_tag("test_tag_plugin.rollback")
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_legacy_tags_registered_and_plugin_tag_toggles_with_session(
        self,
    ) -> None:
        """旧版 18 项标识常驻且顺序不变；插件标识随 mount/unmount 启停并按 order 插槽定位。"""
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
            lambda view, who: (
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识")
                if view.get(flag, who)
                else status_tag_registry.StatusTag(style="coral")
            ),
            owner="test_tag_plugin",
            order=35,
        )
        self.assertNotIn(
            "test_tag_plugin.marker", status_tag_registry.tag_names()
        )

        contract.mount_plugins((plugin,))
        names = status_tag_registry.tag_names()
        self.assertIn("test_tag_plugin.marker", names)
        self.assertNotIn("hunger.hungry", names)
        self.assertEqual(
            names.index("test_tag_plugin.marker"),
            names.index("legacy.angry") + 1,
        )
        self.assertEqual(
            names.index("legacy.urinate"),
            names.index("test_tag_plugin.marker") + 1,
        )

        with kernel_data.scratch():
            contract.submit((flag.set("1", True),))
            with patch.object(contract, "view", wraps=contract.view) as view:
                tags = status_tag_service.status_tags(1)
                owners = [
                    call(status_tag_service.__name__),
                    call("test_tag_plugin"),
                ]
                self.assertCountEqual(view.call_args_list, owners)
                view.reset_mock()
                self.assertEqual(status_tag_service.status_tags(1), tags)
                self.assertCountEqual(view.call_args_list, owners)
            self.assertEqual(len(tags), 18)
            self.assertEqual(
                tags[names.index("test_tag_plugin.marker")],
                status_tag_registry.StatusTag(" <标>", "coral", "测试标识"),
            )

        contract.unmount_plugins()
        self.assertNotIn(
            "test_tag_plugin.marker", status_tag_registry.tag_names()
        )
        self.assertEqual(len(status_tag_service.status_tags(1)), 17)

    def test_failed_core_load_rolls_back_status_tag_activation(self) -> None:
        """core.load 失败回滚后，失败模块登记的状态标识不留在活跃表中。"""
        bad_mod = types.ModuleType("test_status_tag_rollback_mod")

        def _boom() -> None:
            raise RuntimeError("boom")

        _boom.__module__ = bad_mod.__name__
        core.on_load(_boom)
        status_tag_registry.register_tag(
            "test_tag_plugin.rollback",
            lambda _v, _w: status_tag_registry.StatusTag(" <滚>"),
            owner=bad_mod.__name__,
            order=200,
        )
        with self.assertRaises(RuntimeError):
            core.load((bad_mod,))
        self.assertNotIn(
            "test_tag_plugin.rollback", status_tag_registry.tag_names()
        )
