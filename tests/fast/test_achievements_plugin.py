"""
蚀刻章可选插件快速测试
======================
验证 plugins/achievements 启用后的读写桥接、指令登记、旧存档认领迁移、
关闭后的默认值与空写降级，以及停用期间存档数据无损暂存与恢复。
"""

from __future__ import annotations

from typing import Any
from unittest import mock

from plugins import achievements, instruct_registry
from Script.Core import constant, game_type
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules.domains import _store, achievement
from Script.Modules.gameplay_resolution import achievement_service
from Script.Modules.save_load import (
    kernel_state,
    plugin_migrations,
    plugin_saves,
)
from Script.System.Instruct_System import handle_instruct
from tests import kernel_data
from tests.fast.base import FastTestCase


def _off() -> Any:
    """将契约活跃插件查询模拟为空以测试关闭态降级"""
    return mock.patch.object(contract, "active_plugin", return_value=None)


class AchievementsPluginTest(FastTestCase):
    """验证蚀刻章插件桥接读写、关闭降级、旧档迁移与指令登记"""

    def setUp(self) -> None:
        """准备主角与独立测试存档上下文"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(kernel_data.scratch())

    def test_bridge_writes_and_reads(self) -> None:
        """启用状态下通过 domains/achievement 读写与导出恢复全部保持一致"""
        achievement.add("gift_count", 2)
        achievement.add("gift_count")
        achievement.append("visited_nation_list", 4)
        achievement.set_entry("achievement_dict", 12, True)
        achievement.add_entry("drunk_sex_record", 3, 2)
        achievement.append_entry("group_sex_record", 5, 1)
        self.assertEqual(achievement.get("gift_count"), 3)
        self.assertEqual(achievement.get("visited_nation_list"), [4])
        self.assertTrue(achievement.done(12))
        self.assertFalse(achievement.done(13))
        self.assertEqual(achievement.get("drunk_sex_record"), {3: 2})
        self.assertEqual(achievement.get("group_sex_record"), {5: [1]})
        state = achievements.state(contract.ReadView(core.world()))
        self.assertEqual(state["gift_count"], 3)
        self.assertIsInstance(achievement.view(), game_type.ACHIEVEMENT)
        stored = achievement.stored()
        achievement.restore(achievement.DEFAULT)
        self.assertEqual(achievement.get("gift_count"), 0)
        self.assertFalse(achievement.done(12))
        achievement.restore(stored)
        self.assertEqual(achievement.stored(), stored)

    def test_disabled_plugin_reads_defaults_and_skips_writes(self) -> None:
        """插件关闭时读取返回默认值，写入与成就结算均跳过且不破坏原有数据"""
        achievement.add("gift_count", 5)
        achievement.set_entry("achievement_dict", 12, True)
        with _off():
            self.assertFalse(achievement.is_open())
            self.assertEqual(achievement.get("gift_count"), 0)
            self.assertFalse(achievement.done(12))
            achievement.add("gift_count", 9)
            achievement.set_entry("achievement_dict", 13, True)
            self.assertEqual(achievement_service.settle_by_type("gift"), [])
            self.assertEqual(achievement_service.refresh_all(), [])
            self.assertFalse(
                achievement_service.get_achievement_judge_by_value(12, 0)
            )
        self.assertEqual(achievement.get("gift_count"), 5)
        self.assertFalse(achievement.done(13))

    def test_missing_index_reads_defaults(self) -> None:
        """索引未物化时读取与导出安全回退至默认值"""
        achievement.add("gift_count", 5)
        with mock.patch.object(contract.ReadView, "lookup", return_value=None):
            self.assertEqual(achievement.get("gift_count"), 0)
            self.assertEqual(achievement.stored(), dict(achievement.DEFAULT))

    def test_legacy_key_migrates_once(self) -> None:
        """旧全局键 world.achievement 认领迁移幂等且迁移后清除旧键"""
        legacy: dict[str, core.JSON] = {
            **achievement.DEFAULT,
            "gift_count": 4,
            "visited_nation_list": (1, 2),
            "group_sex_record": {"3": (1, 2)},
            "achievement_dict": {"7": True},
            "sleep_sex_record": {"2": 6},
        }
        _store.put(None, achievements.LEGACY_KEY, legacy)
        plugin_migrations.run_claim_and_adopt(core.world())
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, achievements.LEGACY_KEY))
        self.assertEqual(achievement.get("gift_count"), 4)
        self.assertEqual(achievement.get("visited_nation_list"), [1, 2])
        self.assertTrue(achievement.done(7))
        self.assertEqual(achievement.get("group_sex_record"), {3: [1, 2]})
        self.assertEqual(achievement.get("sleep_sex_record"), {2: 6})

    def test_pickled_achievement_adopts_into_legacy_key(self) -> None:
        """旧 pickle 存档中的 achievement 经由旧全局键无损迁入插件"""
        old = game_type.ACHIEVEMENT()
        old.gift_count = 6
        old.achievement_dict = {9: True}
        loaded: dict[str, Any] = {"achievement": old}
        achievement.adopt_old_save(loaded, 11)
        self.assertNotIn("achievement", loaded)
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertEqual(achievement.get("gift_count"), 6)
        self.assertTrue(achievement.done(9))

    def test_see_instruct_opens_achievement_panel(self) -> None:
        """see_achievement 指令由插件登记并打开蚀刻章面板"""
        self.assertEqual(
            achievements.SEE_PANEL_ID, constant.Panel.SEE_ACHIEVEMENT
        )
        self.assertTrue(
            instruct_registry.has_instruct(constant.Instruct.SEE_ACHIEVEMENT)
        )
        self.assertEqual(
            handle_instruct.handle_instruct(constant.Instruct.SEE_ACHIEVEMENT),
            constant.Panel.SEE_ACHIEVEMENT,
        )


class AchievementsParkedSaveTest(FastTestCase):
    """验证蚀刻章插件停用期间的存档暂存与重开恢复"""

    def tearDown(self) -> None:
        """清理本次测试挂载的插件"""
        contract.mount_plugins(())
        super().tearDown()

    def test_parked_achievements_roundtrip(self) -> None:
        """停用插件后成就数据无损停泊在存档中，重新启用后完整还原"""
        core.load(())
        contract.mount_plugins((achievements.PLUGIN,))
        w_on = core.World(schema.default_schema(), clock=0)
        w_on.add_character(
            "0",
            Action(
                "0",
                core.idle.name,
                None,
                0,
                0,
                ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        handle = contract.WriteHandle(w_on)
        achievements.put(handle, "gift_count", 8)
        achievements.put(handle, "achievement_dict", {"5": True})
        doc_on = kernel_state.encode_world(w_on)
        self.assertIn("achievements", doc_on["plugins"])

        contract.mount_plugins(())
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        self.assertIn("achievements", plugin_saves.parked_plugins(w_off))
        doc_off = kernel_state.encode_world(w_off)
        self.assertEqual(
            doc_off["plugins"]["achievements"],
            doc_on["plugins"]["achievements"],
        )

        contract.mount_plugins((achievements.PLUGIN,))
        w_back = kernel_state.decode_world(doc_off, tagged=True)
        state = achievements.state(contract.ReadView(w_back))
        self.assertEqual(state["gift_count"], 8)
        self.assertEqual(dict(state["achievement_dict"]), {"5": True})
