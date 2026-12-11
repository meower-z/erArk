"""
动力与睡眠结算的数值包测试
==========================
PowerSleepSummaryTest 验证 power_settle 与 sleep_settle 把结算报幕、动力日报、人力发电、理智成长、
自动存档小贴士与精液转化说明作为按文本宽度折行的数值包发出，且不发出剧情包。
"""

import functools
from collections.abc import Callable
from unittest import mock

from Script.Config import game_config
from Script.Core import num, save_handle
from Script.Kernel import core
from Script.Modules.domains import activity, h_meters, needs, player_ability
from Script.Modules.domains import power_supply
from Script.Modules.gameplay_resolution import achievement_service
from plugins import working_buffer as working
from Script.Protocol.narrative_payloads import SummaryPayload, Text
from Script.Settle import power_settle, sleep_settle
from tests.fast.base import FastTestCase

OPERATOR = 1
"""测试使用的干员角色编号（1）。"""
POWER = 12.34
"""人力发电测试中由模拟函数返回的电量值（12.34）。"""


def summary(text: str) -> SummaryPayload:
    """
    构造只含一段按文本宽度折行文本的数值载荷。
    Keyword arguments:
    text -- str，数值包文本
    Return arguments:
    SummaryPayload -- 预期的数值载荷
    """
    return SummaryPayload((Text(text, use_text_width=True),))


def power_day(**changes: object) -> dict[str, object]:
    """
    构造默认有余电的动力日结算数据字典，并用 changes 覆盖指定字段。
    Keyword arguments:
    changes -- object，按字段名覆盖默认日结算数据的关键字参数
    Return arguments:
    dict[str, object] -- 合并后的动力日结算数据字典
    """
    day: dict[str, object] = {
        "fuel_use": 10.0,
        "fuel_plan": 10.0,
        "fire_power": 100.0,
        "clean": (1, 2, 3),
        "clean_power": 50.5,
        "generated": 150.5,
        "consumed": 120.0,
        "short": False,
        "gap": 0.0,
        "drawn": 0.0,
        "storage": 80.0,
        "storage_max": 200,
        "remain_gap": 0.0,
        "shortage_ratio": 0.0,
        "discharged": 1.2,
        "discharge_rate": 0.01,
        "after_discharge": 78.8,
        "surplus": 30.5,
        "charged": 20.0,
        "overflow": 10.5,
    }
    day.update(changes)
    return day


POWER_REPORTS = (
    (
        power_day(),
        "\n○动力区结算\n"
        " - 火力发电：消耗燃料 10.0 单位，产出 100.0 单位电量\n"
        " - 清洁能源：水 1 风 2 太阳能 3 台，总产出 50.5 单位电量\n"
        " - 汇总：总发电 150.5 单位电量，总耗电 120.0 单位电量\n"
        " - 自放电：损失 1.2 单位电量 (1.00%)，储能剩余 78.8\n"
        " - 结余：过剩 30.5 单位电量，充入 20.0 单位电量，当前储能 80.0/200，溢出 10.5 单位电量\n",
    ),
    (
        power_day(
            fuel_use=4.0,
            fire_power=40.0,
            generated=90.0,
            consumed=150.0,
            short=True,
            gap=60.0,
            drawn=50.0,
            storage=0.0,
            remain_gap=10.0,
            shortage_ratio=0.25,
        ),
        "\n○动力区结算\n"
        " - 火力发电：燃料不足（计划 10.0，实际 4.0），按比例产出 40.0 单位电量\n"
        " - 清洁能源：水 1 风 2 太阳能 3 台，总产出 50.5 单位电量\n"
        " - 汇总：总发电 90.0 单位电量，总耗电 150.0 单位电量\n"
        " - 亏电：缺口 60.0 单位电量，已从蓄电池补充 50.0 单位电量，剩余储能 0.0/200\n"
        " - 警告：仍缺 10.0 单位电量，占需求 25.0%\n",
    ),
    (
        power_day(
            generated=90.0,
            consumed=120.0,
            short=True,
            gap=30.0,
            drawn=30.0,
            storage=50.0,
        ),
        "\n○动力区结算\n"
        " - 火力发电：消耗燃料 10.0 单位，产出 100.0 单位电量\n"
        " - 清洁能源：水 1 风 2 太阳能 3 台，总产出 50.5 单位电量\n"
        " - 汇总：总发电 90.0 单位电量，总耗电 120.0 单位电量\n"
        " - 亏电：缺口 30.0 单位电量，已从蓄电池补充 30.0 单位电量，剩余储能 50.0/200\n"
        " - 已完全由蓄电池弥补当日缺口\n",
    ),
)
"""三组 (日结算数据, 预期报告文本) 用例元组，分别对应有结余、燃料不足且仍缺电与蓄电池补足缺口。"""


