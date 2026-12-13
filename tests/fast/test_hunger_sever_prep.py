"""
Slice 3 Sever 准备期解耦快速测试
================================
验证 old_chara_to_new、adopt_legacy 与 check_numeric（NUM-27）不再依赖 Script.Modules.domains.hunger，
在 hunger 启用时保持既有行为，在 hunger 停用时安全无操作且不报错。
"""

from __future__ import annotations

from collections.abc import Generator
import contextlib
from typing import Any, cast

from Script.Config import character_config
from Script.Core import num, old_chara_to_new
from Script.Design import character_handle
from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store, modes, needs, roster
from Script.Modules.save_load import adopt_legacy, plugin_migrations
from Script.Modules.save_load.legacy_pickle import LegacyObject
from plugins import hunger as hunger_plugin
from plugins.game_state_invariant_check.engine import (
    IncrementalContractEngine,
    check_state,
)
from tests import kernel_data
from tests.fast.base import FastTestCase


class HungerSeverPrepTest(FastTestCase):
    """覆盖三处解耦点在 hunger 开启与关闭时的行为"""

    @contextlib.contextmanager
    def _mounted_plugins(
        self, plugins: tuple[contract.Plugin, ...]
    ) -> Generator[None]:
        prev = contract.active_plugins()
        self.world.reset()
        try:
            if plugins:
                contract.mount_plugins(plugins)
            else:
                contract.mount_plugins(())
            core.reset_world(
                core.World(schema.default_schema(), clock=core.world().clock)
            )
            yield
        finally:
            if prev:
                contract.mount_plugins(prev)
            else:
                contract.mount_plugins(())
            self.world.reset()

    def _make_demo_plugin(
        self,
    ) -> tuple[contract.Plugin, contract.CharacterField, contract.CharacterMap]:
        plugin = contract.Plugin("demo_sever_prep")
        score = plugin.character_field("score", contract.ValueKind.INT, 0)
        tags = plugin.character_map("tags", contract.ValueKind.INT)
        return plugin, score, tags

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
    def _with_template(self, cid: int, name: str) -> Generator[None]:
        saved = character_config.character_tem_list.get(cid)
        character_config.character_tem_list[cid] = self._stub_template(
            cid, name
        )
        try:
            yield
        finally:
            if saved is not None:
                character_config.character_tem_list[cid] = saved
            else:
                character_config.character_tem_list.pop(cid, None)

    def _run_replace(self, old_id: int, new_id: int) -> int:
        old_obj = LegacyObject()
        vars(old_obj).update(
            favorability={},
            trust=0,
            work=0,
        )
        loaded: dict[str, Any] = {
            "character_data": {0: LegacyObject(), old_id: old_obj},
            "npc_tem_data": {},
        }
        return old_chara_to_new.migrate_character_replacement(
            loaded, {old_id: new_id}
        )

    def test_replace_copies_all_active_plugin_character_keys_and_clears_stale(
        self,
    ) -> None:
        """角色替换通用复制全部活跃契约插件角色键（含标量与映射），并清除新 id 残留值"""
        demo, score, tags = self._make_demo_plugin()
        active_with_demo = (*contract.active_plugins(), demo)
        with (
            self._mounted_plugins(active_with_demo),
            self._with_template(2, "新干员"),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            with kernel_data.scratch() as w:
                contract.commit_changes(
                    w,
                    (
                        hunger_plugin.LEVEL.set("1", num.from_int(85)),
                        score.set("1", 42),
                        tags.put("1", "meal", 3),
                    ),
                    {"hunger": 0, demo.id: 1},
                )
                _store.put("2", score.key, 99)
                count = self._run_replace(1, 2)
                self.assertEqual(count, 1)
                self.assertTrue(roster.has(2))
                self.assertEqual(
                    _store.stored_value("2", "hunger.level"), num.from_int(85)
                )
                self.assertEqual(_store.stored_value("2", score.key), 42)
                self.assertEqual(
                    _store.stored_value("2", tags.key),
                    core.frozen_data({"meal": 3}),
                )

        with (
            self._mounted_plugins(active_with_demo),
            self._with_template(2, "新干员"),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            with kernel_data.scratch():
                _store.put("2", "hunger.level", num.from_int(15))
                _store.put("2", score.key, 77)
                count = self._run_replace(1, 2)
                self.assertEqual(count, 1)
                self.assertIsNone(_store.stored_value("2", "hunger.level"))
                self.assertIsNone(_store.stored_value("2", score.key))

    def test_replace_onstage_target_writes_and_deletes_via_world(self) -> None:
        """目标角色已在编时，角色替换经 World 直写与清理全部活跃插件角色键"""
        demo, score, tags = self._make_demo_plugin()
        active_with_demo = (*contract.active_plugins(), demo)
        with (
            self._mounted_plugins(active_with_demo),
            self._with_template(2, "新干员"),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留干员")
            with kernel_data.scratch() as w:
                contract.commit_changes(
                    w,
                    (
                        hunger_plugin.LEVEL.set("1", num.from_int(85)),
                        score.set("1", 42),
                        tags.put("1", "meal", 3),
                        score.set("2", 99),
                    ),
                    {"hunger": 0, demo.id: 1},
                )
                count = self._run_replace(1, 2)
                self.assertEqual(count, 1)
                self.assertTrue(roster.has(2))
                self.assertEqual(
                    _store.stored_value("2", "hunger.level"), num.from_int(85)
                )
                self.assertEqual(_store.stored_value("2", score.key), 42)
                self.assertEqual(
                    _store.stored_value("2", tags.key),
                    core.frozen_data({"meal": 3}),
                )

        with (
            self._mounted_plugins(active_with_demo),
            self._with_template(2, "新干员"),
        ):
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            self.world.chara(2, "残留干员")
            with kernel_data.scratch() as w:
                contract.commit_changes(
                    w,
                    (
                        hunger_plugin.LEVEL.set("2", num.from_int(15)),
                        score.set("2", 77),
                    ),
                    {"hunger": 0, demo.id: 1},
                )
                count = self._run_replace(1, 2)
                self.assertEqual(count, 1)
                self.assertIsNone(_store.stored_value("2", "hunger.level"))
                self.assertIsNone(_store.stored_value("2", score.key))

    def test_replace_works_with_hunger_off(self) -> None:
        """hunger 插件卸载后角色替换不报错，并继续复制其余活跃插件的角色键"""
        demo, score, tags = self._make_demo_plugin()
        without_hunger = tuple(
            p for p in contract.active_plugins() if p.id != "hunger"
        )
        with (
            self._mounted_plugins((*without_hunger, demo)),
            self._with_template(2, "新干员"),
        ):
            self.assertIsNone(contract.active_plugin("hunger"))
            self.world.chara(0, "博士")
            self.world.chara(1, "旧干员")
            with kernel_data.scratch() as w:
                contract.commit_changes(
                    w,
                    (score.set("1", 17), tags.put("1", "a", 1)),
                    {demo.id: 0},
                )
                count = self._run_replace(1, 2)
                self.assertEqual(count, 1)
                self.assertEqual(_store.stored_value("2", score.key), 17)
                self.assertEqual(
                    _store.stored_value("2", tags.key),
                    core.frozen_data({"a": 1}),
                )
                self.assertIsNone(_store.stored_value("2", "hunger.level"))

    def test_adopt_v0_writes_body_needs_hunger_on_and_off(self) -> None:
        """adopt_v0 仅写 body.needs['hunger']：hunger 开时可被 claim 认领，关时安全留存"""
        self.world.chara(0, "博士")
        self.world.chara(1, "在编干员")
        npc_on = LegacyObject()
        vars(npc_on).update(tired_point=5, hunger_point=12.5, urinate_point=1)
        npc_off = LegacyObject()
        vars(npc_off).update(tired_point=2, hunger_point=33, urinate_point=0)
        island = LegacyObject()
        vars(island)["power_supply_strategy"] = {}
        loaded: dict[str, Any] = {
            "character_data": {1: npc_on, 2: npc_off},
            "rhodes_island": island,
        }
        with kernel_data.scratch():
            adopt_legacy.adopt_v0(loaded)
            self.assertFalse(hasattr(npc_on, "hunger_point"))
            self.assertEqual(
                cast(dict[str, Any], needs.of(1))["hunger"], num.exact(12.5)
            )
            self.assertEqual(
                cast(dict[str, Any], needs.of(2))["hunger"], num.from_int(33)
            )
            plugin_migrations.run_claim_and_adopt(core.world())
            self.assertNotIn("hunger", needs.of(1))
            self.assertNotIn("hunger", needs.of(2))
            self.assertEqual(
                _store.stored_value("1", "hunger.level"), num.exact(12.5)
            )
            self.assertEqual(
                _store.stored_value("2", "hunger.level"), num.from_int(33)
            )

        without_hunger = tuple(
            p for p in contract.active_plugins() if p.id != "hunger"
        )
        with self._mounted_plugins(without_hunger):
            self.assertIsNone(contract.active_plugin("hunger"))
            self.world.chara(0, "博士")
            self.world.chara(1, "干员")
            npc = LegacyObject()
            vars(npc).update(tired_point=3, hunger_point=45, urinate_point=0)
            island_off = LegacyObject()
            vars(island_off)["power_supply_strategy"] = {}
            with kernel_data.scratch():
                adopt_legacy.adopt_v0(
                    {"character_data": {1: npc}, "rhodes_island": island_off}
                )
                plugin_migrations.run_claim_and_adopt(core.world())
                self.assertEqual(
                    cast(dict[str, Any], needs.of(1))["hunger"],
                    num.from_int(45),
                )
                self.assertIsNone(_store.stored_value("1", "hunger.level"))

    def test_num27_checks_hunger_when_present_and_skips_when_off(self) -> None:
        """NUM-27 在 hunger 开启时校验 hunger.level 越界与增量刷新，关闭时跳过且保留其他需求校验"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        engine = IncrementalContractEngine()
        with kernel_data.scratch() as w:
            snap_default = core.world().snapshot_with_index()
            self.assertEqual(
                check_state(snap_default, check_ids=("NUM-27",)).failures, ()
            )
            self.assertEqual(
                [
                    f
                    for f in engine.evaluate(
                        snap_default, include_external_config=False
                    ).errors
                    if f.check_id == "NUM-27"
                ],
                [],
            )

            contract.commit_changes(
                w,
                (hunger_plugin.LEVEL.set("1", num.from_int(240)),),
                {"hunger": 0},
            )
            snap_max = core.world().snapshot_with_index()
            self.assertEqual(
                [
                    f
                    for f in engine.evaluate(
                        snap_max, include_external_config=False
                    ).errors
                    if f.check_id == "NUM-27"
                ],
                [],
            )

            w.set_table("1", "hunger.level", num.from_int(241))
            snap_over = core.world().snapshot_with_index()
            num27_over = [
                f
                for f in engine.evaluate(
                    snap_over, include_external_config=False
                ).errors
                if f.check_id == "NUM-27"
            ]
            self.assertEqual(len(num27_over), 1)
            self.assertIn("hunger.level", num27_over[0].message)
            self.assertEqual(num27_over[0].involved_character_ids, [1])

            w.set_table("1", "hunger.level", -1)
            snap_neg = core.world().snapshot_with_index()
            rep_neg = check_state(snap_neg, check_ids=("NUM-27",))
            self.assertEqual(len(rep_neg.errors), 1)
            self.assertIn("hunger.level", rep_neg.errors[0].message)

            modes.set_debug(True)
            snap_dbg = core.world().snapshot_with_index()
            self.assertEqual(
                check_state(snap_dbg, check_ids=("NUM-27",)).failures, ()
            )

        without_hunger = tuple(
            p for p in contract.active_plugins() if p.id != "hunger"
        )
        with self._mounted_plugins(without_hunger):
            self.assertIsNone(contract.active_plugin("hunger"))
            self.world.chara(0, "博士")
            self.world.chara(1, "干员")
            with kernel_data.scratch():
                snap_ok = core.world().snapshot_with_index()
                self.assertEqual(
                    check_state(snap_ok, check_ids=("NUM-27",)).failures, ()
                )
                needs.set(1, tired=num.from_int(161))
                snap_tired = core.world().snapshot_with_index()
                rep_tired = check_state(snap_tired, check_ids=("NUM-27",))
                self.assertEqual(len(rep_tired.errors), 1)
                self.assertIn("needs.tired", rep_tired.errors[0].message)
                self.assertNotIn("hunger.level", rep_tired.errors[0].message)
