# -*- coding: UTF-8 -*-
"""
连续数值从不为浮点
==================
测试读入用户存档 99（不入库，装在 save/99 时才跑，没装时报跳过），然后推进内核 3 个游戏小时。玩家每次选行动时，
处于 H 状态选 H 内等待五分钟，其余时候选日常等待五分钟。H 中被撞见时，玩家按屏幕上的结束 H 按钮。每一步之后，
每个角色的每个连续数值（Num：体力、气力、理智、射精欲、精液、疲劳、尿意、饥饿、困倦、醉酒、各状态值、
身体各部位的当前精液量、累计吸收精液量、精液流通的剩余量、乳汁量、
当日理智消耗）都是 int 或分母小于 2**64 的 Fraction。

结算效果（Settle/default.py、Second_effect.py、item_effect.py 里登记的行为效果与二段行为效果）逐个结算一次：
开新游戏，博士与同一处的一名干员互为交互对象，两人的每个连续数值先设为 n + 1/3
（生成临时外勤委托会追加写入 data/csv/Commission.csv，换成不做事的替身）。
结算之后两人的连续数值仍都是 int 或分母有界的 Fraction，
也没有效果因为 Fraction 抛错（只收整数的地方收到了 Fraction）。
"""

import importlib
from collections.abc import Iterator
import os
from unittest import mock

from tests import kernel_data
from tests.chara_activity import aim
from tests.kernel_project import activity
from tests.slow.base import SlowTestCase
from tests.kernel_project import identity

EFFECT_MODULES = frozenset(
    {
        "Script.Settle.default",
        "Script.Settle.Second_effect",
        "Script.Settle.item_effect",
    }
)
""" 要逐个结算的效果所在的模块 """

USER_SAVE_ID = "99"
""" 用户存档的存档id（不入库，装在 save/99） """
MINUTES = 180
""" 推进的游戏分钟数 """
END_H = "尴尬地结束H"
""" H 中被撞见时按的结束 H 按钮文字 """
H_METERS = ("eja", "semen")
""" h.meters 里的连续数值 """
CONTINUOUS_NEEDS = frozenset(
    {
        "hit",
        "mana",
        "sanity",
        "tired",
        "urine",
        "milk",
        "sleep",
        "drunk",
    }
)
""" body.needs 里的 8 个连续定点数键 """


def num_fields(
    character: "identity.Identity",
) -> Iterator[tuple[str, object]]:
    """
    列出一个角色的全部连续数值，含 GameState 里的生理需求（body.needs）、H 数值与污浊
    Keyword arguments:
    character -- 角色身份（identity.Identity）
    Return arguments:
    Iterator[tuple[str, object]] -- (数值路径, 值)
    """
    from Script.Modules.domains import status

    dirty_mod = importlib.import_module("Script.Modules.domains.dirty")
    h_meters = importlib.import_module("Script.Modules.domains.h_meters")
    hunger = importlib.import_module("Script.Modules.domains.hunger")
    needs = importlib.import_module("Script.Modules.domains.needs")
    meters = h_meters.of(character.cid)
    for name in H_METERS:
        yield f"h_meters.{name}", meters[name]
    for stat, value in needs.of(character.cid).items():
        yield f"needs.{stat}", value
    yield "hunger.level", hunger.get(character.cid)
    for status_id, value in status.of(character.cid).items():
        yield f"status_data[{status_id}]", value
    dirty = dirty_mod.view(character.cid)
    for part, slot in dirty.body_semen.items():
        yield f"dirty.body_semen[{part}][1]", slot[1]
    yield "dirty.absorbed_total_semen", dirty.absorbed_total_semen
    for i, flow in enumerate(dirty.semen_flow):
        for j, target in enumerate(flow.get("targets", [])):
            yield (
                f"dirty.semen_flow[{i}].targets[{j}].remaining_volume",
                target["remaining_volume"],
            )
    yield "pl_ability.today_sanity_point_cost", (
        kernel_data.domain("player_ability").get(
            character.cid, "today_sanity_point_cost"
        )
    )


