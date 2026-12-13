"""
前提会话重建、软引用离线值与 target: 组合器测试
================================================
验证 Script.Design.handle_premise.premise_registry 按会话重建 constant.handle_premise_data、
<plugin>.<name> 软引用在归属插件未启用时零导入读取清单 [premises] 离线默认值、
活跃插件缺失前提不误回落离线值，以及 target:<premise> 组合器在各调用入口的一致求值。
"""

from __future__ import annotations

from pathlib import Path
import sys
import types
from unittest import mock

from Script.Core import constant
from Script.Design import handle_premise
from Script.Design.handle_premise import premise_registry
from Script.Kernel import contract, core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import (
    talk_common_pools,
    talk_pools,
    talk_test_service,
)
from Script.Modules.plugins import (
    FrozenMapping,
    ManifestCatalog,
    OptionalPluginConfig,
    PluginManifest,
    PythonComponent,
)
from tests import kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase


def _manifest(
    plugin_id: str,
    premises: dict[str, bool | int | float],
    *,
    entry: str | None = None,
    optional_mod: str | None = None,
) -> PluginManifest:
    opt = (
        OptionalPluginConfig(modules=(optional_mod,), default_enabled=False)
        if optional_mod is not None
        else None
    )
    return PluginManifest(
        id=plugin_id,
        kind="gameplay",
        version="0.1.0",
        display_name=plugin_id,
        root=Path(f"/tmp/{plugin_id}"),
        python=PythonComponent(
            package=f"plugins.{plugin_id}",
            optional=opt,
            entry=entry,
        ),
        premises=FrozenMapping(premises),
        default_enabled=(
            False if (entry is not None or opt is not None) else None
        ),
    )


