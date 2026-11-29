# -*- coding: UTF-8 -*-
"""
设施开线与香薰疗愈次数测试
==========================
- UnlockTest：打开面板、设施升级、修建贸易区子设施与调试满级时的开线和香薰疗愈次数。
- LoadTest：读档时的按等级开线、香薰疗愈次数补填与保留，以及健康存档的无改动加载。
"""

import sys
from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import flow_handle, save_handle
from Script.Design import basement, character_behavior, map_handle
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import chara_life, country, facility
from Script.Modules.domains import maintenance, production, recruit, roster
from Script.Modules.domains import tallies, warehouse
from Script.Modules.gameplay_resolution import actions, debug_world_service
from Script.Modules.gameplay_resolution import working
from Script.Modules.save_load.legacy_pickle import LegacyObject
from Script.UI.Panel import agriculture_production_panel, building_panel
from Script.UI.Panel import class_schedule_panel, recruit_panel
from tests import kernel_data
from tests.fast.base import FastTestCase

WIDTH = 120
""" 绘制测试面板使用的宽度 """
HR = 7
""" 文职部的设施id """
COURTYARD = 16
""" 疗养庭院的设施id """
WORKSHOP = 12
""" 制造加工区的设施id """
HERB = 41
""" 药田的设施id """
OPENED = {
    "recruit": [0, 1, 2, 3],
    "assembly": [0, 1, 2, 3, 4],
    "herb_garden": [0, 1, 2, 3],
    "green_house": [0],
}
""" 四座设施均达 5 级时各类线的线id 映射 """
PANELS = (
    building_panel.Building_Panel,
    agriculture_production_panel.Agriculture_Production_Panel,
    recruit_panel.Recruit_Panel,
    class_schedule_panel.Education_Manage_Panel,
)
""" 基建、农业生产、招募与教育管理四张面板类 """


def _back(return_list: list[str], *args: object) -> str:
    """
    代替 flow_handle.askfor_all，按钮里有「返回」时选它
    Keyword arguments:
    return_list -- 面板给出的按钮返回值
    args -- 其余位置参数，不使用
    Return arguments:
    str -- 返回按钮文本「返回」
    """
    if "返回" not in return_list:
        raise AssertionError(f"按钮里没有「返回」：{return_list}")
    return "返回"


def opened() -> dict[str, list[int]]:
    """
    读取招募线与全部种类生产线当前的线id 列表
    Return arguments:
    dict -- 线种类到已排序线id 列表的映射
    """
    kinds = {kind: sorted(production.lines(kind)) for kind in production.KINDS}
    return {"recruit": sorted(recruit.lines()), **kinds}


def raise_all_to_5() -> None:
    """把文职部、制造加工区、疗养庭院与药田的等级直接设为 5，不开线"""
    for cid in (HR, WORKSHOP, COURTYARD, HERB):
        kernel_data.set_facility_level(cid, 5)


def effect_cid(cid: int) -> int:
    """
    读取设施当前等级的效果id，即基建面板升级按钮传给 level_up 的值
    Keyword arguments:
    cid -- 设施id
    Return arguments:
    int -- 当前等级对应的设施效果id
    """
    name = game_config.config_facility[cid].name
    return game_config.config_facility_effect_data[name][facility.level(cid)]