def set_thirds(character: "identity.Identity") -> None:
    """
    把一个角色的每个连续数值与生理需求设为一个整数加 1/3 定点数零头（整数取当前显示值，不小于 1）
    Keyword arguments:
    character -- 角色身份（identity.Identity）
    Return arguments:
    无
    """
    from Script.Core import num
    from Script.Modules.domains import status

    third = num.from_ratio(1, 3)
    dirty_mod = importlib.import_module("Script.Modules.domains.dirty")
    h_meters = importlib.import_module("Script.Modules.domains.h_meters")
    meters = h_meters.of(character.cid)
    h_meters.set(
        character.cid,
        **{
            name: num.Num(num.from_int(max(num.whole(meters[name]), 1)) + third)
            for name in H_METERS
        },
    )
    for status_id, value in status.of(character.cid).items():
        kernel_data.put(
            status.set,
            character.cid,
            status_id,
            num.Num(num.from_int(max(num.whole(value), 1)) + third),
        )
    with dirty_mod.editing(character.cid) as d:
        for slot in d.body_semen.values():
            slot[1] = num.Num(num.from_int(max(num.whole(slot[1]), 1)) + third)
    hunger = importlib.import_module("Script.Modules.domains.hunger")
    needs = importlib.import_module("Script.Modules.domains.needs")
    stats = needs.of(character.cid)
    needs.set(
        character.cid,
        **{
            k: (
                num.Num(num.from_int(max(num.whole(v), 1)) + third)
                if k in CONTINUOUS_NEEDS
                else max(int(v), 1)
            )
            for k, v in stats.items()
        },
    )
    hunger.set(
        character.cid,
        num.Num(
            num.from_int(max(num.whole(hunger.get(character.cid)), 1)) + third
        ),
    )


def wrong(value: object) -> bool:
    """
    值不是纯 int（排除了 bool、float、Fraction）
    Keyword arguments:
    value -- 数值
    Return arguments:
    bool -- 不合规则时为 True
    """
    return type(value) is not int