class PremiseSessionAndSoftLookupTest(FastTestCase):
    """覆盖前提会话隔离、未启用插件软引用零导入与 target: 组合器"""

    def tearDown(self) -> None:
        for name in (
            "test_prem_plugin.flag",
            "test_prem_plugin.weight",
            "test_prem_plugin.rollback",
            "test_prem_legacy_dup",
        ):
            premise_registry.unregister_premise(name)
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_plugin_premises_rebuild_across_mount_unmount_and_rollback(
        self,
    ) -> None:
        """插件前提仅在归属活跃时进入 handle_premise_data，卸载或载入失败后自动移除。"""
        plugin = contract.Plugin("test_prem_plugin")

        @premise_registry.add_premise(
            "test_prem_plugin.flag", owner="test_prem_plugin"
        )
        def _flag(cid: int) -> int:
            return 1 if cid == 1 else 0

        self.assertNotIn("test_prem_plugin.flag", constant.handle_premise_data)
        self.assertIn("urinate_le_79", constant.handle_premise_data)
        self.assertIn("hunger.le_79", constant.handle_premise_data)

        contract.mount_plugins((plugin,))
        self.assertIn("test_prem_plugin.flag", constant.handle_premise_data)
        self.assertNotIn("hunger.le_79", constant.handle_premise_data)
        self.assertEqual(
            handle_premise.handle_premise("test_prem_plugin.flag", 1), 1
        )
        self.assertEqual(
            handle_premise.handle_premise("test_prem_plugin.flag", 0), 0
        )

        contract.unmount_plugins()
        self.assertNotIn("test_prem_plugin.flag", constant.handle_premise_data)
        self.assertIn("urinate_le_79", constant.handle_premise_data)

        bad_mod = types.ModuleType("test_prem_rollback_mod")

        def _boom() -> None:
            raise RuntimeError("boom")

        _boom.__module__ = bad_mod.__name__
        core.on_load(_boom)
        premise_registry.register_premise(
            "test_prem_plugin.rollback",
            lambda _cid: 1,
            owner=bad_mod.__name__,
        )
        with self.assertRaises(RuntimeError):
            core.load((bad_mod,))
        self.assertNotIn(
            "test_prem_plugin.rollback", constant.handle_premise_data
        )

    def test_duplicate_premise_registration_rejected(self) -> None:
        """重复注册同名常驻前提或插件前提均抛出 ValueError。"""
        premise_registry.register_premise("test_prem_legacy_dup", lambda _c: 1)
        with self.assertRaises(ValueError):
            premise_registry.register_premise(
                "test_prem_legacy_dup", lambda _c: 0
            )
        with self.assertRaises(ValueError):
            premise_registry.register_premise(
                "test_prem_legacy_dup", lambda _c: 0, owner="test_prem_plugin"
            )

        premise_registry.register_premise(
            "test_prem_plugin.weight", lambda _c: 2, owner="test_prem_plugin"
        )
        with self.assertRaises(ValueError):
            premise_registry.register_premise(
                "test_prem_plugin.weight",
                lambda _c: 3,
                owner="test_prem_plugin",
            )

    def test_soft_lookup_reads_inactive_manifest_without_importing(
        self,
    ) -> None:
        """未启用插件的 <plugin>.<name> 与 target:<plugin>.<name> 仅读清单离线值且零导入。"""
        ghost_mod = "plugins.ghost_never_imported_xyz"
        self.assertNotIn(ghost_mod, sys.modules)
        catalog = ManifestCatalog(
            (
                _manifest(
                    "ghost_never_imported_xyz",
                    {"le_79": True, "ge_80": False, "score": 2.5},
                    entry=f"{ghost_mod}:PLUGIN",
                ),
                _manifest(
                    "ns.sub",
                    {"ready": True},
                    entry="plugins.ns_sub_never_imported:PLUGIN",
                ),
            )
        )

        self.assertEqual(
            premise_registry.lookup_premise_off_value(
                "ghost_never_imported_xyz.le_79", catalog=catalog
            ),
            1,
        )
        self.assertEqual(
            premise_registry.lookup_premise_off_value(
                "ghost_never_imported_xyz.ge_80", catalog=catalog
            ),
            0,
        )
        self.assertEqual(
            premise_registry.lookup_premise_off_value(
                "ghost_never_imported_xyz.score", catalog=catalog
            ),
            2.5,
        )
        self.assertEqual(
            premise_registry.lookup_premise_off_value(
                "ns.sub.ready", catalog=catalog
            ),
            1,
        )
        self.assertIsNone(
            premise_registry.lookup_premise_off_value(
                "ghost_never_imported_xyz.undeclared", catalog=catalog
            )
        )
        self.assertIsNone(
            premise_registry.lookup_premise_off_value(
                "unknown_plugin.flag", catalog=catalog
            )
        )

        target_true = premise_registry.resolve_premise(
            "target:ghost_never_imported_xyz.le_79", catalog=catalog
        )
        target_false = premise_registry.resolve_premise(
            "target:ghost_never_imported_xyz.ge_80", catalog=catalog
        )
        self.assertIsNotNone(target_true)
        self.assertIsNotNone(target_false)
        assert target_true is not None and target_false is not None
        self.assertEqual(target_true(1), 1)
        self.assertEqual(target_false(1), 0)
        self.assertNotIn(ghost_mod, sys.modules)

    def test_active_plugin_does_not_fall_back_to_manifest_off_value(
        self,
    ) -> None:
        """归属插件已启用时，未注册的前提不得回落到清单 [premises] 离线值。"""
        plugin = contract.Plugin("test_prem_plugin")
        catalog = ManifestCatalog(
            (
                _manifest(
                    "test_prem_plugin",
                    {"missing_when_on": True},
                    entry="plugins.test_prem_plugin:PLUGIN",
                ),
            )
        )
        self.assertEqual(
            premise_registry.lookup_premise_off_value(
                "test_prem_plugin.missing_when_on", catalog=catalog
            ),
            1,
        )
        contract.mount_plugins((plugin,))
        self.assertIsNone(
            premise_registry.lookup_premise_off_value(
                "test_prem_plugin.missing_when_on", catalog=catalog
            )
        )
        self.assertIsNone(
            premise_registry.resolve_premise(
                "test_prem_plugin.missing_when_on", catalog=catalog
            )
        )
        self.assertIsNone(
            premise_registry.resolve_premise(
                "target:test_prem_plugin.missing_when_on", catalog=catalog
            )
        )

    def test_target_combinator_and_callers_use_resolved_premises(self) -> None:
        """target:<premise> 对交互对象求值，且口上池与测试服务均支持软引用与 target:。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "甲")
        plugin = contract.Plugin("test_prem_plugin")
        premise_registry.register_premise(
            "test_prem_plugin.flag",
            lambda cid: 1 if cid == 0 else 0,
            owner="test_prem_plugin",
        )
        contract.mount_plugins((plugin,))

        self.assertIsNone(premise_registry.resolve_premise("target:"))
        self.assertIsNone(
            premise_registry.resolve_premise(
                "target:target:test_prem_plugin.flag"
            )
        )
        self.assertIsNone(
            premise_registry.resolve_premise("target:nonexistent_premise_xyz")
        )

        catalog = ManifestCatalog(
            (
                _manifest(
                    "ghost_off",
                    {"le_79": True, "ge_80": False},
                    entry="plugins.ghost_off:PLUGIN",
                ),
            )
        )
        with (
            kernel_data.scratch(),
            mock.patch("Script.Modules.plugins.MANIFESTS", catalog),
        ):
            behave(1, behavior_id="rest")
            activity.set_target(1, 0)
            self.assertEqual(
                handle_premise.handle_premise("test_prem_plugin.flag", 1), 0
            )
            self.assertEqual(
                handle_premise.handle_premise(
                    "target:test_prem_plugin.flag", 1
                ),
                1,
            )
            self.assertEqual(
                handle_premise.handle_premise("ghost_off.le_79", 1), 1
            )
            self.assertEqual(
                handle_premise.handle_premise("target:ghost_off.le_79", 1), 1
            )
            self.assertEqual(
                handle_premise.handle_premise("ghost_off.ge_80", 1), 0
            )

            weight, cache = handle_premise.get_weight_from_premise_dict(
                ("target:test_prem_plugin.flag", "ghost_off.le_79"),
                1,
                {},
                unconscious_pass_flag=True,
            )
            self.assertEqual(weight, 2)
            self.assertEqual(cache["target:test_prem_plugin.flag"], 1)
            self.assertEqual(cache["ghost_off.le_79"], 1)

            snap = talk_pools.TalkSnapshot(
                character_id=1,
                target_id=0,
                behavior_id="rest",
                action_behavior_id="rest",
                character_adv=1,
                target_adv=0,
                character_version=0,
                target_version=0,
                use_generic_talk=False,
                chara_talk_mult=1.0,
                special_mult=1.0,
                unconscious_pass_flag=True,
                _premise_cache_box=[{}],
                _special_groups_box=[],
            )
            self.assertTrue(snap.eval_predicate("target:test_prem_plugin.flag"))
            self.assertTrue(snap.eval_predicate("ghost_off.le_79"))
            self.assertFalse(snap.eval_predicate("ghost_off.ge_80"))

            common_snap = talk_common_pools.CommonTalkSnapshot(
                target_id=1,
                action_behavior_id="rest",
                need_unconscious_premise=False,
                need_self_gag_premise=False,
                need_target_gag_premise=False,
            )
            self.assertTrue(common_snap.eval_predicate("ghost_off.le_79"))
            self.assertFalse(common_snap.eval_predicate("ghost_off.ge_80"))

            self.assertEqual(
                talk_test_service._premise_met(
                    "target:test_prem_plugin.flag", 1
                ),
                1,
            )
            self.assertEqual(
                talk_test_service._premise_met("ghost_off.le_79", 1), 1
            )
            with self.assertRaises(KeyError):
                talk_test_service._premise_met("definitely_missing_xyz", 1)

    def test_rebuild_triggers_dict_proxy_setitem_and_preserves_unmanaged(
        self,
    ) -> None:
        """会话重建通过下标写入触发字典代理（如性能分析代理），并保留表外直写条目。"""
        setitem_keys: list[str] = []

        class _Proxy(dict):
            def __setitem__(self, key: str, value: object) -> None:
                setitem_keys.append(key)
                super().__setitem__(key, value)

        def custom_fn(_cid: int) -> float:
            return 9.0

        proxy = _Proxy(constant.handle_premise_data)
        proxy["unmanaged_direct_entry"] = custom_fn
        setitem_keys.clear()

        with mock.patch.object(constant, "handle_premise_data", proxy):
            premise_registry.register_premise(
                "test_prem_plugin.flag",
                lambda _cid: 2.0,
                owner="test_prem_plugin",
            )
            plugin = contract.Plugin("test_prem_plugin")
            contract.mount_plugins((plugin,))
            self.assertIn("test_prem_plugin.flag", setitem_keys)
            self.assertIs(proxy["unmanaged_direct_entry"], custom_fn)
            contract.unmount_plugins()
            self.assertNotIn("test_prem_plugin.flag", proxy)
            self.assertIs(proxy["unmanaged_direct_entry"], custom_fn)
