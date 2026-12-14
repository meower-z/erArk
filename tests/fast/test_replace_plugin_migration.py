"""角色替换时活跃插件字段与停放禁用插件数据的迁移测试"""

from __future__ import annotations

from collections.abc import Generator, Mapping
import contextlib
from typing import Any

from Script.Config import character_config
from Script.Core import old_chara_to_new
from Script.Design import character_handle
from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store, identity, roster
from Script.Modules.save_load import kernel_state, plugin_saves
from Script.Modules.save_load.legacy_pickle import LegacyObject
from tests import kernel_data
from tests.fast.base import FastTestCase


class ReplacePluginMigrationTest(FastTestCase):
    """覆盖 #1816、#1817、#1818 的角色替换插件状态迁移行为"""

    @contextlib.contextmanager
    def _mounted(self, plugins: tuple[contract.Plugin, ...]) -> Generator[None]:
        prev = contract.active_plugins()
        self.world.reset()
        try:
            contract.mount_plugins(plugins)
            core.reset_world(
                core.World(schema.default_schema(), clock=core.world().clock)
            )
            yield
        finally:
            contract.mount_plugins(prev)
            self.world.reset()

    @contextlib.contextmanager
    def _with_template(self, cid: int, name: str) -> Generator[None]:
        tem = character_handle.create_empty_character_tem()
        tem.AdvNpc = cid
        tem.Name = name
        tem.Hp = 1200
        tem.Mp = 900
        tem.Cloth = []
        tem.Dormitory = ""
        tem.Nation = 0
        tem.Birthplace = 0
        saved = character_config.character_tem_list.get(cid)
        character_config.character_tem_list[cid] = tem
        try:
            yield
        finally:
            if saved is not None:
                character_config.character_tem_list[cid] = saved
            else:
                character_config.character_tem_list.pop(cid, None)

    def _run_replace(self, old_id: int, new_id: int) -> int:
        old_obj = LegacyObject()
        vars(old_obj).update(favorability={}, trust=0, work=0)
        loaded: dict[str, Any] = {
            "character_data": {0: LegacyObject(), old_id: old_obj},
            "npc_tem_data": {},
        }
        return old_chara_to_new.migrate_character_replacement(
            loaded, {old_id: new_id}
        )

    def _make_nullable_plugin(self, plugin_id: str = "demo_mig") -> tuple[
        contract.Plugin,
        contract.CharacterField,
        contract.CharacterField,
        contract.CharacterField,
    ]:
        plugin = contract.Plugin(plugin_id)
        score = plugin.character_field("score", contract.ValueKind.INT, 0)
        deadline = plugin.character_field(
            "deadline", contract.ValueKind.TIME, 100
        )
        mood = plugin.character_field(
            "mood",
            contract.ValueKind.ENUM,
            "calm",
            enum_values=("calm", "angry"),
        )
        return plugin, score, deadline, mood

    def test_default_value_elision_matches_onstage_and_offstage(self) -> None:
        """复制等于 schema 默认值的插件字段时，在编与离场目标均一致省略冗余表写入"""
        demo, score, _deadline, _mood = self._make_nullable_plugin("demo_elide")
        active = (*contract.active_plugins(), demo)

        with self._mounted(active), self._with_template(2, "新干员"):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "在编目标")
            with kernel_data.scratch() as w:
                contract.WriteHandle(w).set(score, 0, "1")
                self.assertEqual(self._run_replace(1, 2), 1)
                self.assertFalse(_store.has_table("2", score.key))

        with self._mounted(active), self._with_template(2, "新干员"):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            with kernel_data.scratch() as w:
                contract.WriteHandle(w).set(score, 0, "1")
                self.assertEqual(self._run_replace(1, 2), 1)
                self.assertFalse(_store.has_table("2", score.key))

    def test_preserves_explicit_none_for_nullable_fields_and_clears_stale(
        self,
    ) -> None:
        """TIME/ENUM 显式 None 在角色替换中保留，不回退非空默认值；源为默认值时覆盖目标残留 None"""
        demo, _score, deadline, mood = self._make_nullable_plugin("demo_null")
        active = (*contract.active_plugins(), demo)

        with self._mounted(active), self._with_template(2, "新干员"):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留目标")
            with kernel_data.scratch() as w:
                handle = contract.WriteHandle(w)
                handle.set(deadline, None, "1")
                handle.set(mood, None, "1")
                handle.set(deadline, 250, "2")
                handle.set(mood, "angry", "2")
                self.assertEqual(self._run_replace(1, 2), 1)
                self.assertTrue(_store.has_table("2", deadline.key))
                self.assertTrue(_store.has_table("2", mood.key))
                view = contract.ReadView(w)
                self.assertIsNone(view.get(deadline, "2"))
                self.assertIsNone(view.get(mood, "2"))

        with self._mounted(active), self._with_template(2, "新干员"):
            self.world.chara(0, "博士")
            self.world.chara(1, "离场旧干员")
            with kernel_data.scratch() as w:
                roster.remove(1)
                _store.put("1", deadline.key, None)
                _store.put("1", mood.key, None)
                _store.put("2", mood.key, "angry")
                self.assertEqual(self._run_replace(1, 2), 1)
                self.assertTrue(_store.has_table("2", deadline.key))
                self.assertTrue(_store.has_table("2", mood.key))
                self.assertIsNone(_store.stored_value("2", deadline.key))
                self.assertIsNone(_store.stored_value("2", mood.key))
                roster.add(2)
                view = contract.ReadView(w)
                self.assertIsNone(view.get(deadline, "2"))
                self.assertIsNone(view.get(mood, "2"))

        with self._mounted(active), self._with_template(2, "新干员"):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留空值目标")
            with kernel_data.scratch() as w:
                handle = contract.WriteHandle(w)
                handle.set(mood, "calm", "1")
                handle.set(mood, None, "2")
                handle.set(deadline, None, "2")
                self.assertEqual(self._run_replace(1, 2), 1)
                view = contract.ReadView(w)
                self.assertEqual(view.get(mood, "2"), "calm")
                self.assertFalse(_store.has_table("2", deadline.key))
                self.assertEqual(view.get(deadline, "2"), 100)

    def test_migrates_disabled_plugin_parked_data_across_reenable(self) -> None:
        """禁用插件的停放角色数据在角色替换时迁到新 id、清除残留，并在重新启用后完整复原"""
        park, score, deadline, mood = self._make_nullable_plugin("park_mig")
        base_plugins = contract.active_plugins()

        with self._mounted((*base_plugins, park)):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留干员")
            self.world.chara(3, "旁观干员")
            with kernel_data.scratch() as w:
                handle = contract.WriteHandle(w)
                handle.set(score, 88, "1")
                handle.set(deadline, None, "1")
                handle.set(mood, None, "1")
                handle.set(score, 99, "2")
                handle.set(mood, "angry", "2")
                handle.set(score, 55, "3")
                roster.remove(2)
                saved_on = kernel_state.encode_world(w)

        with self._mounted(base_plugins), self._with_template(2, "新干员"):
            w_off = kernel_state.decode_world(saved_on, tagged=True)
            core.reset_world(w_off)
            with kernel_data.scratch() as w:
                self.assertEqual(self._run_replace(1, 2), 1)
                self.assertFalse(identity.exists(1))
                parked = plugin_saves.parked_plugins(w)
                block = parked["park_mig"]
                assert isinstance(block, Mapping)
                data = block["data"]
                assert isinstance(data, Mapping)
                chars = data["characters"]
                assert isinstance(chars, Mapping)
                self.assertNotIn("1", chars)
                self.assertIn("2", chars)
                self.assertIn("3", chars)
                self.assertNotIn("offstage", data)
                saved_after = kernel_state.encode_world(w)

        with self._mounted((*base_plugins, park)):
            w_back = kernel_state.decode_world(saved_after, tagged=True)
            view = contract.ReadView(w_back)
            self.assertEqual(view.get(score, "2"), 88)
            self.assertIsNone(view.get(deadline, "2"))
            self.assertIsNone(view.get(mood, "2"))
            self.assertEqual(view.get(score, "3"), 55)

    def test_parked_migration_clears_stale_target_when_old_absent(self) -> None:
        """停放禁用插件无旧 id 记录但有新 id 残留时，角色替换清除该残留"""
        park, score, _deadline, _mood = self._make_nullable_plugin("park_stale")
        base_plugins = contract.active_plugins()

        with self._mounted((*base_plugins, park)):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留干员")
            with kernel_data.scratch() as w:
                contract.WriteHandle(w).set(score, 77, "2")
                saved_on = kernel_state.encode_world(w)

        with self._mounted(base_plugins), self._with_template(2, "新干员"):
            w_off = kernel_state.decode_world(saved_on, tagged=True)
            core.reset_world(w_off)
            with kernel_data.scratch() as w:
                self.assertEqual(self._run_replace(1, 2), 1)
                parked = plugin_saves.parked_plugins(w)
                block = parked["park_stale"]
                assert isinstance(block, Mapping)
                data = block["data"]
                assert isinstance(data, Mapping)
                chars = data["characters"]
                assert isinstance(chars, Mapping)
                self.assertNotIn("1", chars)
                self.assertNotIn("2", chars)
                saved_after = kernel_state.encode_world(w)

        with self._mounted((*base_plugins, park)):
            w_back = kernel_state.decode_world(saved_after, tagged=True)
            self.assertFalse(w_back.has_table("2", score.key))
            self.assertEqual(contract.ReadView(w_back).get(score, "2"), 0)

    def test_parked_offstage_migrates_and_drops_stale_characters_entry(
        self,
    ) -> None:
        """旧 id 停放在 offstage 而残留新 id 在 characters 时，替换后无重复键且可重启用解码"""
        park, score, _deadline, _mood = self._make_nullable_plugin("park_cross")
        base_plugins = contract.active_plugins()

        with self._mounted((*base_plugins, park)):
            self.world.chara(0, "博士")
            self.world.chara(1, "离场旧干员")
            self.world.chara(2, "在编残留干员")
            with kernel_data.scratch() as w:
                handle = contract.WriteHandle(w)
                handle.set(score, 31, "1")
                handle.set(score, 99, "2")
                roster.remove(1)
                saved_on = kernel_state.encode_world(w)

        with self._mounted(base_plugins), self._with_template(2, "新干员"):
            w_off = kernel_state.decode_world(saved_on, tagged=True)
            core.reset_world(w_off)
            with kernel_data.scratch() as w:
                self.assertEqual(self._run_replace(1, 2), 1)
                saved_after = kernel_state.encode_world(w)

        with self._mounted((*base_plugins, park)):
            w_back = kernel_state.decode_world(saved_after, tagged=True)
            self.assertEqual(contract.ReadView(w_back).get(score, "2"), 31)
