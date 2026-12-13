"""
plugins.premise_registry 前提登记表与 handle_premise 接入测试
=============================================================
验证 PremiseRegistry 边界校验、重复前提拒绝、增量 on_put 同步、会话启停与卸载还原、
SyntheticView 纯函数求值、infra 导入边界，以及玩法插件通过 plugins.premise_registry
登记前提后与 constant.handle_premise_data、target: 组合器及软引用的联动。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import types
from typing import cast
from unittest import mock

from plugins import premise_registry as premise_registry_plugin
from Script.Core import constant
from Script.Design import handle_premise
from Script.Design.handle_premise import premise_registry as legacy_bridge
from Script.Kernel import contract, core
from Script.Modules.domains import activity
from Script.Modules.plugins import (
    FrozenMapping,
    ManifestCatalog,
    PluginManifest,
    PythonComponent,
)
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


class PremiseRegistryUnitTest(FastTestCase):
    """纯单元校验：边界校验、重复拒绝、增量通知、SyntheticView 求值与 infra 边界"""

    def test_validation_and_weight_coercion(self) -> None:
        """非法前提名、处理函数、归属、角色键或非数值返回值立即报错，布尔值转为整数权重。"""
        reg = premise_registry_plugin.PremiseRegistry()
        with self.assertRaises(ValueError):
            reg.register("", lambda _v, _w: 1, owner="alpha")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad_fn",
                cast(premise_registry_plugin.PremiseHandler, 123),
                owner="alpha",
            )
        with self.assertRaises(ValueError):
            reg.register("alpha.empty_owner", lambda _v, _w: 1, owner="")
        with self.assertRaises(TypeError):
            reg.register(
                "alpha.bad_flag",
                lambda _v, _w: 1,
                owner="alpha",
                always_on=cast(bool, 1),
            )
        with self.assertRaises(TypeError):
            reg.on_rebuild(cast(Callable[[], None], 123))
        with self.assertRaises(TypeError):
            reg.on_rebuild(
                lambda: None,
                on_put=cast(
                    Callable[[premise_registry_plugin.PremiseEntry], None], 123
                ),
            )

        reg.register(
            "alpha.bool_ok",
            cast(premise_registry_plugin.PremiseHandler, lambda _v, _w: True),
            owner="alpha",
        )
        reg.register(
            "alpha.bad_ret",
            cast(premise_registry_plugin.PremiseHandler, lambda _v, _w: "bad"),
            owner="alpha",
        )
        reg.rebuild(("alpha",))
        view = contract.SyntheticView(clock=10, characters={"1": {}})

        val = reg.collect_premise("alpha.bool_ok", view, "1")
        self.assertEqual(val, 1)
        self.assertIs(type(val), int)

        with self.assertRaises(TypeError):
            reg.collect_premise("alpha.bad_ret", view, "1")
        with self.assertRaises(ValueError):
            reg.collect_premise("alpha.bool_ok", view, "")
        with self.assertRaises(KeyError):
            reg.collect_premise("alpha.missing", view, "1")

    def test_duplicate_rejection_and_owner_scoped_lifecycle(self) -> None:
        """常驻与插件前提互斥拒绝重复登记，按会话活跃归属启停并支持按归属注销。"""
        reg = premise_registry_plugin.PremiseRegistry()
        plugin = contract.Plugin("alpha")
        meter = plugin.character_field(
            "alpha.meter", contract.ValueKind.INT, default=0
        )

        reg.register(
            "legacy.base",
            lambda _v, _w: 1,
            owner="legacy",
            always_on=True,
        )
        with self.assertRaises(ValueError):
            reg.register(
                "legacy.base", lambda _v, _w: 2, owner="legacy", always_on=True
            )
        with self.assertRaises(ValueError):
            reg.register("legacy.base", lambda _v, _w: 2, owner="alpha")

        reg.register(
            "alpha.high",
            lambda v, w: 5.5 if cast(int, v.get(meter, w)) >= 50 else 0,
            owner="alpha",
        )
        with self.assertRaises(ValueError):
            reg.register("alpha.high", lambda _v, _w: 1, owner="alpha")
        with self.assertRaises(ValueError):
            reg.register("alpha.high", lambda _v, _w: 1, owner="beta")
        with self.assertRaises(ValueError):
            reg.register(
                "alpha.high", lambda _v, _w: 1, owner="legacy", always_on=True
            )

        self.assertTrue(reg.has("legacy.base"))
        self.assertFalse(reg.has("alpha.high"))
        self.assertEqual(reg.active_owners(), ())
        self.assertFalse(reg.is_owner_active("alpha"))

        reg.rebuild(("alpha", "alpha"))
        self.assertEqual(reg.active_owners(), ("alpha",))
        self.assertTrue(reg.is_owner_active("alpha"))
        self.assertTrue(reg.has("alpha.high"))
        entry = reg.get("alpha.high")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.owner, "alpha")
        self.assertFalse(entry.always_on)

        view = contract.SyntheticView(
            clock=10,
            characters={"1": {meter: 80}, "2": {meter: 10}},
        )
        self.assertEqual(reg.collect_premise("alpha.high", view, "1"), 5.5)
        self.assertEqual(reg.collect_premise("alpha.high", view, "2"), 0)

        reg.unregister("alpha.high", owner="wrong_owner")
        self.assertTrue(reg.has("alpha.high"))

        reg.rebuild(())
        self.assertFalse(reg.has("alpha.high"))
        self.assertTrue(reg.has("legacy.base"))

        reg.unregister("alpha.high", owner="alpha")
        reg.rebuild(("alpha",))
        self.assertFalse(reg.has("alpha.high"))

        reg.unregister("legacy.base", owner="legacy")
        self.assertFalse(reg.has("legacy.base"))

    def test_always_on_incremental_put_avoids_full_rebuild(self) -> None:
        """常驻前提登记走增量 on_put 通知，避免启动期全量重建。"""
        reg = premise_registry_plugin.PremiseRegistry()
        full_rebuilds = 0
        puts: list[str] = []

        def on_full() -> None:
            nonlocal full_rebuilds
            full_rebuilds += 1

        def on_put(entry: premise_registry_plugin.PremiseEntry) -> None:
            puts.append(entry.name)

        reg.on_rebuild(on_full, on_put=on_put)
        reg.on_rebuild(on_full, on_put=on_put)
        self.assertEqual(full_rebuilds, 2)
        reg.register("p.one", lambda _v, _w: 1, owner="legacy", always_on=True)
        reg.register("p.two", lambda _v, _w: 2, owner="legacy", always_on=True)
        self.assertEqual(full_rebuilds, 2)
        self.assertEqual(puts, ["p.one", "p.two"])
        self.assertEqual(reg.premise_names(), ("p.one", "p.two"))

    def test_premise_registry_stays_within_infra_boundary(self) -> None:
        """plugins.premise_registry 仅绑定 Script.Kernel.contract 与标准库。"""
        imported_scripts = [
            val.__name__
            for val in vars(premise_registry_plugin).values()
            if isinstance(val, types.ModuleType)
            and val.__name__.startswith("Script.")
        ]
        self.assertEqual(imported_scripts, ["Script.Kernel.contract"])


class PremisePluginIntegrationTest(FastTestCase):
    """集成校验：玩法插件直连 plugins.premise_registry 与 handle_premise 桥接"""

    TEST_PREMISE = "test_contract_prem.ge_50"
    TEST_UNMANAGED = "test_contract_prem_unmanaged_direct"

    def tearDown(self) -> None:
        premise_registry_plugin.unregister_premise(self.TEST_PREMISE)
        legacy_bridge.unregister_premise(self.TEST_UNMANAGED)
        constant.handle_premise_data.pop(self.TEST_UNMANAGED, None)
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_contract_plugin_premise_sync_eval_target_and_off_fallback(
        self,
    ) -> None:
        """契约插件直接通过 plugins.premise_registry 登记前提，挂载生效、卸载回落离线值。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        self.world.chara(2, "乙")

        plugin = contract.Plugin("test_contract_prem")
        meter = plugin.character_field(
            "test_contract_prem.meter", contract.ValueKind.INT, default=0
        )

        premise_registry_plugin.register_premise(
            self.TEST_PREMISE,
            lambda view, who: 1 if cast(int, view.get(meter, who)) >= 50 else 0,
            owner="test_contract_prem",
        )

        manifest = PluginManifest(
            id="test_contract_prem",
            kind="gameplay",
            version="0.1.0",
            display_name="test_contract_prem",
            root=Path("/tmp/test_contract_prem"),
            python=PythonComponent(
                package="plugins.test_contract_prem",
                entry="plugins.test_contract_prem:PLUGIN",
            ),
            premises=FrozenMapping({"ge_50": False}),
            default_enabled=False,
        )
        catalog = ManifestCatalog((manifest,))

        self.assertNotIn(self.TEST_PREMISE, constant.handle_premise_data)
        self.assertFalse(premise_registry_plugin.has_premise(self.TEST_PREMISE))
        with mock.patch("Script.Modules.plugins.MANIFESTS", catalog):
            self.assertEqual(
                handle_premise.handle_premise(self.TEST_PREMISE, 1), 0
            )

        contract.mount_plugins((plugin,))
        self.assertIn(self.TEST_PREMISE, constant.handle_premise_data)
        self.assertTrue(premise_registry_plugin.has_premise(self.TEST_PREMISE))

        with kernel_data.scratch():
            contract.submit((meter.set("1", 20), meter.set("2", 80)))
            behave(1, behavior_id="rest")
            activity.set_target(1, 2)

            self.assertEqual(
                premise_registry_plugin.eval_premise(self.TEST_PREMISE, "1"), 0
            )
            self.assertEqual(
                premise_registry_plugin.eval_premise(self.TEST_PREMISE, "2"), 1
            )
            self.assertEqual(
                handle_premise.handle_premise(self.TEST_PREMISE, 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(self.TEST_PREMISE, 2), 1
            )
            self.assertEqual(
                handle_premise.handle_premise(f"target:{self.TEST_PREMISE}", 1),
                1,
            )
            weight, cache = handle_premise.get_weight_from_premise_dict(
                (f"target:{self.TEST_PREMISE}",),
                1,
                {},
                unconscious_pass_flag=True,
            )
            self.assertEqual(weight, 1)
            self.assertEqual(cache[f"target:{self.TEST_PREMISE}"], 1)

        contract.unmount_plugins()
        self.assertNotIn(self.TEST_PREMISE, constant.handle_premise_data)
        self.assertFalse(premise_registry_plugin.has_premise(self.TEST_PREMISE))

    def test_bridge_rejects_unmanaged_direct_entry_collision_symmetrically(
        self,
    ) -> None:
        """常驻与插件前提登记均拒绝覆盖 constant.handle_premise_data 中的表外直写条目。"""

        def _direct(_cid: int) -> float:
            return 3.0

        constant.handle_premise_data[self.TEST_UNMANAGED] = _direct
        with self.assertRaises(ValueError):
            legacy_bridge.register_premise(
                self.TEST_UNMANAGED, lambda _cid: 1.0
            )
        with self.assertRaises(ValueError):
            legacy_bridge.register_premise(
                self.TEST_UNMANAGED,
                lambda _cid: 2.0,
                owner="test_contract_prem",
            )
        self.assertIs(
            constant.handle_premise_data[self.TEST_UNMANAGED], _direct
        )
