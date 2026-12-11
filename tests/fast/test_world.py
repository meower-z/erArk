# -*- coding: UTF-8 -*-
"""
world 夹具自身的测试
====================
默认角色穿着衣服、异常位全部正常；裸体角色须写明；复原后游戏状态与随机源回到同一起点；
FastWorld 跳过口上表与角色模板，快速层拒绝受禁导入与全量载入，合成模板与合成口上在护栏下照常工作。
"""

import datetime
import importlib.util
import random
import uuid
from unittest import mock

from Script.Config import character_config, game_config, normal_config
from Script.Core import game_type
from Script.Design import game_time as clock
from Script.Design import handle_premise
from Script.Kernel import core
from Script.Modules.domains import (
    identity,
    npc_template,
    roster,
    scene_state,
    warehouse,
)
from tests import kernel_data, npc_templates, talk_rows, world
from tests.fast import (
    FORBIDDEN,
    FORBIDDEN_TALK_LOADERS,
    FastLayerFullLoadError,
    FastLayerImportError,
    FastWorld,
)
from tests.fast.base import FastTestCase
from tests.world import FixtureError, MinimalWorld

ROOM = ["中枢", "博士房间"]


class WorldTest(FastTestCase):
    """MinimalWorld 的造人、场景与复原"""

    def test_default_chara_dressed_and_normal(self) -> None:
        """默认角色不是大致全裸，normal_all 为 1"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.assertEqual(handle_premise.handle_cloth_most_off(1), 0)
        self.assertEqual(handle_premise.handle_normal_all(1), 1)

    def test_naked_chara_on_request(self) -> None:
        """naked=True 的角色全裸，只有异常位4异常"""
        self.world.chara(0, "博士")
        self.world.chara(1, "干员", naked=True)
        self.assertEqual(handle_premise.handle_cloth_off(1), 1)
        self.assertEqual(
            [
                getattr(handle_premise, f"handle_normal_{bit}")(1)
                for bit in range(1, 8)
            ],
            [1, 1, 1, 0, 1, 1, 1],
        )

    def test_npc_before_player_refused(self) -> None:
        """先造 NPC 再造玩家时抛 FixtureError"""
        with self.assertRaises(FixtureError):
            self.world.chara(1, "干员")

    def test_failed_check_leaves_no_chara(self) -> None:
        """状态核对失败的角色不改动内核状态，也不留在身份表里。同一个 id 随后可以再造"""
        self.world.chara(0, "博士")
        before = core.world().snapshot_with_index()
        with (
            mock.patch.object(world, "STANDARD_OUTFIT", {}),
            mock.patch.object(
                core, "reset_state", wraps=core.reset_state
            ) as reset_state,
            self.assertRaises(FixtureError),
        ):
            self.world.chara(1, "干员")
        self.assertEqual(reset_state.call_count, 0)
        self.assertEqual(core.world().snapshot_with_index(), before)
        self.assertNotIn(1, identity.table())
        self.world.chara(1, "干员")
        self.assertEqual(handle_premise.handle_normal_all(1), 1)

    def test_chara_and_move_batch_and_match_outer_writing(self) -> None:
        """独立调用 chara 与 move 各提交事务一次，且与在外层 writing 事务块内构建得到相同状态"""
        with mock.patch.object(
            core.World,
            "transaction",
            autospec=True,
            side_effect=core.World.transaction,
        ) as txn:
            self.world.chara(0, "博士")
            self.world.chara(1, "干员", position=ROOM)
            self.world.move(1, world.DEFAULT_SCENE)
        self.assertEqual(txn.call_count, 3)
        standalone = core.world().snapshot_with_index()

        self.world.reset()
        with mock.patch.object(
            core.World,
            "transaction",
            autospec=True,
            side_effect=core.World.transaction,
        ) as txn:
            with kernel_data.writing():
                self.world.chara(0, "博士")
                self.world.chara(1, "干员", position=ROOM)
                self.world.move(1, world.DEFAULT_SCENE)
                self.assertEqual(txn.call_count, 1)
            self.assertEqual(txn.call_count, 1)
        self.assertEqual(core.world().snapshot_with_index(), standalone)

    def test_unknown_scene_refused(self) -> None:
        """不存在的场景路径抛 FixtureError"""
        with self.assertRaises(FixtureError):
            self.world.scene(["没有", "这里"])

    def test_world_changed_detects_flushed_direct_and_index_writes(
        self,
    ) -> None:
        """world_changed 能检出无事务直写并回流后的变化以及仅写派生索引的变化"""
        self.world.chara(0, "博士")
        stamp = world.record_world_stamp()
        self.assertFalse(world.world_changed(stamp))

        w = core.world()
        epoch_before = w.epoch
        w.set_table(None, "direct.unwrapped", 1)
        core.instant()
        self.assertEqual(w.epoch, epoch_before)
        self.assertEqual(w.journal.pending_feed_count, 0)
        self.assertTrue(world.world_changed(stamp))

        stamp_after_direct = world.record_world_stamp()
        self.assertFalse(world.world_changed(stamp_after_direct))

        w.set_index("derived.probe", {"k": 1})
        self.assertEqual(w.epoch, epoch_before)
        self.assertEqual(w.journal.pending_feed_count, 0)
        self.assertTrue(world.world_changed(stamp_after_direct))

        stamp_after_idx = world.record_world_stamp()
        self.assertFalse(world.world_changed(stamp_after_idx))
        w.delete_index("derived.probe")
        self.assertTrue(world.world_changed(stamp_after_idx))

    def test_reset_restores_state(self) -> None:
        """reset 单次重置内核，并恢复角色、仓库、场景、时钟、模板及通用配置（含删掉新增键）"""
        game_time = clock.now()
        empty_stock = {rid: 0 for rid in game_config.config_resouce}
        first_rid = next(iter(empty_stock))
        orig_width = normal_config.config_normal.text_width
        orig_dpi = normal_config.config_normal.tk_dpi

        self.assertEqual(warehouse.stock(), empty_stock)
        self.world.chara(0, "博士", position=ROOM)
        self.world.chara(1, "干员", position=ROOM)
        room = self.world.scene(ROOM)
        kernel_data.put(scene_state.set_close_flag, room.scene_path, 1)
        with kernel_data.writing():
            warehouse.set(first_rid, 99)
            warehouse.set_extra_modules(3)
        world.set_clock(game_time + datetime.timedelta(days=1))
        template = game_type.NpcTem()
        template.AdvNpc = 9999
        kernel_data.written(npc_template.add, template)
        normal_config.config_normal.text_width = orig_width + 7
        del normal_config.config_normal.tk_dpi
        vars(normal_config.config_normal)["extra_test_key"] = "temp"

        with mock.patch.object(
            core, "reset_state", wraps=core.reset_state
        ) as reset_state:
            self.world.reset()
        self.assertEqual(reset_state.call_count, 1)
        self.assertEqual(identity.table(), {})
        self.assertEqual(roster.active(), set())
        self.assertEqual(warehouse.stock(), empty_stock)
        self.assertEqual(warehouse.extra_modules(), 0)
        self.assertEqual(scene_state.close_flag(room.scene_path), 0)
        self.assertEqual(scene_state.occupants(room.scene_path), ())
        self.assertEqual(clock.now(), game_time)
        self.assertIsNone(npc_template.get(9999))
        self.assertEqual(normal_config.config_normal.text_width, orig_width)
        self.assertEqual(normal_config.config_normal.tk_dpi, orig_dpi)
        self.assertNotIn("extra_test_key", vars(normal_config.config_normal))

    def test_new_game_clock_is_start_time(self) -> None:
        """开新游戏读的开局时间是 START_TIME，不是 config.ini 的；测试改过的配置复原时恢复"""
        from Script.Modules.save_load import kernel_state

        self.assertEqual(
            kernel_state.first_clock(), clock.minutes(world.start_time())
        )
        normal_config.config_normal.text_width += 1
        width = normal_config.config_normal.text_width
        self.world.reset()
        self.assertEqual(normal_config.config_normal.text_width, width - 1)

    def test_reset_reseeds_random(self) -> None:
        """每次复原后 random 与 uuid.uuid4 给出同一串值"""
        first = (random.random(), uuid.uuid4())
        self.world.reset()
        self.assertEqual((random.random(), uuid.uuid4()), first)

    def test_forbidden_import_refused(self) -> None:
        """查找受禁模块时抛 FastLayerImportError（find_spec 只查找、不执行模块）"""
        for name in sorted(FORBIDDEN):
            with (
                self.subTest(name=name),
                self.assertRaises(FastLayerImportError),
            ):
                importlib.util.find_spec(name)

    def test_minimal_world_skips_talk_and_templates(self) -> None:
        """快速层载入 FastWorld：口上表与角色模板表为空，非口上配置表照常载入，且同进程不能再载入 MinimalWorld"""
        self.assertIs(type(self.world), FastWorld)
        with self.assertRaises(RuntimeError):
            MinimalWorld.load()
        for table in (
            game_config.config_talk,
            game_config.config_talk_data,
            game_config.config_talk_data_by_chara_adv,
            game_config.config_talk_premise_data,
            game_config.config_talk_common_data,
            game_config.config_talk_common_cid_list_by_type,
            game_config.config_talk_common_cid_list_by_part,
            game_config.config_talk_common_action_part_type_set,
            game_config.config_talk_common_premise_data,
            game_config.character_talk_data,
            game_config.talk_common_data,
            character_config.character_tem_list,
            character_config.character_config_data,
        ):
            self.assertEqual(len(table), 0)
        self.assertGreater(len(game_config.config_talent), 0)
        self.assertGreater(len(game_config.config_clothing_tem), 0)
        self.assertGreater(len(game_config.config_behavior), 0)

    def test_no_full_load_guard_blocks_talk_and_templates(self) -> None:
        """快速层内全量配置初始化、LOADERS 中的口上载入器或 359 角色模板批量载入均抛 FastLayerFullLoadError，显式窄表初始化仍可用"""
        cases = (
            ("init_default", lambda: game_config.init()),
            ("init_none", lambda: game_config.init(None)),
            (
                "init_load_talk",
                lambda: game_config.init([game_config.load_talk]),
            ),
            (
                "init_load_talk_common",
                lambda: game_config.init([game_config.load_talk_common]),
            ),
            ("init_all_loaders", lambda: game_config.init(game_config.LOADERS)),
            ("load_talk", game_config.load_talk),
            ("load_talk_common", game_config.load_talk_common),
            ("reload_talk_data", game_config.reload_talk_data),
            (
                "init_character_tem_data",
                character_config.init_character_tem_data,
            ),
        )
        for label, call in cases:
            with (
                self.subTest(case=label),
                self.assertRaises(FastLayerFullLoadError) as caught,
            ):
                call()
            message = str(caught.exception)
            self.assertIn("快速层禁止", message)
            self.assertIn("tests/slow", message)

        self.assertIn(game_config.load_talk, game_config.LOADERS)
        self.assertIn(game_config.load_talk_common, game_config.LOADERS)
        talk_loaders = [
            loader
            for loader in game_config.LOADERS
            if loader.__name__ in FORBIDDEN_TALK_LOADERS
        ]
        self.assertEqual(
            {loader.__name__ for loader in talk_loaders}, FORBIDDEN_TALK_LOADERS
        )
        for loader in talk_loaders:
            with (
                self.subTest(loader=loader.__name__),
                self.assertRaises(FastLayerFullLoadError) as caught,
            ):
                loader()
            message = str(caught.exception)
            self.assertIn("快速层禁止", message)
            self.assertIn("tests/slow", message)

        with (
            mock.patch.dict(game_config.config_talent, clear=True),
            mock.patch.dict(game_config.config_talent_type_data, clear=True),
        ):
            game_config.init([game_config.load_talent_type_data])
            self.assertGreater(len(game_config.config_talent), 0)

    def test_synthetic_helpers_work_under_no_full_load_guard(self) -> None:
        """禁全量载入护栏开启时，合成角色模板与合成口上辅助均可正常注入并在退出后复原为空"""
        tem = npc_templates.template(8001, "合成干员")
        with npc_templates.only(tem):
            self.assertEqual(list(character_config.character_tem_list), [8001])
            self.assertEqual(
                character_config.character_tem_list[8001].Name, "合成干员"
            )
        self.assertEqual(character_config.character_tem_list, {})

        line = talk_rows.row("chat", "你好", adv_id=8001, cid="合成_chat_1")
        with talk_rows.only(line):
            self.assertIn("合成_chat_1", game_config.config_talk)
            self.assertEqual(
                game_config.config_talk_data["chat"], {"合成_chat_1"}
            )
            self.assertEqual(
                game_config.config_talk_data_by_chara_adv["chat"][8001][1],
                ["合成_chat_1"],
            )
            self.assertEqual(
                game_config.config_talk_premise_data["合成_chat_1"], {"high_1"}
            )
        self.assertEqual(game_config.config_talk, {})
        self.assertEqual(game_config.config_talk_data, {})
        self.assertEqual(game_config.config_talk_data_by_chara_adv, {})
        self.assertEqual(game_config.config_talk_premise_data, {})
