"""角色替换迁移对活跃插件显式 None、默认值一致性与禁用停放插件数据的回归测试"""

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


class CharacterReplacementPluginMigrationTest(FastTestCase):
    """验证角色替换迁移中的在编/离场一致性、可空字段显式 None 与停放禁用插件数据迁移"""

    @contextlib.contextmanager
    def _mounted_plugins(
        self, plugins: tuple[contract.Plugin, ...]
    ) -> Generator[None]:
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

    def _make_nullable_plugin(self, plugin_id: str) -> tuple[
        contract.Plugin,
        contract.GlobalField,
        contract.CharacterField,
        contract.CharacterField,
        contract.CharacterField,
    ]:
        plugin = contract.Plugin(plugin_id)
        flag = plugin.global_field("flag", contract.ValueKind.BOOL, False)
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
        return plugin, flag, score, deadline, mood

    def _stub_template(self, cid: int, name: str) -> Any:
        tem = character_handle.create_empty_character_tem()
        tem.AdvNpc = cid
        tem.Name = name
        tem.Hp = 1200
        tem.Mp = 900
        tem.Cloth = []
        tem.Dormitory = ""
        tem.Nation = 0
        tem.Birthplace = 0
        return tem

    @contextlib.contextmanager
    def _with_templates(self, specs: Mapping[int, str]) -> Generator[None]:
        saved = {
            cid: character_config.character_tem_list.get(cid) for cid in specs
        }
        for cid, name in specs.items():
            character_config.character_tem_list[cid] = self._stub_template(
                cid, name
            )
        try:
            yield
        finally:
            for cid, prev in saved.items():
                if prev is not None:
                    character_config.character_tem_list[cid] = prev
                else:
                    character_config.character_tem_list.pop(cid, None)

    def _legacy_chara(self) -> LegacyObject:
        obj = LegacyObject()
        vars(obj).update(favorability={}, trust=0, work=0)
        return obj

    def _run_replace(
        self, mapping: dict[int, int], *, extra_ids: tuple[int, ...] = ()
    ) -> int:
        character_data: dict[int, Any] = {0: LegacyObject()}
        for cid in (*mapping.keys(), *extra_ids):
            character_data[cid] = self._legacy_chara()
        loaded: dict[str, Any] = {
            "character_data": character_data,
            "npc_tem_data": {},
        }
        return old_chara_to_new.migrate_character_replacement(loaded, mapping)

    def test_default_value_copy_is_consistent_onstage_and_offstage(
        self,
    ) -> None:
        """复制等于默认值的插件键时，在编与离场目标均经 _store.put 一致省略冗余写入并覆盖残留值"""
        demo, _flag, score, deadline, _mood = self._make_nullable_plugin(
            "demo_default_parity"
        )
        active = (*contract.active_plugins(), demo)

        with (
            self._mounted_plugins(active),
            self._with_templates({2: "离场新干员", 3: "在编新干员"}),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员甲")
            self.world.chara(4, "旧干员乙")
            self.world.chara(3, "在编新干员")
            with kernel_data.scratch() as w:
                w.set_table("1", score.key, 0)
                w.set_table("4", score.key, 0)
                self.assertEqual(self._run_replace({1: 2, 4: 3}), 2)
                self.assertFalse(_store.has_table("2", score.key))
                self.assertFalse(_store.has_table("3", score.key))
                view = contract.ReadView(w)
                self.assertEqual(view.get(score, "2"), 0)
                self.assertEqual(view.get(score, "3"), 0)

        with (
            self._mounted_plugins(active),
            self._with_templates({2: "离场新干员", 3: "在编新干员"}),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员甲")
            self.world.chara(4, "旧干员乙")
            self.world.chara(3, "在编新干员")
            with kernel_data.scratch() as w:
                w.set_table("1", deadline.key, 100)
                w.set_table("4", deadline.key, 100)
                _store.put("2", deadline.key, None)
                _store.put("3", deadline.key, None)
                self.assertEqual(self._run_replace({1: 2, 4: 3}), 2)
                view = contract.ReadView(w)
                self.assertEqual(view.get(deadline, "2"), 100)
                self.assertEqual(view.get(deadline, "3"), 100)

    def test_explicit_none_preserved_for_nullable_fields_on_replace(
        self,
    ) -> None:
        """可空 TIME/ENUM 字段在非 None 默认值下，显式 None 替换后在编与离场目标均无损保留"""
        demo, _flag, _score, deadline, mood = self._make_nullable_plugin(
            "demo_explicit_none"
        )
        active = (*contract.active_plugins(), demo)

        for target_onstage in (False, True):
            with (
                self._mounted_plugins(active),
                self._with_templates({2: "新干员"}),
            ):
                self.world.chara(0, "博士")
                self.world.chara(1, "旧干员")
                if target_onstage:
                    self.world.chara(2, "残留干员")
                with kernel_data.scratch() as w:
                    _store.put("1", deadline.key, None)
                    _store.put("1", mood.key, None)
                    _store.put("2", deadline.key, 250)
                    _store.put("2", mood.key, "angry")
                    self.assertEqual(self._run_replace({1: 2}), 1)
                    self.assertTrue(_store.has_table("2", deadline.key))
                    self.assertTrue(_store.has_table("2", mood.key))
                    self.assertIsNone(_store.stored_value("2", deadline.key))
                    self.assertIsNone(_store.stored_value("2", mood.key))
                    view = contract.ReadView(w)
                    self.assertIsNone(view.get(deadline, "2"))
                    self.assertIsNone(view.get(mood, "2"))

        for target_onstage in (False, True):
            with (
                self._mounted_plugins(active),
                self._with_templates({2: "新干员"}),
            ):
                self.world.chara(0, "博士")
                self.world.chara(1, "旧干员")
                if target_onstage:
                    self.world.chara(2, "残留干员")
                with kernel_data.scratch() as w:
                    _store.put("2", deadline.key, None)
                    _store.put("2", mood.key, None)
                    self.assertEqual(self._run_replace({1: 2}), 1)
                    self.assertFalse(_store.has_table("2", deadline.key))
                    self.assertFalse(_store.has_table("2", mood.key))
                    view = contract.ReadView(w)
                    self.assertEqual(view.get(deadline, "2"), 100)
                    self.assertEqual(view.get(mood, "2"), "calm")

    def test_parked_disabled_plugin_character_data_migrates_and_roundtrips(
        self,
    ) -> None:
        """禁用插件的停放角色数据在角色替换时迁至新 ID、清除新 ID 跨区残留，重新启用后完整复原"""
        park, flag, score, deadline, mood = self._make_nullable_plugin(
            "park_replace"
        )
        base_plugins = contract.active_plugins()

        with (
            self._mounted_plugins((*base_plugins, park)),
            self._with_templates(
                {2: "新干员甲", 5: "新干员乙", 7: "新干员丙", 9: "新离场干员"}
            ),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧在编")
            self.world.chara(2, "残留离场")
            self.world.chara(3, "旧离场")
            self.world.chara(4, "旁观者")
            self.world.chara(5, "残留编内")
            self.world.chara(6, "无数据旧角色")
            self.world.chara(7, "残留目标")
            self.world.chara(8, "旧纯离场")
            with kernel_data.scratch() as w:
                roster.remove(2)
                roster.remove(3)
                roster.remove(8)
                _store.put(None, flag.key, True)
                _store.put("1", score.key, 88)
                _store.put("1", deadline.key, None)
                _store.put("2", score.key, 999)
                _store.put("2", mood.key, "angry")
                _store.put("3", score.key, 33)
                _store.put("3", mood.key, None)
                _store.put("4", score.key, 44)
                _store.put("5", score.key, 555)
                _store.put("7", score.key, 777)
                _store.put("8", score.key, 80)
                _store.put("8", deadline.key, None)
                doc_on = kernel_state.encode_world(w)

            contract.mount_plugins(base_plugins)
            w_off = kernel_state.decode_world(doc_on, tagged=True)
            core.reset_world(w_off)
            self.assertIn(park.id, plugin_saves.parked_plugins(core.world()))

            with kernel_data.scratch():
                self.assertEqual(
                    self._run_replace(
                        {1: 2, 3: 5, 6: 7, 8: 9, 999: 2}, extra_ids=(4,)
                    ),
                    4,
                )
                self.assertFalse(identity.exists(1))
                self.assertFalse(identity.exists(3))
                self.assertFalse(identity.exists(6))
                self.assertFalse(identity.exists(8))
                parked = plugin_saves.parked_plugins(core.world())[park.id]
                assert isinstance(parked, Mapping)
                data = parked["data"]
                assert isinstance(data, Mapping)
                chars = data["characters"]
                off = data["offstage"]
                assert isinstance(chars, Mapping)
                assert isinstance(off, Mapping)
                self.assertNotIn("1", chars)
                self.assertNotIn("2", off)
                self.assertNotIn("3", off)
                self.assertNotIn("5", chars)
                self.assertNotIn("7", chars)
                self.assertNotIn("8", off)
                self.assertIn("2", chars)
                self.assertIn("5", off)
                self.assertIn("9", off)
                self.assertIn("4", chars)
                doc_off = kernel_state.encode_world(core.world())

            contract.mount_plugins((*base_plugins, park))
            w_re = kernel_state.decode_world(doc_off, tagged=True)
            core.reset_world(w_re)
            self.assertEqual(plugin_saves.parked_plugins(w_re), core.EMPTY_DATA)
            self.assertIs(_store.stored_value(None, flag.key, w_re), True)
            self.assertEqual(_store.stored_value("2", score.key, w_re), 88)
            self.assertTrue(_store.has_table("2", deadline.key, w_re))
            self.assertIsNone(_store.stored_value("2", deadline.key, w_re))
            self.assertFalse(_store.has_table("2", mood.key, w_re))
            self.assertEqual(_store.stored_value("5", score.key, w_re), 33)
            self.assertTrue(_store.has_table("5", mood.key, w_re))
            self.assertIsNone(_store.stored_value("5", mood.key, w_re))
            self.assertFalse(w_re.has_character("9"))
            self.assertEqual(_store.stored_value("9", score.key, w_re), 80)
            self.assertTrue(_store.has_table("9", deadline.key, w_re))
            self.assertIsNone(_store.stored_value("9", deadline.key, w_re))
            self.assertEqual(_store.stored_value("4", score.key, w_re), 44)
            self.assertFalse(_store.has_table("7", score.key, w_re))
            self.assertFalse(_store.has_table("1", score.key, w_re))
            self.assertFalse(_store.has_table("3", score.key, w_re))
            self.assertFalse(_store.has_table("8", score.key, w_re))

            with kernel_data.scratch():
                roster.add(9)
                view = contract.ReadView(w_re)
                self.assertEqual(view.get(score, "2"), 88)
                self.assertIsNone(view.get(deadline, "2"))
                self.assertEqual(view.get(mood, "2"), "calm")
                self.assertEqual(view.get(score, "5"), 33)
                self.assertIsNone(view.get(mood, "5"))
                self.assertEqual(view.get(score, "7"), 0)
                self.assertEqual(view.get(score, "9"), 80)
                self.assertIsNone(view.get(deadline, "9"))

    def test_replace_parked_character_removes_empty_offstage_and_handles_noop(
        self,
    ) -> None:
        """停放 offstage 删空时移除空节，自映射与无停放数据时安全无操作"""
        park, _flag, score, _deadline, _mood = self._make_nullable_plugin(
            "park_empty_off"
        )
        base_plugins = contract.active_plugins()

        with self._mounted_plugins((*base_plugins, park)):
            self.world.chara(0, "博士")
            self.world.chara(1, "在编")
            self.world.chara(2, "离场残留")
            with kernel_data.scratch() as w:
                roster.remove(2)
                _store.put("1", score.key, 10)
                _store.put("2", score.key, 20)
                doc_on = kernel_state.encode_world(w)

            contract.mount_plugins(base_plugins)
            w_off = kernel_state.decode_world(doc_on, tagged=True)
            core.reset_world(w_off)

            with kernel_data.scratch():
                plugin_saves.replace_parked_character("1", "1")
                plugin_saves.replace_parked_character("1", "2")
                parked = plugin_saves.parked_plugins(core.world())[park.id]
                assert isinstance(parked, Mapping)
                data = parked["data"]
                assert isinstance(data, Mapping)
                self.assertNotIn("offstage", data)
                chars = data["characters"]
                assert isinstance(chars, Mapping)
                self.assertEqual(chars["2"], core.frozen_data({score.key: 10}))
                self.assertNotIn("1", chars)
