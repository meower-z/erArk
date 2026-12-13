"""
插件存档停放命名空间、认领迁移与读档期禁用插件拒载快速测试
============================================================
覆盖：
1. 冻结 v36 全局版本，无契约插件与停放数据时省略 plugins 段（与旧存档逐字节一致）；
2. ON -> OFF -> 存档 -> ON 完整停放往返，禁用期间不导入插件且原样保留数据；
3. 插件 schema_version 过高时以 SaveRefused 拒绝读档；
4. claim + adopt 幂等迁移在编角色与 roster.offstage 离场角色；
5. 未完成禁用插件行动与强活跃引用以 index.SaveRefused 拒载并点名所需插件，
   已完成且已收尾的历史禁用插件行动规整为关闭态 kernel.Idle。
"""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import tempfile
from unittest import mock

from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules.plugins import (
    ManifestCatalog,
    PluginManifest,
    PythonComponent,
)
from Script.Modules.save_load import (
    index,
    kernel_state,
    plugin_migrations,
    plugin_saves,
    upgrade,
)
from tests.fast.base import FastTestCase


class PluginParkedSavesAndRefusalTest(FastTestCase):
    """验证每插件停放命名空间、claim/adopt 迁移与读档期禁用插件拒载"""

    def tearDown(self) -> None:
        contract.unmount_plugins()
        super().tearDown()

    def test_v36_frozen_and_legacy_encode_omits_plugins_key(self) -> None:
        """无活跃契约插件且无停放数据时编码不含 plugins 键且版本维持 36"""
        contract.unmount_plugins()
        self.assertEqual(upgrade.CURRENT, 36)
        w = core.World(schema.default_schema(), clock=42)
        encoded = kernel_state.encode_world(w)
        self.assertEqual(encoded["version"], 36)
        self.assertNotIn("plugins", encoded)

    def test_on_off_save_on_parked_namespace_roundtrip(self) -> None:
        """插件数据在 ON->OFF->保存->ON 往返中原样停放并无损复原，不重复落入遗留 data"""
        p = contract.Plugin("park_demo")
        lvl = p.character_field("lvl", contract.ValueKind.INT, 0)
        flag = p.global_field("flag", contract.ValueKind.BOOL, False)

        core.load(())
        contract.mount_plugins((p,))
        w_on = core.World(schema.default_schema(), clock=100)
        w_on.add_character(
            "1",
            Action(
                "1",
                core.idle.name,
                None,
                100,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        w_on.set_table("1", lvl.key, 88)
        w_on.set_table(None, flag.key, True)
        w_on.set_table("1", "legacy.keep", "ok")

        doc_on = kernel_state.encode_world(w_on)
        self.assertIn("plugins", doc_on)
        self.assertEqual(doc_on["plugins"]["park_demo"]["version"], 1)
        self.assertNotIn(lvl.key, doc_on["characters"]["1"]["data"])
        self.assertNotIn(flag.key, doc_on["data"])
        self.assertEqual(doc_on["characters"]["1"]["data"]["legacy.keep"], "ok")

        contract.unmount_plugins()
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        self.assertIn("park_demo", plugin_saves.parked_plugins(w_off))
        self.assertFalse(w_off.has_table("1", lvl.key))
        doc_off = kernel_state.encode_world(w_off)
        self.assertEqual(
            doc_off["plugins"]["park_demo"], doc_on["plugins"]["park_demo"]
        )

        contract.mount_plugins((p,))
        w_back = kernel_state.decode_world(doc_off, tagged=True)
        self.assertEqual(plugin_saves.parked_plugins(w_back), core.EMPTY_DATA)
        self.assertEqual(w_back.get_table("1", lvl.key), 88)
        self.assertIs(w_back.get_table(None, flag.key), True)

    def test_incompatible_plugin_schema_version_refuses_load(self) -> None:
        """存档中插件结构版本高于当前挂载版本时以 SaveRefused 拒载并点名插件"""
        p = contract.Plugin("ver_demo")
        p.global_field("x", contract.ValueKind.INT, 0)
        core.load(())
        contract.mount_plugins((p,))

        doc = {
            "version": upgrade.CURRENT,
            "clock": 0,
            "characters": {},
            "data": {},
            "plugins": {"ver_demo": {"version": 2, "data": {}}},
        }
        with self.assertRaisesRegex(index.SaveRefused, "ver_demo"):
            kernel_state.decode_world(doc, tagged=True)
        manifest = PluginManifest(
            p.id, "0.1.0", p.id, Path("/tmp/ver_demo"), schema_version=2
        )
        catalog = ManifestCatalog((manifest,))
        with mock.patch.object(plugin_saves, "MANIFESTS", catalog):
            world = kernel_state.decode_world(doc, tagged=True)
            saved = plugin_saves.encode_plugins(world)
            self.assertEqual(saved[p.id]["version"], 2)

    def test_claim_and_adopt_cover_active_and_offstage_idempotently(
        self,
    ) -> None:
        """claim 同时迁移在编与离场停放表，adopt 幂等夹紧并归一化"""
        p = contract.Plugin("mig_demo")
        lvl = p.character_field(
            "lvl", contract.ValueKind.INT, 0, min_value=0, max_value=100
        )

        def claim_legacy(ctx: plugin_migrations.ClaimContext) -> None:
            for who in ctx.characters():
                if ctx.has_field(lvl, who):
                    continue
                raw = ctx.get_legacy("legacy.needs", who)
                if isinstance(raw, Mapping) and "h" in raw:
                    raw_h = raw["h"]
                    assert isinstance(raw_h, int)
                    val = min(max(raw_h, 0), 100)
                    ctx.set_field(lvl, val, who)

        def adopt_floor(view: contract.BaseView) -> contract.Changes:
            out: list[contract.Change] = []
            for who in view.characters():
                cur = view.get(lvl, who)
                assert isinstance(cur, int)
                if cur < 10:
                    out.append(lvl.set(who, 10))
            return tuple(out)

        migration = plugin_migrations.Migration(
            claims=(claim_legacy,), adopts=(adopt_floor,)
        )

        core.load(())
        contract.mount_plugins((p,))
        w = core.World(schema.default_schema(), clock=0)
        w.add_character(
            "1",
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
        )
        w.set_table("1", "legacy.needs", {"h": 5})
        w.set_table(None, "roster.offstage", {"2": {"legacy.needs": {"h": 60}}})

        plugin_migrations.run_claim_and_adopt(w, {p: migration})
        self.assertEqual(w.get_table("1", lvl.key), 10)
        off = w.get_table(None, "roster.offstage")
        assert isinstance(off, Mapping)
        row2 = off["2"]
        assert isinstance(row2, Mapping)
        self.assertEqual(row2[lvl.key], 60)

        plugin_migrations.run_claim_and_adopt(w, {p: migration})
        self.assertEqual(w.get_table("1", lvl.key), 10)
        off2 = w.get_table(None, "roster.offstage")
        assert isinstance(off2, Mapping)
        row2_after = off2["2"]
        assert isinstance(row2_after, Mapping)
        self.assertEqual(row2_after[lvl.key], 60)

        saved_on = kernel_state.encode_world(w)
        self.assertEqual(
            saved_on["plugins"]["mig_demo"]["data"]["offstage"]["2"][lvl.key],
            60,
        )
        self.assertNotIn(lvl.key, saved_on["data"]["roster.offstage"]["2"])

        contract.unmount_plugins()
        w_off = kernel_state.decode_world(saved_on, tagged=True)
        saved_off = kernel_state.encode_world(w_off)
        self.assertEqual(
            saved_off["plugins"]["mig_demo"]["data"]["offstage"]["2"][lvl.key],
            60,
        )

        contract.mount_plugins((p,))
        w_re = kernel_state.decode_world(saved_off, tagged=True)
        off_re = w_re.get_table(None, "roster.offstage")
        assert isinstance(off_re, Mapping)
        row2_re = off_re["2"]
        assert isinstance(row2_re, Mapping)
        self.assertEqual(row2_re[lvl.key], 60)

    def test_load_refuses_unfinished_disabled_plugin_action_and_normalizes_finished(
        self,
    ) -> None:
        """未完成禁用插件行动以 SaveRefused 拒载并点名插件，已完成历史行动规整为 Idle"""
        manifest = PluginManifest(
            id="hunger_stub",
            version="0.1.0",
            display_name="饥饿系统",
            root=Path("/tmp/hunger_stub"),
            kind="gameplay",
            python=PythonComponent(package="plugins.hunger_stub"),
            actions=("hunger_stub.eat",),
        )
        cat = ManifestCatalog((manifest,))

        w_in_flight = core.World(schema.default_schema(), clock=50)
        w_in_flight.add_character(
            "1",
            Action(
                "1",
                "hunger_stub.eat",
                None,
                40,
                30,
                ActionStatus.IN_PROGRESS,
                None,
                False,
            ),
        )
        with self.assertRaises(index.SaveRefused) as raised:
            plugin_saves.validate_world_for_load(
                w_in_flight,
                save_id="slot_1",
                catalog=cat,
                active_actions={core.idle.name},
            )
        msg = str(raised.exception)
        self.assertIn("slot_1", msg)
        self.assertIn("饥饿系统", msg)
        self.assertIn("hunger_stub", msg)

        w_done = core.World(schema.default_schema(), clock=80)
        w_done.add_character(
            "1",
            Action(
                "1",
                "hunger_stub.eat",
                None,
                40,
                30,
                ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        plugin_saves.validate_world_for_load(
            w_done,
            save_id="slot_2",
            catalog=cat,
            active_actions={core.idle.name},
        )
        self.assertEqual(w_done.action("1").action_id, core.idle.name)
        self.assertTrue(w_done.action("1").end_settled)

    def test_kernel_state_load_refuses_disabled_action_without_mutating_live_world(
        self,
    ) -> None:
        """经由 kernel_state.load 读入含未完成禁用插件行动的存档时抛 SaveRefused 且不改活状态"""
        manifest = PluginManifest(
            id="disabled_act",
            version="0.1.0",
            display_name="禁用玩法",
            root=Path("/tmp/disabled_act"),
            kind="gameplay",
            python=PythonComponent(package="plugins.disabled_act"),
            actions=("disabled_act.work",),
        )
        cat = ManifestCatalog((manifest,))

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(index, "SAVE_DIR", tmp),
                mock.patch.object(plugin_saves, "MANIFESTS", cat),
            ):
                save_dir = Path(tmp) / "refuse_slot"
                save_dir.mkdir(parents=True, exist_ok=True)
                doc = {
                    "version": upgrade.CURRENT,
                    "clock": 100,
                    "characters": {
                        "1": {
                            "action": {
                                "action_id": "disabled_act.work",
                                "action_data": None,
                                "start": 90,
                                "duration": 30,
                                "status": "in_progress",
                                "interrupted_at": None,
                                "end_settled": False,
                            },
                            "data": {},
                        }
                    },
                    "data": {},
                    "head": {},
                }
                (save_dir / index.SAVE_FILE).write_text(
                    json.dumps(doc), encoding="utf-8"
                )
                core.load(())
                core.reset_state(
                    core.GameState(12, core.EMPTY_CHARACTERS, core.EMPTY_DATA)
                )
                before_world = core.world()
                with self.assertRaisesRegex(
                    index.SaveRefused, "禁用玩法.*disabled_act"
                ):
                    kernel_state.load("refuse_slot")
                self.assertIs(core.world(), before_world)
                self.assertEqual(core.clock(), 12)