class NumNoFloatTest(SlowTestCase):
    """存档 99 推进 3 个小时，每一步之后连续数值都是 int 或分母有界的 Fraction"""

    time_limit = 600

    def test_three_hours_from_save_99(self) -> None:
        """读档后玩家一直等待：每一步之后没有浮点、没有分母过大的连续数值"""
        from Script.UI.Moudle import view

        constant = importlib.import_module("Script.Core.constant")
        constant_promise = importlib.import_module(
            "Script.Core.constant_promise"
        )
        flow_handle = importlib.import_module("Script.Core.flow_handle")
        handle_premise = importlib.import_module("Script.Design.handle_premise")
        save_handle = importlib.import_module("Script.Core.save_handle")
        core = importlib.import_module("Script.Kernel.core")
        load_order = importlib.import_module("Script.Modules.load_order")
        plugins = importlib.import_module("Script.Modules.plugins")
        player_pick = importlib.import_module(
            "Script.Modules.tk_ui.player_pick"
        )
        handle_instruct = importlib.import_module(
            "Script.System.Instruct_System.handle_instruct"
        )

        if not os.path.isdir(os.path.join("save", USER_SAVE_ID)):
            self.skipTest("用户存档 99 没装在 save/99")
        save_handle.input_load_save(USER_SAVE_ID)
        view.now_panel_id = constant.Panel.IN_SCENE
        plugins.SESSION.enter_session(
            load_order.LOAD_ORDER, plugins.PluginSelection()
        )

        def wait() -> None:
            """处于 H 状态时执行 H 内等待五分钟，其余时候执行日常等待五分钟"""
            in_h = handle_premise.handle_premise(
                constant_promise.Premise.IS_H, 0
            )
            handle_instruct.handle_instruct(
                constant.Instruct.WAIT_5_MIN_IN_H
                if in_h
                else constant.Instruct.WAIT
            )

        player = self.world.player
        real_order_deal = flow_handle.order_deal

        def order_deal(
            flag: str = "order",
            print_order: bool = True,
            donot_return_null_str: bool = True,
        ) -> str | None:
            """
            本测试对 flow_handle.order_deal 的替身：未安排输入、
            donot_return_null_str 为真且屏幕上有结束 H 按钮时先安排按下该按钮，再转调原函数
            Keyword arguments:
            flag -- 输入模式，原样传给原函数（str）
            print_order -- 是否回显输入，原样传给原函数（bool）
            donot_return_null_str -- 是否不接受空串，原样传给原函数（bool）
            Return arguments:
            str | None -- 原函数的返回值
            """
            shown = [text for text, _ in player.buttons]
            if (
                not player.planned
                and donot_return_null_str
                and any(END_H in text for text in shown)
            ):
                player.press(END_H)
            return real_order_deal(flag, print_order, donot_return_null_str)

        self.enterContext(
            mock.patch.object(flow_handle, "order_deal", order_deal)
        )

        found: dict[tuple[int, str], str] = {}
        start = core.world().clock
        steps = 0
        with mock.patch.object(player_pick, "chooser", wait):
            while core.world().clock < start + MINUTES:
                core.step()
                steps += 1
                for cid, character in identity.table().items():
                    for path, value in num_fields(character):
                        if wrong(value) and (cid, path) not in found:
                            found[cid, path] = (
                                f"{type(value).__name__} {value!r:.40} "
                                f"at minute {core.world().clock - start}"
                            )
        self.assertGreater(steps, MINUTES // 5)
        self.assertEqual(
            [f"{cid} {path}: {what}" for (cid, path), what in found.items()],
            [],
        )

    def test_every_settle_effect_keeps_fractions(self) -> None:
        """两人的连续数值带 1/3 零头时，每个结算效果结算之后都没有浮点"""
        constant = importlib.import_module("Script.Core.constant")
        game_type = importlib.import_module("Script.Core.game_type")
        game_time = importlib.import_module("Script.Design.game_time")
        field_commission_function = importlib.import_module(
            "Script.System.Field_Commission_System.field_commission_function"
        )

        player = identity.of(0)
        operator_id = min(
            cid for cid in kernel_data.domain("roster").active() if cid != 0
        )
        operator = identity.of(operator_id)
        kernel_data.put(
            activity.set_position, operator_id, list(activity.position(0))
        )
        aim(0, operator_id)
        aim(operator_id, 0)
        effects = [
            (f"{kind}{effect_id}", effect, second)
            for kind, table, second in (
                ("effect ", constant.settle_behavior_effect_data, False),
                ("second ", constant.settle_second_behavior_effect_data, True),
            )
            for effect_id, effect in sorted(
                table.items(), key=lambda kv: str(kv[0])
            )
            if (wrapped := getattr(effect, "__wrapped__", None)) is not None
            and wrapped.__module__ in EFFECT_MODULES
        ]
        self.assertGreater(len(effects), 100)
        found: dict[tuple[str, int, str], str] = {}
        raised: dict[str, str] = {}
        no_csv_write = mock.patch.object(
            field_commission_function, "create_temp_commission"
        )
        no_csv_write.start()
        self.addCleanup(no_csv_write.stop)
        self.enterContext(kernel_data.scratch())
        for name, effect, second in effects:
            set_thirds(player)
            set_thirds(operator)
            change = game_type.CharacterStatusChange()
            try:
                if second:
                    effect(0, change)
                else:
                    effect(0, 10, change, game_time.now())
            except Exception as error:
                raised[name] = f"{type(error).__name__}: {error}"
            for cid in (0, operator_id):
                fields = num_fields(identity.of(cid))
                for path, value in fields:
                    if wrong(value):
                        found[name, cid, path] = f"{type(value).__name__}"
        self.assertEqual(
            [
                f"{name} {cid} {path}: {what}"
                for (name, cid, path), what in found.items()
            ],
            [],
        )
        self.assertEqual(
            [
                f"{name} {what}"
                for name, what in raised.items()
                if "Fraction" in what
            ],
            [],
        )
