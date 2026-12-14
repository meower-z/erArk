"""
教育测试引导 PluginSession 挂载与增量目标筛选失效回归测试
==========================================================
验证 tests/education/_session.py 通过 PluginSession.enter_session 挂载默认启用的契约插件，
确保 hunger.level 写入命中真实列槽且触发 journal 变更，同时验证已跟踪列槽触发 TargetTier 缓存失效，
并兼容 npc_turn 追加事件屏蔽模块。
"""

from __future__ import annotations

from types import ModuleType
from unittest import mock

from Script.Config import game_config
from Script.Core import num
from Script.Design import npc_ai_target_filter as targets
from Script.Kernel import contract, core, journal, schema
from Script.Modules import load_order, plugins
from Script.Modules.domains import needs
from tests import hunger_level as hunger
from plugins import hunger as hunger_plugin
from tests import kernel_data, world
from tests.education import _session as edu_session
from tests.fast.base import FastTestCase


def _planned(order: tuple[ModuleType, ...]) -> tuple[str, ...]:
    return plugins.REGISTRY.plan_order(
        tuple(mod.__name__ for mod in order), plugins.PluginSelection()
    )


class EducationBootstrapSessionTest(FastTestCase):
    """验证教育测试会话载入辅助挂载契约插件、维护列槽失效并兼容附加模块"""

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(
            plugins.SESSION.enter_session,
            load_order.LOAD_ORDER,
            plugins.PluginSelection(),
        )

    def test_enter_session_mounts_hunger_and_invalidates_target_tier(
        self,
    ) -> None:
        """经 edu_session.enter_session 启动会话后，hunger.level 绑定到列槽，且已跟踪列写入触发 TargetTier 缓存失效。"""
        contract.mount_plugins(())
        core.load(())
        self.assertIsNone(contract.active_plugin("hunger"))
        self.assertFalse(schema.default_schema().has(hunger.KEY))

        edu_session.enter_session(force=True)
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertTrue(schema.default_schema().has(hunger.KEY))
        self.assertEqual(core.loaded_plugins(), _planned(load_order.LOAD_ORDER))

        world.set_clock(world.start_time())
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(kernel_data.scratch())
        self.enterContext(
            mock.patch.object(targets, "_target_tier_filters", {})
        )
        premises = {
            "hungry": {"hunger.ge_80"},
            "tired": {"tired_ge_85"},
        }
        self.enterContext(
            mock.patch.object(
                game_config, "config_target_premise_data", premises
            )
        )
        self.enterContext(
            mock.patch.object(
                game_config,
                "config_target_type_index",
                {0: ["hungry", "tired"]},
            )
        )

        live = core.world()
        slot = live.layout.character.column_index.get((hunger.KEY, None))
        tired_slot = live.layout.character.column_index.get(
            (needs.KEYS["tired"], None)
        )
        self.assertIsNotNone(slot)
        self.assertIsNotNone(tired_slot)
        assert slot is not None
        assert tired_slot is not None
        self.assertGreaterEqual(slot, 0)
        self.assertGreaterEqual(tired_slot, 0)

        hunger.set(1, num.from_int(50))
        needs.set(1, tired=num.from_int(10))
        got_before = targets.match_target_tier(
            0, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
        )
        self.assertEqual(got_before, [])

        live.journal.clear_feed()
        hunger.set(1, num.from_int(230))
        needs.set(1, tired=num.from_int(150))
        row = live.row_of("1")
        feed = live.journal.peek_feed()
        self.assertIn((journal.SCOPE_CHARACTER, row, slot), feed)
        self.assertIn((journal.SCOPE_CHARACTER, row, tired_slot), feed)

        got_after = targets.match_target_tier(
            0, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
        )
        self.assertEqual(got_after, ["hungry", "tired"])

    def test_enter_session_with_extra_module_and_restore(self) -> None:
        """附加 npc_turn 风格尾部模块时省略 outer_order 不抛 PluginOrderError 且持续挂载 hunger"""
        spy = ModuleType("tests._edu_session_spy")
        edu_session.enter_session((spy,))
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertEqual(
            core.loaded_plugins(), _planned((*load_order.LOAD_ORDER, spy))
        )

        edu_session.enter_session()
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertEqual(core.loaded_plugins(), _planned(load_order.LOAD_ORDER))

    def test_enter_session_skips_redundant_reload_unless_forced(self) -> None:
        """会话已与基础顺序一致时 enter_session 跳过重载，仅在 force=True 时重新进入"""
        edu_session.enter_session()
        with mock.patch.object(
            plugins.SESSION,
            "enter_session",
            wraps=plugins.SESSION.enter_session,
        ) as mocked:
            edu_session.enter_session()
            mocked.assert_not_called()
            edu_session.enter_session(force=True)
            mocked.assert_called_once()
