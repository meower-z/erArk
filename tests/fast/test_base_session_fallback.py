"""
基础模式回退清理与挂载目录生命周期快速测试
==========================================
验证 enter_base_session 清理失败可选插件留在公共登记表中的登记项、
隔离损坏的可选插件依赖图与同名点前缀常驻插件，以及 mounted_catalog 不在空挂载时泄露。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import ModuleType
from unittest import mock

from plugins import (
    clock_beat_registry,
    instruct_registry,
    npc_decision_registry,
)
from Script.Kernel import contract, core
from Script.Modules.plugins import (
    MANIFESTS,
    ManifestCatalog,
    OptionalPluginConfig,
    OptionalPluginSpec,
    PluginKind,
    PluginManifest,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    PythonComponent,
)
from Script.Modules.plugins import session as plugin_session
from Script.Modules.plugins.session import (
    active_plugin_module,
    mounted_catalog,
)
from tests.fast.kernel_toys import KernelTestCase, Toy


def _spec(
    pid: str,
    mod_name: str,
    *,
    kind: PluginKind = "gameplay",
    dependencies: tuple[str, ...] = (),
) -> OptionalPluginSpec:
    return OptionalPluginSpec(
        plugin_id=pid,
        display_name=pid.upper(),
        kind=kind,
        modules=(mod_name,),
        dependencies=dependencies,
    )


class BaseSessionFallbackTest(KernelTestCase):
    """验证基础模式回退的登记表清理、坏依赖隔离与 mounted_catalog 回收"""

    def test_enter_base_session_discards_failed_optional_registrations(
        self,
    ) -> None:
        """可选插件启动失败后切回基础会话时，清理其登记项并保留同名点前缀常驻插件项"""
        base, broken = Toy(), Toy()
        pkg = "tests.fast._broken_optional_pkg"
        stale_owners = ("broken", broken.name("sub"), f"{pkg}.impl")

        def boom() -> None:
            raise RuntimeError("broken on_load")

        def importer(name: str) -> ModuleType:
            for i, owner in enumerate(stale_owners):
                clock_beat_registry.register_beat(
                    f"stale_beat_{i}", lambda _h, _b: None, owner=owner
                )
                npc_decision_registry.register_rule(
                    f"stale_rule_{i}", 0, f"stale_{i}", owner=owner
                )
                instruct_registry.register_instruct(
                    f"stale_instruct_{i}", lambda _h, _c: None, owner=owner
                )
                instruct_registry.register_start_part(
                    f"stale_start_{i}", lambda _h, _c: None, owner=owner
                )
            return sys.modules[name]

        def cleanup() -> None:
            for i in range(len(stale_owners)):
                clock_beat_registry.unregister_beat(f"stale_beat_{i}")
                npc_decision_registry.unregister_rule(f"stale_rule_{i}")
                instruct_registry.unregister_instruct(f"stale_instruct_{i}")
                instruct_registry.unregister_start_part(f"stale_start_{i}")
            clock_beat_registry.unregister_beat("keep_beat")
            clock_beat_registry.unregister_beat("keep_dotted_id")
            instruct_registry.unregister_instruct("keep_instruct")
            instruct_registry.unregister_instruct("keep_dotted_instruct")
            instruct_registry.unregister_start_part("keep_start")
            instruct_registry.unregister_start_part("keep_dotted_start")

        self.addCleanup(cleanup)
        clock_beat_registry.register_beat(
            "keep_beat", lambda _h, _b: None, owner="broken_keeper"
        )
        clock_beat_registry.register_beat(
            "keep_dotted_id", lambda _h, _b: None, owner="broken.always_on"
        )
        instruct_registry.register_instruct(
            "keep_instruct", lambda _h, _c: None, owner="broken_keeper"
        )
        instruct_registry.register_instruct(
            "keep_dotted_instruct",
            lambda _h, _c: None,
            owner="broken.always_on",
        )
        instruct_registry.register_start_part(
            "keep_start", lambda _h, _c: None, owner="broken_keeper"
        )
        instruct_registry.register_start_part(
            "keep_dotted_start",
            lambda _h, _c: None,
            owner="broken.always_on",
        )
        broken.on_load(boom)
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        infra = (
            "clock_beat_registry",
            "instruct_registry",
            "npc_decision_registry",
        )
        reg = PluginRegistry()
        reg.register(_spec("broken", broken.module.__name__))
        for pid in infra:
            reg.register_always_on(pid)
        optional = PythonComponent(
            package=pkg,
            optional=OptionalPluginConfig((broken.module.__name__,)),
        )
        cat = ManifestCatalog(
            (
                *(m for m in MANIFESTS.manifests() if m.id in infra),
                PluginManifest(
                    "broken",
                    "0.1.0",
                    "broken",
                    tmpdir,
                    kind="gameplay",
                    python=optional,
                ),
            )
        )
        session = PluginSession(
            registry=reg, store=PluginStore(tmpdir / "p.json"), catalog=cat
        )
        with self.assertRaisesRegex(RuntimeError, "broken on_load"):
            session.enter_session(
                (base.module,),
                PluginSelection(enabled={"broken": True}),
                importer=importer,
            )
        self.assertIn("stale_beat_0", clock_beat_registry.beat_names())
        self.assertIn("stale_instruct_0", instruct_registry.instruct_ids())
        self.assertIn("stale_start_0", instruct_registry.start_part_names())

        self.assertEqual(session.enter_base_session((base.module,)), ())
        beats = clock_beat_registry.beat_names()
        rules = npc_decision_registry.rule_ids()
        instructs = instruct_registry.instruct_ids()
        starts = instruct_registry.start_part_names()
        for i in range(len(stale_owners)):
            self.assertNotIn(f"stale_beat_{i}", beats)
            self.assertNotIn(f"stale_rule_{i}", rules)
            self.assertNotIn(f"stale_instruct_{i}", instructs)
            self.assertNotIn(f"stale_start_{i}", starts)
        self.assertIn("keep_beat", beats)
        self.assertIn("keep_dotted_id", beats)
        self.assertIn("keep_instruct", instructs)
        self.assertIn("keep_dotted_instruct", instructs)
        self.assertIn("keep_start", starts)
        self.assertIn("keep_dotted_start", starts)
        self.assertEqual(core.loaded_plugins(), (base.module.__name__,))

    def test_enter_base_session_ignores_broken_optional_dag(self) -> None:
        """可选插件存在坏依赖时，enter_base_session 仍仅按常驻插件完成回退且将可选插件记为关闭"""
        base = Toy()
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        reg = PluginRegistry()
        reg.register(
            _spec("orphan", "tests.fast._orphan_mod", dependencies=("ghost",))
        )
        session = PluginSession(
            registry=reg, store=PluginStore(tmpdir / "p.json")
        )
        with self.assertRaises(PluginOrderError):
            session.enter_session((base.module,), PluginSelection())
        self.assertEqual(session.enter_base_session((base.module,)), ())
        self.assertEqual(
            session.active_selection,
            PluginSelection(enabled={"orphan": False}),
        )
        self.assertEqual(core.loaded_plugins(), (base.module.__name__,))

    def test_mounted_catalog_never_leaks_on_empty_or_unmounted_session(
        self,
    ) -> None:
        """自定义目录会话未挂载契约插件或卸载后，mounted_catalog 回退至全局 MANIFESTS"""
        base = Toy()
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        custom_cat = ManifestCatalog(())
        session = PluginSession(
            registry=PluginRegistry(),
            store=PluginStore(tmpdir / "p.json"),
            catalog=custom_cat,
        )
        self.addCleanup(contract.mount_plugins, ())
        session.enter_session((base.module,), PluginSelection())
        self.assertEqual(contract.active_plugins(), ())
        self.assertIs(mounted_catalog(), MANIFESTS)

    def test_mounted_catalog_survives_temporary_remount(self) -> None:
        """临时切空并重新挂载同一插件集后，mounted_catalog 仍返回会话目录。"""
        plugin = contract.Plugin("remount_probe")
        custom_cat = ManifestCatalog(())
        self.addCleanup(contract.mount_plugins, ())
        contract.mount_plugins((plugin,))
        with mock.patch.object(
            plugin_session, "_mounted_catalog", ((plugin,), custom_cat)
        ):
            self.assertIs(mounted_catalog(), custom_cat)
            contract.mount_plugins(())
            self.assertIs(mounted_catalog(), MANIFESTS)
            contract.mount_plugins((plugin,))
            self.assertIs(mounted_catalog(), custom_cat)

    def test_active_plugin_module_resolves_mounted_entry_without_importing(
        self,
    ) -> None:
        """active_plugin_module 仅返回已挂载插件的已载入入口模块，未挂载时返回 None 且零导入。"""
        mod_name = "tests.fast._active_plugin_module_probe"
        fake_mod = ModuleType(mod_name)
        plugin = contract.Plugin("active_mod_probe")
        fake_mod.__dict__["PLUGIN"] = plugin
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest = PluginManifest(
            "active_mod_probe",
            "0.1.0",
            "Probe",
            tmpdir,
            kind="gameplay",
            default_enabled=True,
            python=PythonComponent(
                package=mod_name,
                entry=f"{mod_name}:PLUGIN",
            ),
        )
        cat = ManifestCatalog((manifest,))
        reg = PluginRegistry()
        spec = manifest.to_optional_spec()
        assert spec is not None
        reg.register(spec)
        base = Toy()
        session = PluginSession(
            registry=reg, store=PluginStore(tmpdir / "p.json"), catalog=cat
        )
        self.addCleanup(contract.mount_plugins, ())
        self.addCleanup(sys.modules.pop, mod_name, None)

        self.assertIsNone(active_plugin_module("active_mod_probe"))
        self.assertNotIn(mod_name, sys.modules)

        def importer(name: str) -> ModuleType:
            if name == mod_name:
                sys.modules[mod_name] = fake_mod
                return fake_mod
            return sys.modules[name]

        session.enter_session(
            (base.module,),
            PluginSelection(enabled={"active_mod_probe": True}),
            importer=importer,
        )
        self.assertIs(active_plugin_module("active_mod_probe"), fake_mod)
        self.assertIsNone(active_plugin_module("unknown_plugin"))

        contract.mount_plugins(())
        self.assertIsNone(active_plugin_module("active_mod_probe"))
