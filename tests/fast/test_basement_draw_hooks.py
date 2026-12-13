"""
基地结算叙事包的测试
====================
BasementPacketTest 验证 basement 把贸易、母乳与精液转化（含爆仓）、公务与动力日报、粉红凭证作为数值包发出，
把待办事项作为纯提示剧情包发出，片段保留原有样式与折行设置。
"""

from unittest import mock

from Script.Config import normal_config
from Script.Core import get_text
from Script.Design import basement
from Script.Kernel import contract, core
from Script.Modules.domains import fridge, power_supply, tallies, warehouse
from Script.Modules.domains import facility, official
from Script.Modules.gameplay_resolution import agriculture_service
from Script.Modules.gameplay_resolution import assembly_service
from Script.Modules.gameplay_resolution import daily_base_service
from Script.Modules.gameplay_resolution import prison_service, trade_service
from Script.Modules.gameplay_resolution import visitor_service
from tests import kernel_data
from Script.Protocol.narrative_payloads import StoryPayload, SummaryPayload
from Script.Protocol.narrative_payloads import Text
from Script.Settle import power_settle
from Script.System.Cooking_System import cooking
from Script.System.Medical_System import medical_service
from tests.fast.base import FastTestCase

TODO_SETTING = 5
"""normal_config.system_setting.draw_setting 中待办事项提示的开关索引（5）。"""
NEW_DAY_STEPS = (
    (basement, "update_work_people"),
    (basement, "settle_office_work"),
    (basement, "settle_semen"),
    (basement, "settle_milk"),
    (basement, "settle_pink_certificate"),
    (medical_service, "settle_medical_department"),
    (agriculture_service, "settle_agriculture_line"),
    (assembly_service, "settle_assembly_line"),
    (visitor_service, "settle_visitor_arrivals_and_departures"),
    (facility, "refill_aromatherapy"),
    (daily_base_service, "settle_health_check"),
    (cooking, "restock_canteen"),
    (cooking, "restock_restaurants"),
    (prison_service, "settle_prisoners"),
)
"""
测试贸易结算数值包时打桩跳过的 (模块, 属性名) 配对元组，
使 update_base_resouce_newday 仅执行贸易部结算分支。
"""

_ = get_text._


def summary(text: str, use_text_width: bool = True) -> SummaryPayload:
    """
    构造只含一段默认样式文本的数值载荷。
    Keyword arguments:
    text -- str，数值包文本
    use_text_width -- bool，是否按配置文本宽度折行，默认为 True
    Return arguments:
    SummaryPayload -- 预期的数值载荷
    """
    return SummaryPayload((Text(text, use_text_width=use_text_width),))


