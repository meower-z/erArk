"""
数值变化事件协议、适配器、回调与外交周结算测试
==============================================
- 协议校验（DeltaProtocolTest）：覆盖 DeltaEntry 的字段校验。
- 回调转发（DeltaHookTest）：验证 emit_delta 的空登记、参数转发与 Tk 回调发布数值包。
- 结算对照（SettlementParityTest）：验证两个外交周结算按外交结算提示格式发布数值包并附带变化项。
- 导入边界（DeltaBoundaryTest）：验证 delta_events.py 只导入标准库。
"""

import ast
import itertools
import math
import os
import random
import sys
from collections.abc import Callable
from unittest import mock

from Script.Config import game_config
from Script.Core import get_text, io_init
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, country, diplomacy, location
from Script.Modules.domains import medical
from Script.Modules.gameplay_resolution import diplomacy_service, ui_hooks
from Script.Modules.gameplay_resolution import working
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    BackendEvent,
    ScriptedUiPort,
    TextOp,
    default_first_option,
)
from Script.Protocol.delta_events import DeltaEntry
from tests.fast.base import FastTestCase
from tests.world import ROOT

ENTRY = DeltaEntry("甲", "声望", 1)
""" 测试共用的默认数值变化项。 """
DIPLOMAT = 1
""" 测试用外交官角色编号。 """
COLUMBIA = 4
""" 哥伦比亚的出生地编号，其主势力 41 含附属势力。 """
KAZDEL = 6
""" 卡兹戴尔的出生地编号。 """
LATERAN = 7
""" 拉特兰的出生地编号，该国家不参与感染率结算。 """
DURIN = 19
""" 杜林的出生地编号，该地区不在大地图中。 """
SKILL = 3
""" 测试外交官的能力 40 等级。 """
JUDGE = "diplomacy_service.judge_diplomatic_policy"
""" 外交方针结算的事件来源标识。 """
SETTLE = "diplomacy_service.settle_all_country_infection_rate"
""" 感染率周结算的事件来源标识。 """

type Delta = tuple[tuple[DeltaEntry, ...], str, str | None, bool]
""" 一次 emit_delta 收到的变化项、来源、摘要文本与宽度开关。 """


def build(
    make: Callable[..., object], *args: object, **kwargs: object
) -> object:
    """以任意位置与关键字参数调用 make，供测试传入非法字段类型。"""
    return make(*args, **kwargs)


def reputation_notice(total: float) -> str:
    """按声望总变化拼出外交方针结算的提示文本。"""
    return "\n" + get_text._("本周全势力声望变化：{0}\n").format(
        round(total, 2)
    )


def infection_report(average: str, now_change: float) -> str:
    """按平均总变化文本与所在国变化拼出感染率统计报告文本。"""
    return (
        "\n"
        + get_text._("○源石病感染率统计报告：")
        + get_text._("本周各国源石病感染率平均总变化：")
        + average
        + get_text._("当前罗德岛所在国家为{0}，本周感染率变化：{1}%\n").format(
            game_config.config_birthplace[location.country()].name,
            round(now_change, 2),
        )
    )


class PacketCase(FastTestCase):
    """记录端口收到的后端事件并提供数值变化记录回调的测试基类。"""

    def setUp(self) -> None:
        """配置把每个后端事件追加到 self.events 的测试端口，并初始化变化记录列表。"""
        super().setUp()
        self.events: list[BackendEvent] = []
        io_init.configure(
            ScriptedUiPort(default_first_option(), listener=self.events.append)
        )
        self.deltas: list[Delta] = []

    def record(
        self,
        entries: tuple[DeltaEntry, ...],
        *,
        source: str,
        summary_text: str | None,
        use_text_width: bool,
        **facts: object,
    ) -> None:
        """记录一次数值变化回调收到的变化项、来源、摘要文本与宽度开关，忽略 facts。"""
        self.deltas.append((entries, source, summary_text, use_text_width))

    def published(self) -> list[tuple[str, str]]:
        """刷出缓冲后按序返回每个后端事件的类名与其中 TextOp 文本的拼接。"""
        io_init.flush()
        return [
            (
                type(event).__name__,
                "".join(
                    op.text
                    for op in getattr(event, "ops", ())
                    if isinstance(op, TextOp)
                ),
            )
            for event in self.events
        ]


