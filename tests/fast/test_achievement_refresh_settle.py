"""
成就全量刷新与结算入口测试
========================
- NoticeCase：提供玩家初始化、工作集上下文与金色 WaitDraw 提示收集的测试基类。
- RefreshAllTest：覆盖 refresh_all 计数补全、不降计数、按表序单次返回及面板按钮绘制。
- VehicleBuyTest：覆盖载具首次购买、重复购买及资金不足时的载具成就结算。
- GameStartTest：在子进程中验证新游戏初始化解锁周目成就 1 并发出不暂停的成就提示。
- UiFreeRefreshTest：验证无界面子进程调用载具结算与全量刷新时不加载界面模块。
"""

import json
import os
import subprocess
import sys
from typing import cast
from unittest import mock

from Script.Core import get_text
from Script.Kernel import core
from Script.Modules.domains import achievement, commission, inventory
from Script.Modules.domains import warehouse
from Script.Modules.gameplay_resolution import achievement_service as svc
from Script.Modules.gameplay_resolution import working
from Script.UI.Moudle import draw
from Script.UI.Panel import achievement_panel, manage_vehicle_panel
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free
from tests.world import ROOT

_ = get_text._
""" 本地化翻译函数。 """
CAR = 1
""" 测试用载具配置编号（1）。 """
CHILD_RUN = """
from Script.Core import get_text
from Script.Modules.domains import achievement, commission, identity
from Script.Modules.domains import inventory, warehouse
from Script.Modules.gameplay_resolution import achievement_service
from tests import chara_abilities, kernel_data
from tests.world import start_time
kernel_data.reset_clock(start_time(), {})
kernel_data.put(identity.put, identity.Identity(0, name="p"))
chara_abilities.zero_tables(0)
with kernel_data.writing():
    warehouse.start({})
    inventory.set_item(0, 7, 1)
    commission.mark(3, 1)
    commission.add_vehicle(1, owned=1)
    payload["car"] = achievement_service.settle_by_type(get_text._("载具"))
    payload["refresh"] = achievement_service.refresh_all()
    payload["again"] = achievement_service.refresh_all()
payload["bought"] = achievement.get("buy_item_count_list")
payload["field"] = achievement.get("field_commission_count")
"""
""" 在无界面子进程中执行载具成就结算与两次全量刷新的脚本源码。 """
START_RUN = """
import json, sys
from tests.world import MinimalWorld
world = MinimalWorld.load()
from Script.Config import game_config
from Script.Modules.domains import achievement, playthrough
from Script.Modules.gameplay_resolution import achievement_service
from Script.Modules.gameplay_resolution import new_game_service
from tests import kernel_data
world.chara(0, "博士")
with kernel_data.writing():
    playthrough.set_game_round(1)
    new_game_service.first_bonus_and_setting_updata()
    new_game_service.game_start()
    done = [achievement.done(1), achievement.done(2)]
unlocked = {achievement_service.unlocked_text(cid) for cid in game_config.config_achievement}
shown = [[t, t in world.wait_texts] for t in world.notice_texts if t in unlocked]
out = {"done": done, "gold": shown}
out["want"] = [[achievement_service.unlocked_text(1), False]]
sys.__stdout__.write(json.dumps(out, ensure_ascii=True) + "\\n")
"""
""" 在子进程中加载测试世界并执行第 1 周目新游戏初始化的脚本源码。 """


