# -*- coding: UTF-8 -*-
"""
world 夹具自身的测试
====================
默认角色穿着衣服、异常位全部正常；裸体角色须写明；复原后游戏状态与随机源回到同一起点；快速层拒绝导入受禁模块。
"""

import datetime
import importlib.util
import random
import uuid
from unittest import mock

import numpy

from Script.Config import game_config, normal_config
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
from tests import kernel_data, world
from tests.fast import FORBIDDEN, FastLayerImportError
from tests.fast.base import FastTestCase
from tests.world import FixtureError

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
        before = core.state()
        with (
            mock.patch.object(world, "STANDARD_OUTFIT", {}),
            mock.patch.object(
                core, "reset_state", wraps=core.reset_state
            ) as reset_state,
            self.assertRaises(FixtureError),
        ):
            self.world.chara(1, "干员")
        self.assertEqual(reset_state.call_count, 0)
        self.assertIs(core.state(), before)
        self.assertNotIn(1, identity.table())
        self.world.chara(1, "干员")
        self.assertEqual(handle_premise.handle_normal_all(1), 1)

    def test_chara_and_move_batch_and_match_outer_writing(self) -> None:
        """独立调用 chara 与 move 各只重置内核一次，且与在外层 writing 缓冲区内构建得到相同状态"""
        with mock.patch.object(
            core, "reset_state", wraps=core.reset_state
        ) as reset_state:
            self.world.chara(0, "博士")
            self.world.chara(1, "干员", position=ROOM)
            self.world.move(1, world.DEFAULT_SCENE)
        self.assertEqual(reset_state.call_count, 3)
        standalone = core.state()

        self.world.reset()
        with mock.patch.object(
            core, "reset_state", wraps=core.reset_state
        ) as reset_state:
            with kernel_data.writing():
                self.world.chara(0, "博士")
                self.world.chara(1, "干员", position=ROOM)
                self.world.move(1, world.DEFAULT_SCENE)
                self.assertEqual(reset_state.call_count, 0)
            self.assertEqual(reset_state.call_count, 1)
        self.assertEqual(core.state(), standalone)

    def test_unknown_scene_refused(self) -> None:
        """不存在的场景路径抛 FixtureError"""
        with self.assertRaises(FixtureError):
            self.world.scene(["没有", "这里"])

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
        self.assertEqual(scene_state.occupants(room.scene_path), [])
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
        """每次复原后 random、numpy.random 与 uuid.uuid4 给出同一串值"""
        first = (random.random(), numpy.random.random(), uuid.uuid4())
        self.world.reset()
        self.assertEqual(
            (random.random(), numpy.random.random(), uuid.uuid4()), first
        )

    def test_forbidden_import_refused(self) -> None:
        """查找受禁模块时抛 FastLayerImportError（find_spec 只查找、不执行模块）"""
        for name in sorted(FORBIDDEN):
            with (
                self.subTest(name=name),
                self.assertRaises(FastLayerImportError),
            ):
                importlib.util.find_spec(name)
