# -*- coding: UTF-8 -*-
"""
离舰与离队场景的主负责人契约测试
================================
- 派驻外勤后刷新岗位，四类主负责人均留任且自检无告警。
- 被装袋、逃跑、外交驻外与外勤委托四类可返舰离舰后刷新岗位，主负责人均留任且自检无告警。
- 主负责人外勤离舰后不计主加成，归队后无需重新任命即恢复原效率、槽位与自检状态。
- 访客离舰或禁用导致永久离队时自检先告警，刷新岗位后释放其槽位并消除告警。
- 主负责人从名册与身份表清除后，流水线效率显示空缺，招募结算停线且无待确认干员，刷新后释放槽位。
- 招募主专员禁用后，面板候选数预览、策略特征后缀与满进度招募结算一致视为空缺并停线。
- 暂离主交易员槽位为文本编号时，ISLAND-15 报出问题，刷新岗位后清零并消除告警。
"""

import dataclasses
from unittest import mock

from Script.Config import game_config
from Script.Core import get_text
from Script.Design import basement, game_time
from Script.Kernel import core
from Script.Modules.domains import chara_life, economy, flags, identity
from Script.Modules.domains import location, production, recruit, roster
from Script.Modules.domains import facility, npc_template, visitor
from Script.Modules.gameplay_resolution import agriculture_service
from Script.Modules.gameplay_resolution import assembly_service, recruit_service
from Script.Modules.gameplay_resolution import roster_lifecycle_service
from Script.Modules.gameplay_resolution import system_setting_service
from Script.Modules.gameplay_resolution import trade_service, visitor_service
from Script.Modules.gameplay_resolution import working
from Script.Test.Static_Check.check_registry import get_all_checks
from Script.UI.Panel import recruit_panel
from tests import chara_abilities as ca
from tests import kernel_data
from tests.fast.base import FastTestCase

ASSEMBLY_LEAD = 1
""" 流水线主负责人的角色id """
HERB_LEAD = 2
""" 药田主负责人的角色id """
RECRUIT_LEAD = 3
""" 招募线主专员的角色id """
TRADE_LEAD = 4
""" 主交易员的角色id """
ASSEMBLY_HAND = 5
""" 未任主负责人的流水线工人角色id """
STAFF = {
    ASSEMBLY_LEAD: (121, 48),
    HERB_LEAD: (161, 47),
    RECRUIT_LEAD: (71, 40),
    TRADE_LEAD: (111, 40),
    ASSEMBLY_HAND: (121, 48),
}
""" 各测试角色id到（岗位id, 对应能力id）的映射 """
LEAD_CHECKS = ("ISLAND-15", "ROSTER-23")
""" 本测试关注的两项主负责人静态自检编号 """