class BasementPacketTest(FastTestCase):
    """Script/Design/basement.py 各结算说明的数值包与待办纯提示剧情包测试。"""

    def setUp(self) -> None:
        """创建玩家角色并打开内核工作集。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(kernel_data.scratch())

    def assert_packets(
        self,
        summaries: list[SummaryPayload],
        stories: list[StoryPayload] | None = None,
    ) -> None:
        """
        断言已发出的数值包与剧情包分别与预期一致，然后清空记录。
        Keyword arguments:
        summaries -- list[SummaryPayload]，按顺序预期的数值包
        stories -- list[StoryPayload] | None，按顺序预期的剧情包，None 表示没有
        Return arguments:
        None -- 无返回值
        """
        self.assertEqual(self.world.summaries, summaries)
        self.assertEqual(self.world.stories, stories or [])
        self.world.summaries.clear()
        self.world.stories.clear()

    def test_trade_summary_keeps_default_width(self) -> None:
        """
        打桩其余每日结算步骤后，贸易波动返回空列表时 update_base_resouce_newday 不发包。
        贸易波动返回两条记录时，函数发出一个不按文本宽度折行的贸易部结算数值包。
        """
        for module, attr in NEW_DAY_STEPS:
            self.enterContext(mock.patch.object(module, attr))
        trade = self.enterContext(
            mock.patch.object(trade_service, "daily_supply_demand_fluctuation")
        )
        trade.return_value = []
        basement.update_base_resouce_newday(contract.WriteHandle(core.world()))
        self.assert_packets([])
        trade.return_value = ["  · 甲", "  · 乙"]
        basement.update_base_resouce_newday(contract.WriteHandle(core.world()))
        self.assert_packets(
            [
                summary(
                    "\n" + _("○贸易部结算：\n") + "  · 甲\n  · 乙\n",
                    use_text_width=False,
                )
            ]
        )

    def test_milk_summary(self) -> None:
        """
        冰箱存入 30ml 母乳时，settle_milk 发出一个只含转化说明的数值包。
        再存入等同仓库容量的母乳时，settle_milk 将鲜母乳库存截断至上限，
        并把转化说明与爆仓说明合成一个数值包发出。
        """
        capacity = warehouse.capacity()
        fridge.add(fridge.MILK, 0, 30)
        basement.settle_milk()
        convert = _("\n今日共有{0}ml母乳未使用，已全部转化为【鲜母乳】\n")
        self.assert_packets([summary(convert.format(30))])
        fridge.add(fridge.MILK, 0, capacity)
        basement.settle_milk()
        self.assertEqual(warehouse.amount(31), capacity)
        self.assert_packets(
            [
                summary(
                    convert.format(capacity)
                    + _(
                        "\n由于仓库容量不足，【鲜母乳】已达上限数量{0}\n"
                    ).format(capacity)
                )
            ]
        )

    def test_semen_summary(self) -> None:
        """
        当日精液计数为 40ml 时，settle_semen 发出一个只含转化说明的数值包。
        矿石病药材库存已达上限后再结算 40ml 时，settle_semen 将该库存截断至上限，
        并把转化说明与爆仓说明合成一个数值包发出。
        """
        capacity = warehouse.capacity()
        convert = _("\n今日共射出{0}ml精液，已全部转化为【矿石病药材】\n")
        tallies.set(tallies.SEMEN, 40)
        basement.settle_semen()
        self.assert_packets([summary(convert.format(40))])
        warehouse.set(12, capacity)
        tallies.set(tallies.SEMEN, 40)
        basement.settle_semen()
        self.assertEqual(warehouse.amount(12), capacity)
        self.assert_packets(
            [
                summary(
                    convert.format(40)
                    + _(
                        "\n由于仓库容量不足，【矿石病药材】已达上限数量{0}\n"
                    ).format(capacity)
                )
            ]
        )

    def test_office_work_summary_carries_power_report(self) -> None:
        """
        打桩动力结算返回 (0.0, 动力日报) 且待处理公务量为 10**6 时，
        settle_office_work 把动力日报与公务效率说明合成一个数值包发出，正文包含 1000000.0 与 50%。
        """
        power_text = "\n○动力区结算\n - 汇总\n"
        self.enterContext(
            mock.patch.object(
                power_settle,
                "settle_power_system",
                return_value=(0.0, power_text),
            )
        )
        official.set_office_work(10**6)
        basement.settle_office_work()
        self.assert_packets(
            [
                summary(
                    power_text
                    + _("\n今日剩余待处理公务量为{0:.1f}，").format(10**6)
                    + _("且各区块设施运行基本正常，")
                    + _("因此今日罗德岛的各设施的总效率为{0}%\n").format(50)
                )
            ]
        )

    def test_pink_certificate_summary(self) -> None:
        """
        总好感度为 250 且陷落凭证分别为 0 与 30 时，
        settle_pink_certificate 发出一个数值包，且仅在陷落凭证为 30 时附带陷落行。
        """
        head = _("\n今日全角色总好感度上升为：{0}，折合为 {1} 粉红凭证\n")
        for fallen, tail in (
            (0, ""),
            (30, _("本周全陷落角色提供的粉红凭证为：{0}\n").format(30)),
        ):
            with self.subTest(fallen=fallen):
                tallies.set(tallies.FAVORABILITY, 250)
                tallies.set(tallies.FALLEN, fallen)
                basement.settle_pink_certificate()
                self.assert_packets([summary(head.format(250, 2) + tail)])

    def test_todo_notice(self) -> None:
        """
        打桩供电为 0.0、耗电为 10.0 且其余待办项为空时，待办开关为 0 则 draw_todo 不发包。
        待办开关设为 1 时，draw_todo 发出一个 gold_enrod 样式、按文本宽度折行的供电不足纯提示剧情包。
        """
        for name, value in (
            ("power_generation", 0.0),
            ("power_consumption", 10.0),
        ):
            self.enterContext(
                mock.patch.object(power_supply, name, return_value=value)
            )
        for service, name in (
            (assembly_service, "settle_assembly_line"),
            (agriculture_service, "settle_agriculture_line"),
        ):
            self.enterContext(
                mock.patch.object(service, name, return_value=(False, ""))
            )
        self.enterContext(
            mock.patch.object(
                visitor_service, "get_today_departing_visitors", return_value=[]
            )
        )
        setting = normal_config.system_setting.draw_setting
        self.enterContext(mock.patch.dict(setting, {TODO_SETTING: 0}))
        basement.draw_todo()
        self.assert_packets([])
        setting[TODO_SETTING] = 1
        basement.draw_todo()
        todo = "\n" + _("  当前供电不足，可能影响基地正常运转\n")
        self.assert_packets(
            [],
            [
                StoryPayload(
                    notice=(
                        Text(todo, style="gold_enrod", use_text_width=True),
                    )
                )
            ],
        )
