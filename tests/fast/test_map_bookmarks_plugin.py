"""地图收藏可选插件（plugins.map_bookmarks）的桥接、开关降级、旧档迁移与停放往返测试。"""

from __future__ import annotations

from typing import Any
from unittest import mock

from plugins import map_bookmarks
from Script.Design.handle_premise import handle_premise_place as premise
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules.domains import _store, activity
from Script.Modules.domains import bookmarks as bookmark_domain
from Script.Modules.gameplay_resolution import world_view_service
from Script.Modules.save_load import (
    kernel_state,
    plugin_migrations,
    plugin_saves,
)
from tests import bookmarks, kernel_data
from tests.fast.base import FastTestCase

HERE = ["中枢", "博士房间"]
THERE = ["贸易", "成人用品店"]


def _off() -> Any:
    """模拟 map_bookmarks 插件关闭的上下文管理器"""
    return mock.patch.object(contract, "active_plugin", return_value=None)


class MapBookmarksPluginTest(FastTestCase):
    """验证 map_bookmarks 插件的启用桥接、关闭降级与旧存档迁移"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(kernel_data.scratch())
        activity.set_position(0, HERE)

    def test_bridge_adds_removes_and_resets(self) -> None:
        """插件启用时经 world_view_service 与 bookmarks 适配层增删、查前提与重置默认收藏地点"""
        self.assertFalse(world_view_service.here_bookmarked())
        world_view_service.bookmark_here(True)
        self.assertTrue(world_view_service.here_bookmarked())
        self.assertEqual(premise.handle_place_in_collection_list(0), 1)
        world_view_service.bookmark_here(False)
        self.assertEqual(bookmark_domain.places(), [])
        bookmark_domain.reset()
        self.assertEqual(
            bookmarks.places(), [list(p) for p in map_bookmarks.START]
        )

    def test_disabled_plugin_hides_bookmarks_and_skips_writes(self) -> None:
        """插件关闭时隐藏收藏列表、前提按未收藏返回且跳过写入"""
        bookmarks.add(HERE)
        with _off():
            self.assertEqual(bookmark_domain.places(), [])
            self.assertEqual(world_view_service.bookmark_entries(), [])
            self.assertFalse(world_view_service.here_bookmarked())
            self.assertEqual(premise.handle_place_in_collection_list(0), 0)
            self.assertEqual(premise.handle_place_not_in_collection_list(0), 1)
            world_view_service.bookmark_here(True)
            bookmark_domain.reset()
        self.assertEqual(bookmarks.places(), [HERE])

    def test_missing_index_reads_empty(self) -> None:
        """派生索引未物化返回 None 时读取收藏列表与当前收藏状态安全返回空"""
        bookmarks.add(HERE)
        with mock.patch.object(contract.ReadView, "lookup", return_value=None):
            self.assertEqual(bookmark_domain.places(), [])
            self.assertFalse(world_view_service.here_bookmarked())

    def test_legacy_key_migrates_once(self) -> None:
        """旧键 map.bookmarks 迁入插件字段后删除旧键且重复执行幂等"""
        _store.put(None, map_bookmarks.LEGACY_KEY, (tuple(THERE),))
        plugin_migrations.run_claim_and_adopt(core.world())
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertIsNone(_store.get(None, map_bookmarks.LEGACY_KEY))
        self.assertEqual(bookmarks.places(), [THERE])

    def test_pickled_list_adopts_into_legacy_key(self) -> None:
        """旧版 pickle 中的 collect_position_list 经 bookmarks.adopt_old_save 与认领迁入插件字段"""
        loaded = {"collect_position_list": [THERE, HERE]}
        bookmark_domain.adopt_old_save(loaded, 26)
        self.assertNotIn("collect_position_list", loaded)
        plugin_migrations.run_claim_and_adopt(core.world())
        self.assertEqual(bookmarks.places(), [THERE, HERE])


class MapBookmarksParkedSaveTest(FastTestCase):
    """验证 map_bookmarks 插件关闭再开启后的存档停放无损往返"""

    def tearDown(self) -> None:
        contract.mount_plugins(())
        super().tearDown()

    def test_parked_bookmarks_roundtrip(self) -> None:
        """启用保存、关闭停放再保存、重新启用读回后收藏地点保持不变"""
        core.load(())
        contract.mount_plugins((map_bookmarks.PLUGIN,))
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
        map_bookmarks.add(handle, THERE)
        map_bookmarks.add(handle, HERE)
        doc_on = kernel_state.encode_world(w_on)
        self.assertIn("map_bookmarks", doc_on["plugins"])

        contract.mount_plugins(())
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        self.assertIn("map_bookmarks", plugin_saves.parked_plugins(w_off))
        doc_off = kernel_state.encode_world(w_off)
        self.assertEqual(
            doc_off["plugins"]["map_bookmarks"],
            doc_on["plugins"]["map_bookmarks"],
        )

        contract.mount_plugins((map_bookmarks.PLUGIN,))
        w_back = kernel_state.decode_world(doc_off, tagged=True)
        self.assertEqual(
            map_bookmarks.places(contract.ReadView(w_back)),
            (tuple(THERE), tuple(HERE)),
        )
