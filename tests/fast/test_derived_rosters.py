# -*- coding: UTF-8 -*-
"""
岗位名册、有效主负责人与版本 29 存档兼容测试
============================================
- DerivedRosterTest：验证岗位名册、生产工人名单与在岗人数随换岗、外勤离舰与归队、访客离开、
  角色删除及名册增删即时更新且按角色编号升序排列，并验证十三项人员与概览界面在存在离任主负责人时
  零写入。
- EffectiveLeadTest：验证在岗主交易员正常报价并执行每日自动交易，主交易员删除或改岗后各贸易
  界面显示空缺且自动交易停止。
- LegacySaveTest：验证读入含过期名册字段的版本 29 存档时丢弃这些字段并按角色岗位派生名册，
  损坏的版本 29 存档抛出 SaveRefused 且内核状态不变，以及读档修复缺失驻外标记的旧外交官数据。
"""

import json
import sys
import tempfile
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from Script.Config import game_config
from Script.Core import flow_handle, save_handle
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import chara_life, country, diplomacy, economy
from Script.Modules.domains import flags, identity, production, recruit
from Script.Modules.domains import roster, visitor, warehouse, work
from Script.Modules.gameplay_resolution import basement_overview_service
from Script.Modules.gameplay_resolution import resource_exchange_service
from Script.Modules.gameplay_resolution import roster_lifecycle_service
from Script.Modules.gameplay_resolution import trade_service, visitor_service
from Script.Modules.gameplay_resolution import work_assignment_service
from Script.Modules.save_load import index
from Script.UI.Panel import agriculture_production_panel as agriculture
from Script.UI.Panel import manage_assembly_line_panel as assembly
from Script.UI.Panel import manage_dormitory_panel as dormitory_panel
from Script.UI.Panel import recruit_panel, trade_setting_panel
from tests import kernel_data, npc_templates
from tests.fast.base import FastTestCase

WIDTH = 120
""" 面板绘制测试使用的界面宽度 """
STAFF = {1025: 71, 3: 71, 70: 121, 9: 161, 12: 31, 5: 0}
""" 测试干员编号到初始岗位的映射，含两名招聘专员、生产工人、种植员、舍管与无岗位干员 """
GONE = 999
""" 不存在于身份表的离任角色编号 """
PLAIN = 11
""" 用于交易与自动交易测试的普通资源编号 """
SLOT = "derived_rosters"
""" 版本 29 存档兼容测试使用的存档槽位名 """
BASEMENT_PANEL = "Script.UI.Panel.manage_basement_panel"
""" 面板只读测试中以替身模块替换的基建主面板模块名 """


def _back(return_list: list[str], *args: object) -> str:
    """
    断言按钮列表包含「返回」并直接返回「返回」，用于无交互退出面板循环。
    Keyword arguments:
    return_list -- list[str]，面板提供的可选按钮文本列表
    *args -- object，忽略的附加参数
    Return arguments:
    str -- 固定返回「返回」
    """
    if "返回" not in return_list:
        raise AssertionError(f"按钮里没有「返回」：{return_list}")
    return "返回"


class RosterCase(FastTestCase):
    """岗位名册、有效主负责人与旧存档兼容测试基类，初始化 0 号博士与 STAFF 中的六名干员。"""

    def setUp(self) -> None:
        """创建 0 号博士与 STAFF 中的六名在编干员，并写入各自的初始岗位。"""
        super().setUp()
        self.world.chara(0, "博士")
        for cid, job in STAFF.items():
            self.world.chara(cid, f"干员{cid}", adv=cid)
            kernel_data.put(chara_life.work_type.set, cid, job)


