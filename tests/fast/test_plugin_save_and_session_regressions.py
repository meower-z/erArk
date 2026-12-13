"""
插件清单、会话生命周期与存档隔离回归测试
========================================
覆盖清单默认开关与常驻 entry 挂载、on_settled/草稿/回滚停放命名空间保留、
插件存档键归属校验、会话错误恢复与离开顺序，以及已收尾打断行动读档规整。
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from unittest import mock

from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    ManifestCatalog,
    PluginManifest,
    PluginManifestError,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    PythonComponent,
    load_manifest,
    register_discovered_plugins,
)
from Script.Modules.save_load import index, kernel_state, plugin_saves, upgrade
from tests.fast.base import FastTestCase

_serial = itertools.count()


def _toy_module(prefix: str) -> ModuleType:
    mod = ModuleType(f"tests.fast.{prefix}_{next(_serial)}")
    sys.modules[mod.__name__] = mod
    return mod


def _idle_game(clock: int = 10, chars: tuple[str, ...] = ("1",)) -> GameState:
    return GameState(
        clock,
        core.EMPTY_CHARACTERS.update(
            {
                who: Character(
                    Action(
                        who,
                        core.idle.name,
                        None,
                        clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    ),
                    core.EMPTY_DATA,
                )
                for who in chars
            }
        ),
        core.EMPTY_DATA,
    )


def _write_manifest(folder: Path, content: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / MANIFEST_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


class PluginSaveAndSessionRegressionsTest(FastTestCase):
    """验证清单解析、会话回滚、停放存档与键归属隔离的审查回归用例"""

    def tearDown(self) -> None:
        contract.unmount_plugins()
        super().tearDown()

    def test_manifest_default_enabled_and_always_on_entry_mounting(
        self,
    ) -> None:
        """无 entry/optional 的顶层 default_enabled 报错；无 default_enabled 的 entry 常驻挂载"""
        p_always = contract.Plugin("always_entry")
        fld = p_always.global_field("tick", contract.ValueKind.INT, 1)
        mod = ModuleType("tests.fast.always_entry_mod")
        mod.__dict__["PLUGIN"] = p_always

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = _write_manifest(
                root / "bad_default",
                (
                    'id = "bad_default"\nkind = "infra"\nversion = "0.1.0"\n'
                    'display_name = "坏清单"\ndefault_enabled = false\n'
                    '[python]\npackage = "plugins.bad_default"\n'
                ),
            )
            with self.assertRaises(PluginManifestError):
                load_manifest(bad)

            good_dir = root / "good"
            _write_manifest(
                good_dir / "always_entry",
                (
                    'id = "always_entry"\nkind = "infra"\nversion = "0.1.0"\n'
                    'display_name = "常驻契约"\nschema_version = 2\n'
                    f'[python]\nentry = "{mod.__name__}:PLUGIN"\n'
                ),
            )
            reg = PluginRegistry()
            cat = ManifestCatalog()
            register_discovered_plugins(good_dir, reg, catalog=cat)
            session = PluginSession(
                reg, PluginStore(root / "plugins.json"), catalog=cat
            )
            active_opt = session.enter_session(
                (), PluginSelection(), importer=lambda name: mod
            )
            self.assertEqual(active_opt, ())
            self.assertIs(contract.active_plugin("always_entry"), p_always)
            self.assertIn(fld.key, schema.default_schema().tables())
            world = core.World(schema.default_schema(), clock=0)
            world.set_table(None, fld.key, 42)
            doc = kernel_state.encode_world(world)
            block = doc["plugins"][p_always.id]
            self.assertEqual(block["version"], 2)
            loaded = kernel_state.decode_world(doc, tagged=True)
            self.assertEqual(loaded.get_table(None, fld.key), 42)
            block["version"] = 3
            with self.assertRaisesRegex(index.SaveRefused, p_always.id):
                kernel_state.decode_world(doc, tagged=True)
            session.leave_session(())
            self.assertEqual(contract.active_plugins(), ())

    def test_settled_gamestate_encode_and_rollback_preserve_plugins_and_parked(
        self,
    ) -> None:
        """on_settled 路径与选行动草稿存档均剥离活跃键并保留停放命名空间，回滚不丢停放数据"""
        p_on = contract.Plugin("active_save")
        val = p_on.character_field("val", contract.ValueKind.INT, 0)
        p_off = contract.Plugin("parked_save")
        off_flag = p_off.global_field("flag", contract.ValueKind.BOOL, False)

        core.load(())
        contract.mount_plugins((p_on, p_off))
        core.reset_state(_idle_game(clock=20, chars=("1",)))
        w = core.world()
        w.set_table("1", val.key, 42)
        w.set_table(None, off_flag.key, True)
        seed_doc = kernel_state.encode_world(w)

        contract.mount_plugins((p_on,))
        decoded = kernel_state.decode_world(seed_doc, tagged=True)
        core.reset_world(decoded)
        self.assertIn("parked_save", plugin_saves.parked_plugins(core.world()))

        prev_settled = kernel_state._settled
        prev_world_settled = kernel_state._world_settled
        try:
            kernel_state.on_settled(lambda g: g)
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(index, "SAVE_DIR", tmp):
                    kernel_state.write("tk_slot", {})
                    saved_doc = json.loads(
                        Path(index.file("tk_slot", index.SAVE_FILE)).read_text(
                            encoding="utf-8"
                        )
                    )
            self.assertNotIn(val.key, saved_doc["characters"]["1"]["data"])
            self.assertNotIn(plugin_saves.PARKED_PLUGINS_KEY, saved_doc["data"])
            self.assertEqual(
                saved_doc["plugins"]["active_save"]["data"]["characters"]["1"][
                    val.key
                ],
                42,
            )
            self.assertEqual(
                saved_doc["plugins"]["parked_save"],
                seed_doc["plugins"]["parked_save"],
            )

            draft = core.begin_pick_draft()
            try:
                draft_doc = kernel_state._encode_current_world()
            finally:
                core.end_pick_draft(draft)
            self.assertNotIn(val.key, draft_doc["characters"]["1"]["data"])
            self.assertEqual(
                draft_doc["plugins"]["parked_save"],
                seed_doc["plugins"]["parked_save"],
            )
        finally:
            kernel_state._settled = prev_settled
            kernel_state._world_settled = prev_world_settled

        before_state = core.state()
        core._world_rt.rollback_step(
            core.World(schema.default_schema()), 0, before_state
        )
        self.assertIn("parked_save", plugin_saves.parked_plugins(core.world()))

    def test_decode_plugins_rejects_unowned_keys(self) -> None:
        """插件存档块包含未声明的全局或角色键时拒绝解码，防止跨命名空间覆写"""
        p = contract.Plugin("iso_demo")
        p.global_field("mine", contract.ValueKind.INT, 0)
        p.character_field("hp", contract.ValueKind.INT, 10)
        core.load(())
        contract.mount_plugins((p,))

        bad_global = {
            "version": upgrade.CURRENT,
            "clock": 0,
            "characters": {},
            "data": {"core.safe": 1},
            "plugins": {
                "iso_demo": {
                    "version": 1,
                    "data": {
                        "global": {"core.safe": 999},
                        "characters": {},
                    },
                }
            },
        }
        with self.assertRaises(ValueError):
            kernel_state.decode_world(bad_global, tagged=True)

        bad_char = {
            "version": upgrade.CURRENT,
            "clock": 0,
            "characters": {
                "1": {
                    "action": {
                        "action_id": core.idle.name,
                        "action_data": None,
                        "start": 0,
                        "duration": 0,
                        "status": "finished",
                        "interrupted_at": None,
                        "end_settled": True,
                    },
                    "data": {"other.key": 1},
                }
            },
            "data": {},
            "plugins": {
                "iso_demo": {
                    "version": 1,
                    "data": {
                        "global": {},
                        "characters": {"1": {"other.key": 2}},
                    },
                }
            },
        }
        with self.assertRaises(ValueError):
            kernel_state.decode_world(bad_char, tagged=True)

    def test_session_error_recovery_and_leave_order(self) -> None:
        """enter_session 失败时模块与契约同步回滚且不掩盖非空闲错误，leave_session 先换模块再卸载契约"""
        p_ok = contract.Plugin("sess_ok")
        p_ok.global_field("v", contract.ValueKind.INT, 1)
        mod_ok = _toy_module("sess_ok_mod")
        mod_ok.__dict__["PLUGIN"] = p_ok

        p_bad = contract.Plugin("kernel")
        p_bad.action("Idle", start=lambda v, a: ())
        mod_bad = _toy_module("sess_bad_mod")
        mod_bad.__dict__["PLUGIN"] = p_bad

        base = _toy_module("sess_base_mod")
        fail_unload = False

        def on_unload_ok() -> None:
            if fail_unload:
                raise RuntimeError("unload failed")

        on_unload_ok.__module__ = mod_ok.__name__
        core.on_unload(on_unload_ok)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_manifest(
                root / "sess_ok",
                (
                    'id = "sess_ok"\nkind = "gameplay"\nversion = "0.1.0"\n'
                    'display_name = "正常"\ndefault_enabled = true\n'
                    f'[python]\nentry = "{mod_ok.__name__}:PLUGIN"\n'
                ),
            )
            _write_manifest(
                root / "kernel",
                (
                    'id = "kernel"\nkind = "gameplay"\nversion = "0.1.0"\n'
                    'display_name = "冲突"\ndefault_enabled = false\n'
                    f'[python]\nentry = "{mod_bad.__name__}:PLUGIN"\n'
                ),
            )
            reg = PluginRegistry()
            cat = ManifestCatalog()
            register_discovered_plugins(root, reg, catalog=cat)
            session = PluginSession(
                reg, PluginStore(root / "plugins.json"), catalog=cat
            )
            session.enter_session(
                (base,), PluginSelection(enabled={"sess_ok": True})
            )
            self.assertEqual(contract.active_plugins(), (p_ok,))
            loaded_ok = core.loaded_plugins()

            with self.assertRaises(ValueError):
                session.enter_session(
                    (base,),
                    PluginSelection(enabled={"sess_ok": True, "kernel": True}),
                )
            self.assertEqual(core.loaded_plugins(), loaded_ok)
            self.assertEqual(contract.active_plugins(), (p_ok,))

            fail_unload = True
            with self.assertRaisesRegex(RuntimeError, "unload failed"):
                session.leave_session((base,))
            fail_unload = False
            session.enter_session(
                (base,), PluginSelection(enabled={"sess_ok": True})
            )
            prev_phase = core._context.phase
            core._context.phase = "settle"
            try:
                with self.assertRaisesRegex(RuntimeError, "load\\(\\) inside"):
                    session.enter_session(
                        (base,), PluginSelection(enabled={"sess_ok": False})
                    )
                self.assertEqual(contract.active_plugins(), (p_ok,))
                with self.assertRaisesRegex(RuntimeError, "load\\(\\) inside"):
                    session.leave_session((base,))
                self.assertEqual(contract.active_plugins(), (p_ok,))
            finally:
                core._context.phase = prev_phase
            session.leave_session((base,))
            self.assertEqual(contract.active_plugins(), ())

    def test_validate_world_for_load_settled_vs_unsettled_interrupted(
        self,
    ) -> None:
        """已收尾的 INTERRUPTED 禁用行动规整为 Idle，未收尾的 INTERRUPTED 行动仍以 SaveRefused 拒载"""
        manifest = PluginManifest(
            id="intr_stub",
            version="0.1.0",
            display_name="打断测试",
            root=Path("/tmp/intr_stub"),
            kind="gameplay",
            python=PythonComponent(package="plugins.intr_stub"),
            actions=("intr_stub.act",),
        )
        cat = ManifestCatalog((manifest,))

        w_settled = core.World(schema.default_schema(), clock=50)
        w_settled.add_character(
            "1",
            Action(
                "1",
                "intr_stub.act",
                None,
                30,
                40,
                ActionStatus.INTERRUPTED,
                45,
                True,
            ),
        )
        plugin_saves.validate_world_for_load(
            w_settled,
            save_id="ok_intr",
            catalog=cat,
            active_actions={core.idle.name},
        )
        self.assertEqual(w_settled.action("1").action_id, core.idle.name)

        w_unsettled = core.World(schema.default_schema(), clock=50)
        w_unsettled.add_character(
            "1",
            Action(
                "1",
                "intr_stub.act",
                None,
                30,
                40,
                ActionStatus.INTERRUPTED,
                45,
                False,
            ),
        )
        with self.assertRaisesRegex(index.SaveRefused, "intr_stub"):
            plugin_saves.validate_world_for_load(
                w_unsettled,
                save_id="bad_intr",
                catalog=cat,
                active_actions={core.idle.name},
            )