class DeltaProtocolTest(FastTestCase):
    """DeltaEntry 的字段校验测试。"""

    def test_entry_accepts_delta_values(self) -> None:
        """验证 DeltaEntry 的三个数值字段接受整数、浮点数、字符串与 None。"""
        for good in (0, -3, 1.5, "上升", None):
            with self.subTest(good=good):
                entry = DeltaEntry("甲", "声望", good, good, good, "%")
                self.assertEqual(
                    (entry.delta, entry.before, entry.after),
                    (good, good, good),
                )

    def test_entry_rejects_bad_values(self) -> None:
        """验证 DeltaEntry 的三个数值字段拒绝布尔、NaN、正负无穷与其他类型。"""
        bads = (True, False, math.nan, math.inf, -math.inf, [1], b"1")
        for name, bad in itertools.product(("delta", "before", "after"), bads):
            fields: dict[str, object] = {"delta": 1, name: bad}
            with (
                self.subTest(name=name, bad=bad),
                self.assertRaises(ValueError),
            ):
                build(DeltaEntry, "甲", "声望", **fields)

    def test_entry_rejects_blank_labels_and_bad_unit(self) -> None:
        """验证 DeltaEntry 拒绝空串、全空白或非字符串标签与非字符串单位。"""
        for bad in ("", " ", "\n", None, 1):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    build(DeltaEntry, bad, "声望", 1)
                with self.assertRaises(ValueError):
                    build(DeltaEntry, "甲", bad, 1)
        for bad in (None, 1):
            with self.subTest(unit=bad), self.assertRaises(ValueError):
                build(DeltaEntry, "甲", "声望", 1, unit=bad)


class DeltaHookTest(PacketCase):
    """ui_hooks.emit_delta 的登记、转发与 Tk 回调发布数值包测试。"""

    def test_hook_reaches_only_registered_callbacks(self) -> None:
        """验证未登记回调时 emit_delta 不发事件，登记后转发显式与默认参数。验证 on_delta 返回原回调。"""
        self.enterContext(mock.patch.object(ui_hooks, "_deltas", []))
        entries = (ENTRY, DeltaEntry("乙", "感染率", 0.5, unit="%"))
        ui_hooks.emit_delta(entries, source="t", summary_text="x")
        self.assertEqual(self.published(), [])
        record = self.record
        self.assertIs(ui_hooks.on_delta(record), record)
        ui_hooks.emit_delta(
            entries,
            source="s",
            summary_text="t",
            use_text_width=True,
        )
        ui_hooks.emit_delta(entries, source="d")
        self.assertEqual(
            self.deltas,
            [(entries, "s", "t", True), (entries, "d", None, False)],
        )
        self.assertEqual(self.published(), [])

    def test_tk_callback_publishes_summary(self) -> None:
        """验证经已登记的 Tk 回调，emit_delta 把摘要文本发布为一个数值包。"""
        self.assertIn(narrative_callbacks.publish_delta, ui_hooks._deltas)
        text = "\n本周变化：1\n"
        for use_text_width in (False, True):
            with self.subTest(use_text_width=use_text_width):
                self.events.clear()
                ui_hooks.emit_delta(
                    (ENTRY,),
                    source="t",
                    summary_text=text,
                    use_text_width=use_text_width,
                )
                self.assertEqual(self.published(), [("SummaryPacket", text)])


