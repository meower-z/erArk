"""
动态会话模式重建与扩展插件清单契约字段快速测试
================================================
覆盖 Schema 单调版本号与等长表替换触发 World 重建、卸载后伪造旧行动与命令拒执行、
plugin.toml 新增 schema_version/[python].entry/[premises]/legacy_reads/actions 字段校验，
以及 PluginSession 按 entry 挂载与零导入禁用插件。
"""

from __future__ import annotations

import itertools
from pathlib import Path
import sys
import tempfile
from types import ModuleType

from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    ManifestCatalog,
    PluginManifestError,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    load_manifest,
    register_discovered_plugins,
)
from tests.fast.base import FastTestCase

_serial = itertools.count()


def _write_manifest(folder: Path, content: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _idle_game() -> GameState:
    return GameState(
        0,
        core.EMPTY_CHARACTERS.set(
            "1",
            Character(
                Action(
                    "1",
                    core.idle.name,
                    None,
                    0,
                    0,
                    ActionStatus.FINISHED,
                    None,
                    True,
                ),
                core.EMPTY_DATA,
            ),
        ),
        core.EMPTY_DATA,
    )


class DynamicSchemaAndManifestContractTest(FastTestCase):
    """验证会话级动态 Schema 重建、禁用回调拒绝与扩展清单契约字段"""

    def tearDown(self) -> None:
        contract.mount_plugins(())
        super().tearDown()

    def test_world_tracks_direct_schema_edits(self) -> None:
        core.load(())
        core.reset_state(_idle_game())
        initial = core.world()
        tables = schema.default_schema()
        key = "probe.direct"
        tables.declare_scalar(key, "global", schema.Int(8))
        try:
            current = core.world()
            self.assertIsNot(current, initial)
            self.assertEqual(current.get_table(None, key), 8)
        finally:
            tables.unregister(key)
        self.assertIsNot(core.world(), current)

    def test_equal_length_schema_swap_rebuilds_world_and_blocks_old_callbacks(
        self,
    ) -> None:
        """等表数插件切换仍递增 Schema.version 并重建 World，旧行动与旧命令不可执行"""
        pa = contract.Plugin("swap_a")
        fa = pa.character_field("val", contract.ValueKind.INT, 1)
        pa.action("act", start=lambda view, act: view.set(fa, 2, act.who))
        pa.command("cmd", lambda view, args: view.set(fa, 3, "1"))

        pb = contract.Plugin("swap_b")
        fb = pb.character_field("val", contract.ValueKind.INT, 10)
        pb.action("act", start=lambda view, act: view.set(fb, 20, act.who))

        core.load(())
        contract.mount_plugins((pa,))
        core.reset_state(_idle_game())
        w1 = core.world()
        v1 = schema.default_schema().version
        n1 = len(schema.default_schema().tables())
        self.assertIn((fa.key, None), w1.layout.character.column_index)
        self.assertIn("swap_a.act", core._actions)

        contract.mount_plugins((pb,))
        v2 = schema.default_schema().version
        n2 = len(schema.default_schema().tables())
        self.assertEqual(n1, n2)
        self.assertGreater(v2, v1)
        core.reset_state(_idle_game())
        w2 = core.world()
        self.assertIsNot(w1, w2)
        self.assertNotIn((fa.key, None), w2.layout.character.column_index)
        self.assertIn((fb.key, None), w2.layout.character.column_index)
        self.assertNotIn("swap_a.act", core._actions)
        with self.assertRaises(RuntimeError):
            contract.run_command("swap_a.cmd")
        with self.assertRaises(RuntimeError):
            core._loop_calls(
                core.start_action,
                Action("1", "swap_a.act", None, 0, 5),
            )

    def test_manifest_parses_contract_fields_and_premises_without_import(
        self,
    ) -> None:
        """解析 schema_version、entry、[premises]、actions 并零导入读取关闭默认值"""
        mod_name = f"plugins._never_imported_contract_{next(_serial)}"
        self.assertNotIn(mod_name, sys.modules)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "hunger_mock",
                (
                    'id = "hunger_mock"\n'
                    'kind = "gameplay"\n'
                    'version = "0.1.0"\n'
                    'display_name = "饥饿示例"\n'
                    "default_enabled = false\n"
                    "schema_version = 2\n"
                    'actions = ["hunger_mock.eat", "legacy_eat"]\n'
                    "\n"
                    "[python]\n"
                    f'entry = "{mod_name}:PLUGIN"\n'
                    "\n"
                    "[premises]\n"
                    "le_79 = true\n"
                    "ge_80 = false\n"
                    "weight = 0.0\n"
                ),
            )
            cat = ManifestCatalog()
            reg = PluginRegistry()
            specs = register_discovered_plugins(root, reg, catalog=cat)
            self.assertEqual(len(specs), 1)
            self.assertNotIn(mod_name, sys.modules)

            m = cat.get("hunger_mock")
            assert m is not None
            self.assertEqual(m.schema_version, 2)
            assert m.python is not None
            self.assertEqual(m.python.package, mod_name)
            self.assertEqual(m.python.entry, f"{mod_name}:PLUGIN")
            self.assertEqual(m.actions, ("hunger_mock.eat", "legacy_eat"))
            self.assertIs(cat.premise_off_value("hunger_mock", "le_79"), True)
            self.assertIs(
                cat.premise_off_value("hunger_mock", "hunger_mock.ge_80"), False
            )
            self.assertEqual(
                cat.premise_off_value("hunger_mock", "weight"), 0.0
            )
            self.assertEqual(cat.owner_for_action("legacy_eat"), m)
            self.assertEqual(cat.owner_for_action("hunger_mock.other"), m)

    def test_manifest_rejects_invalid_contract_fields(self) -> None:
        """非法 schema_version、entry、[premises]、legacy_reads 与冲突 default_enabled 均被拒绝"""
        cases = (
            (
                "bad_schema_zero",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'schema_version = 0\n[python]\npackage = "p"\n',
            ),
            (
                "bad_schema_bool",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'schema_version = true\n[python]\npackage = "p"\n',
            ),
            (
                "bad_entry",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                '[python]\nentry = "not_colon_attr"\n',
            ),
            (
                "bad_premise_val",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                '[python]\npackage = "p"\n[premises]\nle_79 = "yes"\n',
            ),
            (
                "conflict_default",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'default_enabled = true\n[python]\npackage = "p"\n'
                '[python.optional]\nmodules = ["p.mod"]\ndefault_enabled = false\n',
            ),
            (
                "removed_legacy_reads",
                'id = "a"\nkind = "gameplay"\nversion = "0.1.0"\ndisplay_name = "A"\n'
                'legacy_reads = ["body.needs"]\n[python]\npackage = "p"\n',
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, content in cases:
                with self.subTest(case=name):
                    path = _write_manifest(root / name, content)
                    with self.assertRaises(PluginManifestError):
                        load_manifest(path)

    def test_session_mounts_and_unmounts_contract_entry_plugin(self) -> None:
        """PluginSession 仅导入已启用插件的 entry 并挂载，离开会话时干净卸载"""
        p_on = contract.Plugin("sess_on")
        lvl = p_on.character_field("lvl", contract.ValueKind.INT, 5)
        mod_on = ModuleType(f"tests.fast.sess_on_{next(_serial)}")
        mod_on.__dict__["PLUGIN"] = p_on
        sys.modules[mod_on.__name__] = mod_on

        mod_off_name = f"tests.fast.sess_off_never_{next(_serial)}"
        self.assertNotIn(mod_off_name, sys.modules)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "sess_on",
                (
                    'id = "sess_on"\nkind = "gameplay"\nversion = "0.1.0"\n'
                    'display_name = "开"\ndefault_enabled = true\n'
                    f'[python]\nentry = "{mod_on.__name__}:PLUGIN"\n'
                ),
            )
            _write_manifest(
                root / "sess_off",
                (
                    'id = "sess_off"\nkind = "gameplay"\nversion = "0.1.0"\n'
                    'display_name = "关"\ndefault_enabled = false\n'
                    f'[python]\nentry = "{mod_off_name}:PLUGIN"\n'
                ),
            )
            reg = PluginRegistry()
            cat = ManifestCatalog()
            register_discovered_plugins(root, reg, catalog=cat)
            session = PluginSession(
                reg, PluginStore(root / "plugins.json"), catalog=cat
            )
            active = session.enter_session(
                (),
                PluginSelection(enabled={"sess_on": True, "sess_off": False}),
            )
            self.assertEqual(active, ("sess_on",))
            self.assertNotIn(mod_off_name, sys.modules)
            self.assertIs(contract.active_plugin("sess_on"), p_on)
            self.assertIn(lvl.key, schema.default_schema().tables())

            contract.mount_plugins(())
            self.assertEqual(contract.active_plugins(), ())
            self.assertNotIn(lvl.key, schema.default_schema().tables())
