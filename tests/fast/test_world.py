# -*- coding: UTF-8 -*-
"""
world 夹具自身的测试
====================
默认角色穿着衣服、异常位全部正常；裸体角色须写明；造角色失败时内核状态不变；
复原后游戏状态、库存、配置与随机源回到同一起点；快速层拒绝导入受禁模块。
"""

import datetime
import importlib.util
import random
import uuid
from unittest import mock

import numpy

from Script.Core import game_type
from Script.Design import game_time as clock
from Script.Design import handle_premise
from Script.Kernel import core
from Script.Modules.domains import npc_template, scene_state, warehouse
from tests import kernel_data, world
from tests.fast import FORBIDDEN, FastLayerImportError
from tests.fast.base import FastTestCase
from tests.world import FixtureError
from Script.Modules.domains import identity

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
        """状态核对失败时内核状态不变，角色不在身份表（identity.characters）里。同一个 id 随后可以再造"""
        self.world.chara(0, "博士")
        before = core.state()
        with mock.patch.object(world, "STANDARD_OUTFIT", {}), self.assertRaises(
            FixtureError
        ):
            self.world.chara(1, "干员")
        self.assertEqual(core.state(), before)
        self.assertNotIn(1, identity.table())
        self.world.chara(1, "干员")
        self.assertEqual(handle_premise.handle_normal_all(1), 1)

    def test_chara_same_as_in_caller_buffer(self) -> None:
        """在缓冲区外造的角色与在调用方的 kernel_data.writing 缓冲区里造的，内核状态相同"""

        def build() -> None:
            """造玩家、穿衣的 NPC、在博士房间的裸体 NPC"""
            self.world.chara(0, "博士")
            self.world.chara(1, "干员", race=2, adv=5)
            self.world.chara(2, "裸", position=ROOM, naked=True)

        build()
        alone = core.state()
        self.world.reset()
        with kernel_data.writing():
            build()
        self.assertEqual(core.state(), alone)
        self.assertEqual(
            scene_state.occupants(self.world.scene(ROOM).scene_path), [2]
        )

    def test_unknown_scene_refused(self) -> None:
        """不存在的场景路径抛 FixtureError"""
        with self.assertRaises(FixtureError):
            self.world.scene(["没有", "这里"])

    def test_reset_restores_state(self) -> None:
        """reset 之后，角色表、场景状态、游戏时间与角色模板都回到基线"""
        game_time = clock.now()
        self.world.chara(0, "博士", position=ROOM)
        room = self.world.scene(ROOM)
        kernel_data.put(scene_state.set_close_flag, room.scene_path, 1)
        world.set_clock(game_time + datetime.timedelta(days=1))
        template = game_type.NpcTem()
        template.AdvNpc = 9999
        kernel_data.written(npc_template.add, template)
        self.world.reset()
        self.assertEqual(identity.table(), {})
        self.assertEqual(scene_state.close_flag(room.scene_path), 0)
        self.assertEqual(scene_state.occupants(room.scene_path), [])
        self.assertEqual(clock.now(), game_time)
        self.assertIsNone(npc_template.get(9999))

    def test_new_game_clock_is_start_time(self) -> None:
        """开新游戏读的开局时间是 START_TIME，不是 config.ini 的；测试改过的配置复原时读回来"""
        from Script.Config import normal_config
        from Script.Modules.save_load import kernel_state

        self.assertEqual(
            kernel_state.first_clock(), clock.minutes(world.start_time())
        )
        normal_config.config_normal.text_width += 1
        width = normal_config.config_normal.text_width
        self.world.reset()
        self.assertEqual(normal_config.config_normal.text_width, width - 1)

    def test_reset_restores_state_stock_and_config(self) -> None:
        """
        改了角色、库存与配置（含测试加上的配置项）之后复原：内核状态同复原后的基线，配置同 config.ini，
        每种配置资源的库存为 0
        """
        from Script.Config import game_config, normal_config

        baseline = core.state()
        config = dict(vars(normal_config.config_normal))
        self.world.chara(0, "博士")
        kernel_data.put(
            warehouse.add, next(iter(game_config.config_resouce)), 5
        )
        normal_config.config_normal.text_width += 1
        vars(normal_config.config_normal)["leaked"] = 1
        self.world.reset()
        self.assertEqual(core.state(), baseline)
        self.assertEqual(vars(normal_config.config_normal), config)
        self.assertEqual(
            warehouse.stock(), dict.fromkeys(game_config.config_resouce, 0)
        )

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
            with self.subTest(name=name), self.assertRaises(
                FastLayerImportError
            ):
                importlib.util.find_spec(name)