class DerivedRosterTest(RosterCase):
    """验证岗位名册与工人名单的实时派生、升序排序以及十三项人员与概览界面的零写入。"""

    def test_rosters_follow_crew_and_jobs(self) -> None:
        """验证换岗、外勤离舰与归队、访客离开、角色删除及增删在编名册后，名册、工人名单与在岗人数即时更新。"""
        self.enterContext(kernel_data.scratch())
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(production.workers("assembly"), [70])
        self.assertEqual(work.people_now(), 5)
        chara_life.work_type.set(5, 121)
        flags.set(70, field_commission=1)
        roster_lifecycle_service.chara_off_line(70)
        self.assertEqual(production.workers("assembly"), [5])
        roster_lifecycle_service.chara_on_line(70, game_time.now())
        self.assertEqual(production.workers("assembly"), [5, 70])
        visitor.arrive(1025, game_time.now())
        flags.set(1025, vistor=1)
        visitor_service.visitor_leave(1025)
        roster.discard(9)
        identity.discard(9)
        self.assertEqual(work.roster(71), (3,))
        self.assertEqual(production.workers("herb_garden"), [])
        self.assertEqual(work.people_now(), 4)
        roster.remove(5)
        self.assertEqual(production.workers("assembly"), [70])
        roster.add(5)
        self.assertEqual(production.workers("assembly"), [5, 70])

    def test_lists_ascend_by_id(self) -> None:
        """验证在编集合遍历逆序时，work.roster、work.rosters 键序及排班分组仍按编号升序排列。"""
        self.assertLess(
            list(roster.active()).index(1025), list(roster.active()).index(3)
        )
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(list(work.rosters()), [0, 31, 71, 121, 161])
        group = next(
            g
            for g in work_assignment_service.refresh_groups()
            if g.work_id == 71
        )
        self.assertEqual([m.chara_id for m in group.members], [3, 1025])

    def test_staff_screens_write_nothing(self) -> None:
        """验证存在离任主负责人时，打开基建概览、排班、舍管、贸易、招募、流水线与农业等界面均零写入。"""
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        stub = SimpleNamespace(change_npc_work_out=mock.MagicMock())
        self.enterContext(mock.patch.dict(sys.modules, {BASEMENT_PANEL: stub}))
        res_type = game_config.config_resouce[PLAIN].type
        with kernel_data.writing():
            recruit.open_lines([0])
            production.set_line("assembly", 0, main=GONE)
            production.set_line("herb_garden", 0, main=GONE)
            recruit.set_line(0, main=GONE)
            economy.set_main_trader(res_type, GONE)
            chara_life.work_type.set(5, economy.TRADER_WORK)
        overview = basement_overview_service
        screens: dict[str, Callable[[], object]] = {
            "base": lambda: [
                (overview.staff_text(d), overview.department_text(d))
                for d in overview.departments()
            ],
            "staffing": overview.staffing,
            "work": work_assignment_service.refresh_groups,
            "dormitory": lambda: dormitory_panel.Manage_Dormitory_Panel(
                WIDTH
            )._appoint_manager_for_layer(1),
            "traders": lambda: trade_setting_panel.manage_traders(WIDTH),
            "main trader": lambda: trade_setting_panel.assign_main_trader(
                res_type
            ),
            "auto trade": lambda: trade_setting_panel.auto_trade_setting(
                WIDTH, PLAIN
            ),
            "recruit": recruit_panel.Recruit_Panel(WIDTH).draw,
            "recruiters": recruit_panel.Recruit_Panel(
                WIDTH
            ).select_npc_position,
            "assembly": assembly.Manage_Assembly_Line_Panel(WIDTH).draw,
            "assembly staff": assembly.Manage_Assembly_Line_Panel(
                WIDTH
            ).select_npc_position,
            "agriculture": agriculture.Agriculture_Production_Panel(WIDTH).draw,
            "agriculture staff": agriculture.Agriculture_Production_Panel(
                WIDTH
            ).select_agri_position,
        }
        for name, open_screen in screens.items():
            with self.subTest(name), kernel_data.scratch() as w:
                before_writes = w.journal.pending_feed_count
                open_screen()
                self.assertEqual(w.journal.pending_feed_count, before_writes)


class EffectiveLeadTest(RosterCase):
    """验证在岗、删除与改岗主交易员在报价、交易员名册、自动交易设置与每日自动交易中的行为。"""

    def setUp(self) -> None:
        """配置 3 号与 1025 号为交易员，任命 1025 号为主交易员并开启普通资源的自动卖出与库存。"""
        super().setUp()
        self.texts: list[str] = []
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))
        self.enterContext(
            mock.patch.object(
                trade_setting_panel,
                "draw_text",
                lambda text, *a: self.texts.append(text),
            )
        )
        self.res_type = game_config.config_resouce[PLAIN].type
        sell = {"sell_on": True, "sell_stock": 0, "sell_price_percent": 1}
        with kernel_data.writing():
            for cid in (3, 1025):
                chara_life.work_type.set(cid, economy.TRADER_WORK)
            economy.set_main_trader(self.res_type, 1025)
            economy.set_auto_trade(PLAIN, {**economy.auto_trade(PLAIN), **sell})
            warehouse.set(PLAIN, 10)

    def check_vacant(self) -> None:
        """断言报价、交易员名册与自动交易设置均显示空缺，且每日自动交易不执行、库存保持不变。"""
        self.texts.clear()
        quote = resource_exchange_service.quote(PLAIN, 0)
        rows = dict(resource_exchange_service.roster().rows)
        trade_setting_panel.auto_trade_setting(WIDTH, PLAIN)
        self.assertEqual((quote.main_id, quote.main_name), (0, None))
        self.assertEqual(quote.sub_names, ("干员3",))
        self.assertEqual(rows[self.res_type], "空缺")
        self.assertIn("尚未任命主交易员", self.texts[0])
        self.assertEqual(trade_service.auto_trade_resources(), [])
        self.assertEqual(warehouse.amount(PLAIN), 10)

    def test_lead_on_duty_trades(self) -> None:
        """验证主交易员在岗时报价显示其姓名，且每日自动交易卖出全部普通资源库存。"""
        self.enterContext(kernel_data.scratch())
        quote = resource_exchange_service.quote(PLAIN, 0)
        self.assertEqual((quote.main_id, quote.main_name), (1025, "干员1025"))
        self.assertTrue(trade_service.auto_trade_resources())
        self.assertEqual(warehouse.amount(PLAIN), 0)

    def test_deleted_lead_is_vacant(self) -> None:
        """验证主交易员退出名册并从身份表删除后各贸易界面显示空缺，且自动交易停止。"""
        self.enterContext(kernel_data.scratch())
        roster.discard(1025)
        identity.discard(1025)
        self.check_vacant()

    def test_reassigned_lead_is_vacant(self) -> None:
        """验证主交易员改任其他岗位后各贸易界面显示空缺，且自动交易停止。"""
        self.enterContext(kernel_data.scratch())
        chara_life.work_type.set(1025, 131)
        self.check_vacant()