class SettlementParityTest(PacketCase):
    """两个外交周结算经真实回调链发布数值包并发出变化项的测试。"""

    def setUp(self) -> None:
        """创建玩家与外交官、打开工作集、补齐国家数据，并在已登记的数值变化回调旁追加记录回调。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(DIPLOMAT, "外交官")
        self.enterContext(working.based_on(core.state()))
        country.fill()
        self.enterContext(
            mock.patch.object(
                ui_hooks, "_deltas", [*ui_hooks._deltas, self.record]
            )
        )

    def assert_emitted(
        self, text: str, entries: tuple[DeltaEntry, ...], source: str
    ) -> None:
        """
        断言端口恰好收到一个文本为 text 的数值包。同时断言回调收到相同文本、来源与变化项。
        断言通过后清空事件与变化记录。
        """
        self.assertEqual(self.published(), [("SummaryPacket", text)])
        self.assertEqual(self.deltas, [(entries, source, text, True)])
        self.events.clear()
        self.deltas.clear()

    def judge(self, uniform: float) -> float:
        """
        以方针 2 派遣外交官并固定随机数后执行外交方针结算。
        按方针 2 的公式计算并返回声望总变化。
        """
        nation = COLUMBIA * 10 + 1
        subs = game_config.config_nation_data_of_country_subordinate[nation]
        adjust = game_config.config_ability_lv_adjust[SKILL].adjust_value
        abilities.ability(DIPLOMAT)[40] = SKILL
        diplomacy.set_post(COLUMBIA, diplomat=DIPLOMAT, policy=2)
        with mock.patch.object(random, "uniform", return_value=uniform):
            diplomacy_service.judge_diplomatic_policy()
        delta = 0.1 * adjust * (uniform / 10)
        return delta + delta * 0.5 * len(subs)

    def reputation(self, total: float) -> tuple[DeltaEntry, ...]:
        """返回外交方针结算应发出的声望变化项元组。"""
        label, field = get_text._("全势力"), get_text._("声望")
        return (DeltaEntry(label, field, round(total, 2)),)

    def infection(
        self,
        average: float | None,
        before: float | None,
        after: float | None,
    ) -> tuple[DeltaEntry, ...]:
        """按平均变化与所在国前后值构造感染率周结算的两条变化项元组。"""
        field = get_text._("源石病感染率")
        name = game_config.config_birthplace[location.country()].name
        moved = None if before is None or after is None else after - before
        return (
            DeltaEntry(get_text._("各国平均"), field, average, unit="%"),
            DeltaEntry(
                name,
                field,
                0.0 if moved is None else round(moved, 2) + 0.0,
                before=before,
                after=after,
                unit="%",
            ),
        )

    def settle(self, treatment: int) -> tuple[float, float]:
        """设定每周治疗加权量后执行感染率周结算，返回所在国结算前后的感染率。"""
        with medical.editing() as m:
            m.weekly_weighted_treatment = treatment
        before = country.infection_rate(location.country())
        diplomacy_service.settle_all_country_infection_rate()
        return before, country.infection_rate(location.country())

    def next_week(self, treatment: int) -> tuple[float, float, float]:
        """先以治疗量 0 结算并清空记录，再以 treatment 结算，返回所在国前后感染率与平均变化。"""
        self.settle(0)
        self.events.clear()
        self.deltas.clear()
        last = country.last_week_rate()
        before, after = self.settle(treatment)
        counted = [
            cid
            for cid, data in game_config.config_birthplace.items()
            if data.inmap and cid != LATERAN
        ]
        average = (country.last_week_rate() - last) / len(counted)
        return before, after, average

    def move_to(self, cid: int) -> None:
        """将罗德岛立即移动到指定国家。"""
        location.set_move(cid, game_time.now())
        location.arrive()
        self.assertEqual(location.country(), cid)

    def test_judge_without_posts_reports_int_zero(self) -> None:
        """验证无外交官时绘制声望变化为 0 的提示文本，且变化项数值为整数 0。"""
        diplomacy_service.judge_diplomatic_policy()
        self.assertIs(type(self.deltas[0][0][0].delta), int)
        self.assert_emitted(reputation_notice(0), self.reputation(0), JUDGE)

    def test_judge_factor_sign_sets_delta_sign(self) -> None:
        """验证随机因子为正或负时按外交方针结算格式绘制提示文本，并发出与随机因子同号的声望变化项。"""
        for uniform in (7, -3):
            with self.subTest(uniform=uniform):
                total = self.judge(uniform)
                self.assertGreater(round(total, 2) * uniform, 0)
                self.assert_emitted(
                    reputation_notice(total), self.reputation(total), JUDGE
                )

    def test_settle_first_week_reports_no_data(self) -> None:
        """验证首周无上周总和时绘制暂无数据报告，平均变化量为 None 且所在国带前后值。"""
        self.assertEqual(country.last_week_rate(), -1.0)
        before = country.infection_rate(location.START)
        change = (before // 10 + 1) * 0.4
        rates = self.settle(100)
        text = infection_report(get_text._("暂无数据\n"), change)
        self.assert_emitted(text, self.infection(None, *rates), SETTLE)

    def test_settle_later_week_signed_average(self) -> None:
        """验证存在上周总和时，治疗量 0 与 1000 下结算分别发出正负平均变化报告与变化项。"""
        for treatment, rate in ((0, 0.5), (1000, -0.5)):
            with self.subTest(treatment=treatment):
                before, after, average = self.next_week(treatment)
                change = (before // 10 + 1) * rate
                self.assertGreater(average * rate, 0)
                text = infection_report(f"{round(average, 2)}%\n", change)
                entries = self.infection(round(average, 2), before, after)
                self.assert_emitted(text, entries, SETTLE)

    def test_settle_zero_average_reports_no_data(self) -> None:
        """验证存在上周总和且平均变化为 0 时，报告绘制暂无数据而平均变化量为 0.0。"""
        before, after, average = self.next_week(500)
        self.assertEqual(average, 0.0)
        self.assertEqual(before, after)
        text = infection_report(get_text._("暂无数据\n"), 0.0)
        entries = self.infection(0.0, before, after)
        self.assert_emitted(text, entries, SETTLE)

    def test_clamped_rate_delta_matches_stored_rates(self) -> None:
        """验证卡兹戴尔感染率被截断至 99.99 时，报告记未截断变化而所在国变化项取存盘差值。"""
        self.move_to(KAZDEL)
        country.set_infection_rate(KAZDEL, 99.5)
        self.assertEqual(self.settle(0), (99.5, 99.99))
        text = infection_report(get_text._("暂无数据\n"), 5.0)
        self.assert_emitted(text, self.infection(None, 99.5, 99.99), SETTLE)

    def test_unsettled_country_has_no_before_after(self) -> None:
        """验证罗德岛位于拉特兰或大地图外杜林时，所在国变化项数值为 0.0 且 before 与 after 为 None。"""
        for cid in (LATERAN, DURIN):
            with self.subTest(cid=cid):
                self.move_to(cid)
                country.set_last_week_rate(-1.0)
                self.settle(0)
                text = infection_report(get_text._("暂无数据\n"), 0.0)
                entries = self.infection(None, None, None)
                self.assert_emitted(text, entries, SETTLE)


class DeltaBoundaryTest(FastTestCase):
    """数值变化项协议模块的导入边界测试。"""

    def test_imports_only_stdlib(self) -> None:
        """验证 delta_events.py 只导入标准库。"""
        path = os.path.join(ROOT, "Script", "Protocol", "delta_events.py")
        with open(path, encoding="utf-8") as source:
            tree = ast.parse(source.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add("." * node.level + (node.module or ""))
        self.assertEqual(
            {
                name
                for name in names
                if name.split(".")[0] not in sys.stdlib_module_names
            },
            set(),
        )