class OffshipLeadTest(FastTestCase):
    """验证可返舰离舰、永久离队与角色清除场景下各类主负责人的留任、效率、结算与自检契约"""

    def setUp(self) -> None:
        """放入博士并开启缓冲区，建出五名带岗位与能力的测试干员，刷新岗位后任命四类主负责人。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        for cid, (job, skill) in STAFF.items():
            self.world.chara(cid, f"干员{cid}")
            kernel_data.put(chara_life.work_type.set, cid, job)
            ca.ability(cid)[skill] = 5
        basement.update_work_people()
        recruit.open_lines([0])
        recruit.set_line(0, strategy=1)
        production.appoint("assembly", 0, ASSEMBLY_LEAD)
        production.appoint("herb_garden", 0, HERB_LEAD)
        recruit.appoint(0, RECRUIT_LEAD)
        self.trade_type = trade_service.get_trade_resource_types()[-1]
        economy.set_main_trader(self.trade_type, TRADE_LEAD)

    def mains(self) -> tuple[int, int, int, int]:
        """
        读取流水线、药田、招募线与贸易主负责人当前的槽位角色id
        Return arguments:
        tuple -- 依次为流水线、药田、招募线与测试资源类型的主负责人id
        """
        return (
            production.lines("assembly")[0]["main"],
            production.lines("herb_garden")[0]["main"],
            recruit.lines()[0]["main"],
            economy.main_trader(self.trade_type),
        )

    def flagged(self) -> list[str]:
        """
        运行 LEAD_CHECKS 中的静态自检并返回报出问题的检查编号列表
        Return arguments:
        list -- 存在失败记录的检查编号列表
        """
        checks = get_all_checks()
        return [cid for cid in LEAD_CHECKS if checks[cid][1]()]

    def rates(self) -> tuple[float, float, float]:
        """
        计算 0 号流水线、0 号药田与 0 号招募线当前的效率数值
        Return arguments:
        tuple -- 依次为流水线、药田与招募线的效率数值
        """
        return (
            assembly_service.calculate_assembly_line_efficiency(0)[1],
            agriculture_service.calculate_agriculture_line_efficiency(0, 0)[1],
            recruit_service.calculate_recruit_line_efficiency(0)[1],
        )

    def candidate(self) -> int:
        """
        创建一名不在编的可招募测试角色，并断言其位于可招募名单中
        Return arguments:
        int -- 新建可招募角色的编号
        """
        free = min(
            cid
            for cid, tem in npc_template.table().items()
            if cid not in STAFF and tem.Mother_id == 0 and tem.AdvNpc < 9000
        )
        self.world.chara(free, "候选")
        roster.discard(free)
        self.assertIn(
            free, recruit_service.find_recruitable_npc(), "前提：有可招募角色"
        )
        return free

    def preview(self) -> tuple[int, str]:
        """
        拦截招募面板 0 号线绘制文本，读取显示的候选人数与策略 4 文案
        Return arguments:
        tuple -- (面板显示的剩余可招募干员数, 0 号线策略 4 的选项文案)
        """
        shown: list[str] = []
        with mock.patch.object(
            recruit_panel,
            "draw_text",
            lambda text, style="": shown.append(text),
        ):
            recruit_panel.Recruit_Panel(120).draw_line(
                0, recruit.lines()[0], recruit_service.find_recruitable_npc()
            )
        label = get_text._("    当前策略剩余可招募干员数：")
        options = {o.cid: o.text for o in recruit_service.strategy_options(0)}
        return int(shown[shown.index(label) + 1]), options[4]

    def leave(self, cid: int, **flag: int) -> None:
        """
        为指定角色设置离舰标记并调用 chara_off_line 使其下线
        Keyword arguments:
        cid -- 角色id
        flag -- 写入 flags 的离舰标记键值对
        """
        flags.set(cid, **flag)
        roster_lifecycle_service.chara_off_line(cid)

    def test_dispatched_leads_keep_posts(self) -> None:
        """四类主负责人均带 field_commission 下线并刷新岗位后，各槽位保持原任命且两项自检均无告警"""
        posts = self.mains()
        for cid in (ASSEMBLY_LEAD, HERB_LEAD, RECRUIT_LEAD, TRADE_LEAD):
            self.leave(cid, field_commission=1)
        basement.update_work_people()
        self.assertEqual(self.mains(), posts)
        self.assertEqual(self.flagged(), [])

    def test_every_returnable_absence_keeps_posts(self) -> None:
        """四类主负责人分别以装袋、逃跑、外交驻外与外勤下线并刷新岗位后，各槽位留任且自检无告警"""
        posts = self.mains()
        here = (0, location.country())
        abroad = next(c for c in game_config.config_birthplace if c not in here)
        self.leave(ASSEMBLY_LEAD, be_bagged=1)
        self.leave(HERB_LEAD, escaping=1)
        self.leave(RECRUIT_LEAD, in_diplomatic_visit=abroad)
        self.leave(TRADE_LEAD, field_commission=1)
        basement.update_work_people()
        self.assertEqual(self.mains(), posts)
        self.assertEqual(self.flagged(), [])

    def test_absent_leads_resume_on_return(self) -> None:
        """三类主负责人派驻外勤刷新后各线效率均低于原值，归队上线后效率、槽位与自检立即恢复原状"""
        posts = self.mains()
        before = self.rates()
        for cid in (ASSEMBLY_LEAD, HERB_LEAD, RECRUIT_LEAD):
            self.leave(cid, field_commission=1)
        basement.update_work_people()
        away = self.rates()
        for was, now in zip(before, away, strict=True):
            self.assertLess(now, was)
        for cid in (ASSEMBLY_LEAD, HERB_LEAD, RECRUIT_LEAD):
            roster_lifecycle_service.chara_on_line(cid, game_time.now())
        self.assertEqual(self.rates(), before)
        self.assertEqual(self.mains(), posts)
        self.assertEqual(self.flagged(), [])

    def test_departed_leads_are_released(self) -> None:
        """访客离舰与禁用离队后两项自检均告警，刷新岗位后离队主负责人清零、留守药田主留任且告警消除"""
        for cid in (ASSEMBLY_LEAD, TRADE_LEAD):
            visitor.arrive(cid, game_time.now())
            flags.set(cid, vistor=1)
        visitor_service.visitor_leave(ASSEMBLY_LEAD)
        system_setting_service.toggle_ban(RECRUIT_LEAD)
        visitor_service.visitor_leave(TRADE_LEAD)
        self.assertEqual(self.flagged(), list(LEAD_CHECKS))
        basement.update_work_people()
        self.assertEqual(self.mains(), (0, HERB_LEAD, 0, 0))
        self.assertEqual(self.flagged(), [])

    def test_deleted_leads_never_crash(self) -> None:
        """
        三名主负责人从名册与身份表清除后，流水线效率含空缺，满进度策略 4 招募线停为策略 11 且无待确认。
        刷新岗位后三处槽位清零、药田主留任，且两项自检均无告警。
        """
        self.candidate()
        recruit.set_line(0, strategy=4, progress=100)
        for cid in (ASSEMBLY_LEAD, RECRUIT_LEAD, TRADE_LEAD):
            roster.discard(cid)
            identity.discard(cid)
        vacant = assembly_service.calculate_assembly_line_efficiency(0)
        self.assertIn("空缺", vacant[0])
        recruit_service.update_recruit()
        self.assertEqual(recruit.lines()[0]["strategy"], 11)
        self.assertEqual(recruit.pending(), set())
        basement.update_work_people()
        self.assertEqual(self.mains(), (0, HERB_LEAD, 0, 0))
        self.assertEqual(self.flagged(), [])

    def test_banned_lead_preview_matches_settlement(self) -> None:
        """
        招募主专员在岗时，策略 4 预览显示 1 名同职业候选且文案含特征后缀。
        禁用主专员后，预览候选数为 0 且策略文案不含特征后缀，满进度结算停为策略 11 且无待确认。
        """
        free = self.candidate()
        job = identity.of(RECRUIT_LEAD).profession
        identity.put(dataclasses.replace(identity.of(free), profession=job))
        facility.set_level(7, 5)
        recruit.set_line(0, strategy=4)
        count, named = self.preview()
        self.assertEqual(count, 1, "前提：在岗主专员按职业找到候选")
        system_setting_service.toggle_ban(RECRUIT_LEAD)
        count, vacant = self.preview()
        self.assertEqual(count, 0)
        self.assertNotEqual(vacant, named)
        self.assertTrue(named.startswith(vacant))
        recruit.set_line(0, progress=100)
        recruit_service.update_recruit()
        self.assertEqual(recruit.lines()[0]["strategy"], 11)
        self.assertEqual(recruit.pending(), set())

    def test_text_lead_id_is_gone(self) -> None:
        """外勤主交易员槽位写入字符串编号后，ISLAND-15 报出异常，刷新岗位后清零并消除告警"""
        self.leave(TRADE_LEAD, field_commission=1)
        working.put(None, economy.TRADERS, {self.trade_type: str(TRADE_LEAD)})
        self.assertEqual(self.flagged(), ["ISLAND-15"])
        basement.update_work_people()
        self.assertEqual(economy.main_trader(self.trade_type), 0)
        self.assertEqual(self.flagged(), [])