class PowerSleepSummaryTest(FastTestCase):
    """验证 power_settle 与 sleep_settle 把结算说明作为数值包发出的单元测试。"""

    def setUp(self) -> None:
        """创建玩家与测试干员、打开工作集，并模拟成就结算函数与存档函数 save_handle.establish_save。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(OPERATOR, "测试干员")
        self.enterContext(working.based_on(core.state()))
        for name in ("get_achievement_judge_by_value", "settle_and_notify"):
            self.enterContext(mock.patch.object(achievement_service, name))
        self.save = self.enterContext(
            mock.patch.object(save_handle, "establish_save")
        )

    def expect(self, run: Callable[[], object], texts: list[str]) -> None:
        """
        清空叙事记录后执行 run，断言按序收到 texts 对应的数值包，且没有剧情包。
        Keyword arguments:
        run -- Callable[[], object]，触发结算说明的无参可调用对象
        texts -- list[str]，预期按顺序收到的数值包文本
        Return arguments:
        None -- 无返回值
        """
        for log in (self.world.summaries, self.world.stories):
            log.clear()
        run()
        self.assertEqual(self.world.summaries, [summary(t) for t in texts])
        self.assertEqual(self.world.stories, [])

    def test_power_report_with_settled_text(self) -> None:
        """验证三组日结算数据下 settle_power_system 不发出任何包，只返回缺口比例与动力结算文本。"""
        returned: list[object] = []
        for day, text in POWER_REPORTS:
            with (
                self.subTest(text=text.splitlines()[-1]),
                mock.patch.object(power_supply, "settle_day", return_value=day),
            ):
                self.expect(
                    lambda: returned.append(power_settle.settle_power_system()),
                    [],
                )
                self.assertEqual(returned.pop(), (day["shortage_ratio"], text))

    def test_human_power_summary_by_climax(self) -> None:
        """验证 store_power_by_human_power 按绝顶分支发出电量数值包，并在 draw_flag 为 False 时静默。"""
        tail = "性爱发电装置产生了 12.3 单位电量\n"
        self.enterContext(
            mock.patch.object(power_supply, "human_power", return_value=POWER)
        )
        for degree, cid, head in (
            (1, 0, "\n在博士射精的同时，"),
            (4, OPERATOR, "\n在测试干员绝顶的同时，"),
            (5, OPERATOR, "\n在测试干员2重绝顶的同时，"),
            (7, 0, "\n在博士4重绝顶的同时，"),
        ):
            with self.subTest(degree=degree, cid=cid):
                self.expect(
                    functools.partial(
                        power_settle.store_power_by_human_power, degree, cid
                    ),
                    [head + tail],
                )
        with self.subTest(draw_flag=False):
            self.expect(
                lambda: power_settle.store_power_by_human_power(
                    1, 0, draw_flag=False
                ),
                [],
            )

    def test_sleep_intro_carries_sanity_growth(self) -> None:
        """验证 update_sleep 只发一个数值包：理智消耗 49 时仅含入睡报幕，消耗 520 时报幕后接上限成长 10 点。"""
        intro = "\n博士入睡，开始结算各种数据\n"
        growth = "\n在刻苦的锻炼下，博士理智最大值成长了10点\n"
        for cost, text, sanity_max in (
            (49, intro, 1000),
            (520, intro + growth, 1010),
        ):
            with self.subTest(cost=cost):
                player_ability.set(
                    0, today_sanity_point_cost=num.from_int(cost)
                )
                needs.set(0, sanity_max=1000)
                self.expect(sleep_settle.update_sleep, [text])
                self.assertEqual(needs.of(0)["sanity_max"], sanity_max)

    def test_autosave_tip_before_saving(self) -> None:
        """验证 update_save 发出含最小编号小贴士且不等待的自动存档提示，并以 "auto" 调用一次存档函数。"""
        tip_id = min(game_config.config_tip_data)
        tip = game_config.config_tip_data[tip_id].info
        self.enterContext(
            mock.patch.object(
                sleep_settle.random, "choice", return_value=tip_id
            )
        )
        self.expect(
            sleep_settle.update_save,
            [
                "\n全部结算完毕，开始自动保存\n"
                f"\n请博士在保存时阅读今日的小贴士：\n\n  {tip}\n\n\n"
            ],
        )
        self.save.assert_called_once_with("auto")

    def test_sanity_growth_text(self) -> None:
        """验证 sanity_point_grow 在理智消耗为 49 时返回空串，在消耗为 520 时上限增 10 并返回成长说明，两者都不发包。"""
        for cost, text, sanity_max in (
            (49, "", 1000),
            (520, "\n在刻苦的锻炼下，博士理智最大值成长了10点\n", 1010),
        ):
            with self.subTest(cost=cost):
                player_ability.set(
                    0, today_sanity_point_cost=num.from_int(cost)
                )
                needs.set(0, sanity_max=1000)
                self.assertEqual(sleep_settle.sanity_point_grow(), text)
                self.assertEqual(self.world.summaries, [])
                self.assertEqual(needs.of(0)["sanity_max"], sanity_max)

    def test_semen_conversion_summary(self) -> None:
        """验证 refresh_temp_semen_max 在睡眠 300 分钟时静默，在 480 分钟时按是否达上限发出精液转化数值包。"""
        line = "\n在充足的睡眠下，今日未消耗的 100ml 精液转化为了 50ml 次日额外精液"
        for extra, duration, notices in (
            (0, 300, []),
            (0, 480, [line + "\n"]),
            (
                380,
                480,
                [line + "，额外精液量已达上限，并获得了为期一天的[浓厚精液]\n"],
            ),
        ):
            with self.subTest(extra=extra, duration=duration):
                h_meters.set(
                    0, semen=num.from_int(100), semen_max=100, extra_semen=extra
                )
                activity.update_behavior(0, duration=duration)
                self.expect(sleep_settle.refresh_temp_semen_max, notices)