class UnlockTest(FastTestCase):
    """测试开面板、设施升级、修建贸易区子设施与调试满级时的开线与香薰疗愈次数"""

    def setUp(self) -> None:
        """准备博士与一名干员，将疗养庭院设为 5 级并把香薰疗愈次数设为 2"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        kernel_data.set_facility_level(COURTYARD, 5)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 2)

    def test_panels_write_nothing(self) -> None:
        """四座设施升到 5 级且未开线时分别打开四张面板，断言无状态写入、次数仍为 2 且各线未变"""
        raise_all_to_5()
        before = opened()
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        for panel in PANELS:
            with self.subTest(panel.__name__):
                with working.based_on(core.state()) as buffer:
                    panel(WIDTH).draw()
                    self.assertEqual(buffer.effects(), ())
                self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)
                self.assertEqual(opened(), before)

    def test_other_upgrade_keeps_sessions(self) -> None:
        """基建面板将文职部升到 2 级时招募线为 [0]，升到 3 级时开 1 号线，香薰疗愈次数保持 2"""
        self.enterContext(working.based_on(core.state()))
        panel = building_panel.Building_Panel(WIDTH)
        panel.level_up(effect_cid(HR))
        self.assertEqual(facility.level(HR), 2)
        self.assertEqual(sorted(recruit.lines()), [0])
        panel.level_up(effect_cid(HR))
        self.assertEqual(sorted(recruit.lines()), [0, 1])
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_courtyard_upgrade_adds_difference(self) -> None:
        """疗养庭院 3 级且次数为 0 时升到 4 级得 1 次，再升到 5 级共 2 次"""
        self.enterContext(working.based_on(core.state()))
        facility.set_level(COURTYARD, 3)
        tallies.set(tallies.AROMATHERAPY, 0)
        panel = building_panel.Building_Panel(WIDTH)
        panel.level_up(effect_cid(COURTYARD))
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)
        panel.level_up(effect_cid(COURTYARD))
        self.assertEqual(facility.level(COURTYARD), 5)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_trade_build_keeps_sessions(self) -> None:
        """基建面板修建首个贸易区子设施后该设施开放，香薰疗愈次数保持 2"""
        self.enterContext(working.based_on(core.state()))
        shop = min(c for c in game_config.config_facility_open if c >= 150)
        building_panel.Building_Panel(WIDTH).build_trade(shop)
        self.assertTrue(facility.is_open(shop))
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_debug_max_level_adds_difference(self) -> None:
        """疗养庭院已为 5 级时执行调试升满设施，断言全部 5 级线开齐且香薰疗愈次数保持 2"""
        self.enterContext(working.based_on(core.state()))
        debug_world_service._open_facilities()
        self.assertEqual(opened(), OPENED)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_open_by_level_once(self) -> None:
        """四座设施 5 级时调用 open_by_level 开齐各线且新线空闲，再次调用不产生写入"""
        raise_all_to_5()
        kernel_data.written(facility.open_by_level)
        self.assertEqual(opened(), OPENED)
        self.assertEqual(recruit.lines()[3], recruit.IDLE)
        self.assertEqual(production.lines("assembly")[4], production.IDLE)
        with working.based_on(core.state()) as buffer:
            facility.open_by_level()
            self.assertEqual(buffer.effects(), ())


class LoadTest(FastTestCase):
    """测试读档时的按等级开线、香薰疗愈次数补填与保留"""

    def setUp(self) -> None:
        """创建博士，打桩装档、精确值、投影、交互对象与新周目面板，关闭状态自检并载入模块"""
        super().setUp()
        self.world.chara(0, "博士")
        for module, name in (
            (save_handle, "install_save"),
            (save_handle, "exact_stats"),
            (character_behavior, "settle_player_target"),
        ):
            self.enterContext(mock.patch.object(module, name))
        self.enterContext(
            mock.patch.object(actions, "project", lambda game: game)
        )
        panel = SimpleNamespace(setup=mock.MagicMock())
        self.enterContext(
            mock.patch.dict(sys.modules, {"Script.UI.Panel.new_round": panel})
        )
        settings = normal_config.system_setting.base_setting
        self.enterContext(mock.patch.dict(settings, {14: 0}))
        core.load(load_order.LOAD_ORDER)

    def load(self) -> None:
        """以读档为原因执行一次内核状态重置"""
        core.reset_state(core.state(), {"cause": "load", "save": "1"})

    def test_load_opens_lines_keeps_sessions(self) -> None:
        """四座设施 5 级且未开线、次数为 1 时读档，断言各线开齐且次数保持 1"""
        raise_all_to_5()
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 1)
        self.load()
        self.assertEqual(opened(), OPENED)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)

    def test_load_fills_unrecorded_sessions(self) -> None:
        """疗养庭院 4 级且计数表仅有精液计数时读档，断言香薰疗愈次数补填为 2"""
        kernel_data.set_facility_level(COURTYARD, 4)
        kernel_data.put(tallies.set, tallies.SEMEN, 5)
        drop_sessions()
        self.assertEqual(tallies_table(), {tallies.SEMEN: 5})
        self.load()
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_load_keeps_spent_sessions(self) -> None:
        """疗养庭院 5 级且次数耗尽记为 0 时读档，断言计数表仍保留 0"""
        kernel_data.set_facility_level(COURTYARD, 5)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 1)
        kernel_data.put(tallies.add, tallies.AROMATHERAPY, -1)
        self.load()
        self.assertEqual(tallies_table()[tallies.AROMATHERAPY], 0)

    def test_old_save_sessions(self) -> None:
        """版本 12 旧存档存 0 时读档保留 0，缺该属性时按疗养庭院 4 级补填为 2，两者均记入计数表"""
        old = next(
            o for o, n in tallies.PICKLED.items() if n == tallies.AROMATHERAPY
        )
        drop_sessions()
        for attrs, sessions in (({old: 0}, 0), ({}, 2)):
            with self.subTest(attrs=attrs):
                with working.based_on(core.state()):
                    facility.set_level(COURTYARD, 4)
                    island = LegacyObject()
                    vars(island).update(attrs)
                    tallies.adopt_old_save({"rhodes_island": island}, 12)
                    facility.fill_aromatherapy()
                    self.assertEqual(
                        tallies.get(tallies.AROMATHERAPY), sessions
                    )
                    self.assertTrue(tallies.recorded(tallies.AROMATHERAPY))

    def test_clean_load_changes_nothing(self) -> None:
        """准备完整局内状态（含次数为 0、玩家在编、名册与检修地点），断言读档后状态不变"""
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        with kernel_data.writing():
            country.fill()
            chara_life.work_type.set(1, production.KINDS["assembly"])
            chara_life.work_type.set(2, 21)
            facility.set_level(COURTYARD, 4)
            facility.open_by_level()
            tallies.set(tallies.AROMATHERAPY, 2)
            tallies.add(tallies.AROMATHERAPY, -2)
            warehouse.add(1, 300)
            basement.update_work_people()
            roster.add(0)
            office = ["中枢", "博士办公室"]
            maintenance.set_place(
                2, map_handle.get_map_system_path_str_for_list(office)
            )
        before = core.state()
        self.assertEqual(tallies_table()[tallies.AROMATHERAPY], 0)
        self.assertIn(0, roster.active())
        self.load()
        self.assertEqual(core.state(), before)


def tallies_table() -> dict[str, int]:
    """
    读取当前游戏状态里存着的基地计数表副本
    Return arguments:
    dict -- 计数名到数值的映射
    """
    stored = working.get(None, tallies.KEY, core.state())
    return dict(cast(Mapping[str, int], stored))


def drop_sessions() -> None:
    """从当前游戏状态的基地计数表里移除香薰疗愈次数键，保留其余计数"""
    kept = tallies_table()
    kept.pop(tallies.AROMATHERAPY, None)
    core.reset_state(core.with_value(core.state(), None, tallies.KEY, kept))