class LegacySaveTest(RosterCase):
    """验证版本 29 存档升至版本 30 丢弃名册、损坏存档被拒绝以及读档修复旧外交官。"""

    def setUp(self) -> None:
        """将存档目录切到临时目录并清空事件列表，初始化国家数据，模板表只留一个合成模板。"""
        super().setUp()
        self.enterContext(npc_templates.only(npc_templates.template()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))
        self.enterContext(mock.patch.object(core, "_events", []))
        with kernel_data.writing():
            country.fill()

    def write_v29(self, change: Callable[[dict[str, Any]], object]) -> None:
        """
        写出当前存档后将版本号写为 29，并应用自定义修改回调。
        Keyword arguments:
        change -- Callable[[dict[str, Any]], object]，对存档字典执行原地修改的回调
        """
        save_handle.establish_save(SLOT)
        path = index.file(SLOT, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["version"] = 29
        change(data)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_v29_save_derives_rosters(self) -> None:
        """验证读入含过期名册与工人列表的版本 29 存档后删去这些字段，名册与工人名单按角色岗位派生。"""
        stale = {"71": [1025, 3, 70], "121": [9], "31": [12]}

        def change(data: dict[str, Any]) -> None:
            data["data"]["base.work"] = stale
            data["data"][production.KEY] = {
                kind: {"lines": {"0": production.IDLE}, "workers": [12, 3]}
                for kind in production.KINDS
            }

        self.write_v29(change)
        save_handle.input_load_save(SLOT)
        self.assertNotIn("base.work", core.world().global_data())
        stored = cast(
            Mapping[str, Mapping[str, object]],
            core.world().global_data()[production.KEY],
        )
        self.assertEqual(
            {k: sorted(v) for k, v in stored.items()},
            {kind: ["lines"] for kind in production.KINDS},
        )
        self.assertEqual(work.roster(71), (3, 1025))
        self.assertEqual(production.workers("assembly"), [70])
        self.assertEqual(production.workers("herb_garden"), [9])
        self.assertEqual(production.workers("green_house"), [])

    def test_malformed_v29_save_is_refused(self) -> None:
        """验证 data 字段为列表或字符串的版本 29 存档读档抛出 SaveRefused，且内核状态保持原对象。"""
        cases: dict[str, Callable[[dict[str, Any]], object]] = {
            "data list": lambda d: d.update(data=[]),
            "data text": lambda d: d.update(data="base.work"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.write_v29(change)
                before = core.world().snapshot_with_index()
                with self.assertRaisesRegex(index.SaveRefused, SLOT):
                    save_handle.input_load_save(SLOT)
                self.assertEqual(core.world().snapshot_with_index(), before)

    def test_load_repairs_legacy_diplomats(self) -> None:
        """验证读档修复缺失驻外标记的 131 岗位角色：在外交名册者补回标记，其余转为 132，再读档无变化。"""
        posted, stale = 3, 1025
        abroad = max(game_config.config_birthplace)
        with kernel_data.writing():
            for cid in (posted, stale):
                chara_life.work_type.set(cid, 131)
            diplomacy.set_post(abroad, diplomat=posted)
        self.write_v29(lambda d: None)
        save_handle.input_load_save(SLOT)
        self.assertEqual(flags.get(posted, "in_diplomatic_visit"), abroad)
        self.assertEqual(chara_life.work_type(posted), 131)
        self.assertEqual(chara_life.work_type(stale), 132)
        repaired = core.world().snapshot_with_index()
        save_handle.establish_save(SLOT)
        save_handle.input_load_save(SLOT)
        self.assertEqual(core.world().global_data(), repaired.data)