class NoticeCase(FastTestCase):
    """初始化玩家、工作集并捕获金色 WaitDraw 提示的测试基类。"""

    def setUp(self) -> None:
        """创建玩家角色、打开工作集上下文并打桩 WaitDraw.draw。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        self.waited = self.enterContext(
            mock.patch.object(draw.WaitDraw, "draw", autospec=True)
        )

    def notices(self) -> list[str]:
        """返回 WaitDraw.draw 收到的全部 gold_enrod 样式提示文本列表。"""
        return [
            now.text
            for (now,), _kwargs in self.waited.call_args_list
            if now.style == "gold_enrod"
        ]


class RefreshAllTest(NoticeCase):
    """成就全量刷新服务（refresh_all）与面板刷新按钮的单元测试。"""

    def test_refresh_records_items_and_raises_commission_count(self) -> None:
        """验证 refresh_all 补全已拥有道具购买记录、抬升外勤计数并解锁成就 211 与 301。"""
        inventory.set_item(0, 7, 1)
        achievement.put("buy_item_count_list", [5])
        achievement.put("field_commission_count", 1)
        commission.mark(3, 1)
        commission.mark(4, 1)
        new_ids = svc.refresh_all()
        self.assertEqual(achievement.get("buy_item_count_list"), [5, 7])
        self.assertEqual(achievement.get("field_commission_count"), 2)
        self.assertIn(211, new_ids)
        self.assertIn(301, new_ids)
        self.assertTrue(achievement.done(211) and achievement.done(301))

    def test_refresh_never_lowers_commission_count(self) -> None:
        """验证已完成外勤数低于既有 field_commission_count 时 refresh_all 不降低计数。"""
        achievement.put("field_commission_count", 5)
        commission.mark(3, 1)
        svc.refresh_all()
        self.assertEqual(achievement.get("field_commission_count"), 5)

    def test_refresh_returns_new_ids_in_table_order_once(self) -> None:
        """验证 refresh_all 按表序包含 201、211、311 且无重复，再次调用返回空列表。"""
        warehouse.set(1, 10000)
        commission.add_vehicle(CAR, owned=1)
        achievement.put("buy_item_count_list", [5])
        new_ids = svc.refresh_all()
        picked = [cid for cid in new_ids if cid in (201, 211, 311)]
        self.assertEqual(picked, [201, 211, 311])
        self.assertEqual(len(new_ids), len(set(new_ids)))
        self.assertTrue(all(achievement.done(cid) for cid in new_ids))
        self.assertEqual(svc.refresh_all(), [])

    def test_refresh_button_draws_each_new_notice(self) -> None:
        """验证面板 update_achievement 为每个新达成成就各绘制一条对应的金色提示。"""
        before = {cid for cid in range(2000) if achievement.done(cid)}
        achievement.put("buy_item_count_list", [5])
        achievement_panel.Achievement_Panel(120).update_achievement()
        new_ids = [
            cid
            for cid in range(2000)
            if achievement.done(cid) and cid not in before
        ]
        self.assertIn(211, new_ids)
        self.assertEqual(
            self.notices(), [svc.unlocked_text(i) for i in new_ids]
        )


class VehicleBuyTest(NoticeCase):
    """载具管理面板购买载具（buy_vehicle）时成就结算的单元测试。"""

    def setUp(self) -> None:
        """补齐基地载具表并初始化 Manage_Vehicle_Panel 测试实例。"""
        super().setUp()
        commission.fill_vehicles()
        self.panel = manage_vehicle_panel.Manage_Vehicle_Panel(120)

    def test_first_buy_unlocks_vehicle_achievement(self) -> None:
        """验证首次购买载具解锁成就 311 并绘制一条金色提示，再次购买不重复提示。"""
        warehouse.set(1, 10**7)
        self.panel.buy_vehicle(CAR)
        self.assertEqual(commission.vehicles()[CAR], (1, 0))
        self.assertTrue(achievement.done(311))
        self.assertEqual(self.notices(), [svc.unlocked_text(311)])
        self.panel.buy_vehicle(CAR)
        self.assertEqual(self.notices(), [svc.unlocked_text(311)])

    def test_failed_buy_still_settles_owned_vehicles(self) -> None:
        """验证资金不足但已持有载具时，购买失败仍结算并解锁成就 311。"""
        commission.add_vehicle(CAR, owned=1)
        self.panel.buy_vehicle(CAR)
        self.assertEqual(commission.vehicles()[CAR], (1, 0))
        self.assertTrue(achievement.done(311))
        self.assertEqual(self.notices(), [svc.unlocked_text(311)])

    def test_failed_buy_without_vehicles_unlocks_nothing(self) -> None:
        """验证资金不足且未持有载具时，购买失败不解锁成就 311 且不绘制提示。"""
        self.panel.buy_vehicle(CAR)
        self.assertFalse(achievement.done(311))
        self.assertEqual(self.notices(), [])


class GameStartTest(FastTestCase):
    """新游戏初始化入口（new_game_service.game_start）周目成就结算的单元测试。"""

    def test_game_start_unlocks_round_achievement(self) -> None:
        """验证子进程执行第 1 周目 game_start 解锁成就 1、不解锁成就 2，并发出不暂停的成就 1 提示。"""
        child = subprocess.run(
            [sys.executable, "-c", START_RUN],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ROOT},
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=300,
        )
        out = json.loads(child.stdout.splitlines()[-1])
        self.assertEqual(out["done"], [True, False])
        self.assertEqual(out["gold"], out["want"])


class UiFreeRefreshTest(FastTestCase):
    """成就服务全量刷新与载具结算的无界面子进程隔离测试。"""

    def test_refresh_and_settle_run_without_ui(self) -> None:
        """验证无界面子进程结算载具成就 311 并执行两次 refresh_all，期间零界面模块加载。"""
        run = run_ui_free(CHILD_RUN, boot=True)
        self.assertEqual((run.loaded, run.attempted), ([], []))
        self.assertEqual(run.payload["car"], [311])
        refresh = cast(list[int], run.payload["refresh"])
        self.assertEqual(
            [i for i in (211, 301, 311) if i in refresh], [211, 301]
        )
        self.assertEqual(run.payload["again"], [])
        self.assertEqual(run.payload["bought"], [7])
        self.assertEqual(run.payload["field"], 1)
