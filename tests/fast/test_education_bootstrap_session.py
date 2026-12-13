"""
教育测试引导 PluginSession 挂载与增量目标筛选失效回归测试
==========================================================
验证 tests/education/_session.py 通过 PluginSession.enter_session 挂载常驻契约插件，
确保 hunger.level 写入命中真实列槽而非 -1 且触发 TargetTier 缓存失效，同时兼容 npc_turn 追加事件屏蔽模块。
"""

from __future__ import annotations

from types import ModuleType
from unittest import mock

from Script.Config import game_config
from Script.Core import num
from Script.Design import npc_ai_target_filter as targets
from Script.Kernel import contract, core, journal, schema
from Script.Modules import load_order, plugins
from Script.Modules.domains import hunger
from plugins import hunger as hunger_plugin
from tests import kernel_data, world
from tests.education import _session as edu_session
from tests.fast.base import FastTestCase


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
        """经 edu_session.enter_session 进入会话并重建世界后，hunger.level 命中有效列槽并失效 hunger_ge_80 缓存"""
        plugins.SESSION.leave_session(load_order.LOAD_ORDER)
        core.unload()
        self.assertIsNone(contract.active_plugin("hunger"))
        self.assertFalse(schema.default_schema().has(hunger.KEY))

        edu_session.enter_session(force=True)
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertTrue(schema.default_schema().has(hunger.KEY))
        self.assertEqual(
            core.loaded_plugins(),
            tuple(mod.__name__ for mod in load_order.LOAD_ORDER),
        )

        world.set_clock(world.start_time())
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.enterContext(kernel_data.scratch())
        self.enterContext(
            mock.patch.object(targets, "_target_tier_filters", {})
        )
        premises = {"hungry": {"hunger_ge_80"}}
        self.enterContext(
            mock.patch.object(
                game_config, "config_target_premise_data", premises
            )
        )
        self.enterContext(
            mock.patch.object(
                game_config, "config_target_type_index", {0: ["hungry"]}
            )
        )

        live = core.world()
        slot = live.layout.character.column_index.get((hunger.KEY, None))
        self.assertIsNotNone(slot)
        assert slot is not None
        self.assertGreaterEqual(slot, 0)

        hunger.set(1, num.from_int(50))
        got_before = targets.match_target_tier(
            0, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
        )
        self.assertEqual(got_before, [])

        live.journal.clear_feed()
        hunger.set(1, num.from_int(230))
        row = live.row_of("1")
        self.assertIn(
            (journal.SCOPE_CHARACTER, row, slot), live.journal.peek_feed()
        )

        got_after = targets.match_target_tier(
            0, targets.TargetSnapshot(1, {}), {}, {}, set(), set()
        )
        self.assertEqual(got_after, ["hungry"])

    def test_enter_session_with_extra_module_and_restore(self) -> None:
        """附加 npc_turn 风格尾部模块时省略 outer_order 不抛 PluginOrderError 且持续挂载 hunger"""
        spy = ModuleType("tests._edu_session_spy")
        edu_session.enter_session((spy,))
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertEqual(
            core.loaded_plugins(),
            (
                *tuple(mod.__name__ for mod in load_order.LOAD_ORDER),
                spy.__name__,
            ),
        )

        edu_session.enter_session()
        self.assertTrue(plugins.SESSION.is_active)
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        self.assertEqual(
            core.loaded_plugins(),
            tuple(mod.__name__ for mod in load_order.LOAD_ORDER),
        )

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
