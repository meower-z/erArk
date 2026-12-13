# -*- coding: UTF-8 -*-
"""
新游戏存进当前版本，再读再存
============================
开新游戏（SlowTestCase.setUp），存档目录换成临时目录。
- 等待 60 分钟。在动力系统管理面板里把一个区块的供电策略调高一档，再加一台 L1 蓄电池。
  在基建面板里把访客区升到 2 级，再存进新存档。save.json 里有 Fraction 的标签、base.power、
  base.facility_level、base.food_shelves 与 base.tallies。
  读回这个存档，内核状态的 JSON 与存档前相同。
- 存档之后接着玩 60 分钟，与读回存档后接着玩 60 分钟（随机数同样重设）比较。内核状态、花名册顺序、
  全部角色的生理需求、开始的行动序列与随机数状态都相同。
- 读回后再存一次，save.json（除 head 外）与上一次相同。再读一次，内核状态与存档前相同。
- save.json 截断，以及旧槽位的文件 "2" 截断或换成另一次存档的标记时，读档抛 SaveRefused，错误里有存档id。
"""

import hashlib
import importlib
import json
import random
import tempfile
from typing import TYPE_CHECKING, Any
from unittest import mock

from tests.slow.base import SlowTestCase
from tests.kernel_project import identity

if TYPE_CHECKING:
    from Script.Kernel import core

SLOT = "v1"
""" 测试写的存档id """
SEED = 20261120
""" 接着玩之前重设的随机种子 """
STATS = ("tired", "urine", "milk")
""" 生理需求的各项 """


def game(name: str) -> Any:
    """
    游戏启动之后再导入游戏模块
    Keyword arguments:
    name -- 模块名
    Return arguments:
    Any -- 模块
    """
    return importlib.import_module(name)


class SaveV1Test(SlowTestCase):
    """新游戏的存、读与接着玩"""

    time_limit = 900

    def setUp(self) -> None:
        """开新游戏（SlowTestCase.setUp），存档目录换成临时目录，记下内核开始的每个行动"""
        super().setUp()
        index = game("Script.Modules.save_load.index")
        kernel = game("Script.Kernel.core")
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", self.folder))
        self.started: list[tuple[int, str, str]] = []
        saved = kernel._bodies["kernel.StartAction"]

        def spy(act: "core.Action") -> "core.Effects":
            self.started.append((kernel.world().clock, act.who, act.action_id))
            return saved(act)

        self._start_spy = spy
        kernel._bodies["kernel.StartAction"] = spy
        self.addCleanup(kernel._bodies.__setitem__, "kernel.StartAction", saved)

    def load(self, save_id: str) -> None:
        """
        读档，回到场景面板，载入插件
        Keyword arguments:
        save_id -- 存档id
        """
        from Script.UI.Moudle import view

        constant = game("Script.Core.constant")
        save_handle = game("Script.Core.save_handle")
        kernel = game("Script.Kernel.core")
        load_order = game("Script.Modules.load_order")
        save_handle.input_load_save(save_id)
        view.now_panel_id = constant.Panel.IN_SCENE
        kernel.load(load_order.LOAD_ORDER)
        kernel._bodies["kernel.StartAction"] = self._start_spy

    def wait(self, minutes: int) -> None:
        """
        玩家每次选行动都等待，内核推进 minutes 分钟
        Keyword arguments:
        minutes -- 分钟数
        """
        constant = game("Script.Core.constant")
        kernel = game("Script.Kernel.core")
        player_pick = game("Script.Modules.tk_ui.player_pick")
        handle_instruct = game("Script.System.Instruct_System.handle_instruct")

        def wait() -> None:
            handle_instruct.handle_instruct(constant.Instruct.WAIT)

        start = kernel.world().clock
        with mock.patch.object(player_pick, "chooser", wait):
            while kernel.world().clock < start + minutes:
                kernel.step()

    def state_json(self) -> str:
        """
        内核此刻的状态经 kernel_state.encode 换成排好键的 JSON
        Return arguments:
        str -- JSON 文本
        """
        kernel = game("Script.Kernel.core")
        kernel_state = game("Script.Modules.save_load.kernel_state")
        return json.dumps(kernel_state.encode(kernel.world()), sort_keys=True)

    def digest(self) -> tuple[object, ...]:
        """
        接着玩之后比较的五项：内核状态的 JSON、花名册顺序、全部角色的生理需求、开始的行动序列、随机数状态的 sha256
        Return arguments:
        tuple -- 各项
        """
        kernel = game("Script.Kernel.core")
        hunger = game("Script.Modules.domains.hunger")
        needs = game("Script.Modules.domains.needs")
        stats = repr(
            [
                (
                    cid,
                    [needs.of(cid)[k] for k in STATS] + [hunger.get(cid)],
                )
                for cid in sorted(identity.table())
            ]
        )
        rng = hashlib.sha256(repr(random.getstate()).encode()).hexdigest()
        return (
            self.state_json(),
            kernel.world().character_keys(),
            stats,
            tuple(self.started),
            rng,
        )

    def test_save_load_and_continue(self) -> None:
        """存进新存档后读回与存档前相同，存档后接着玩与读回后接着玩相同，再存再读不变"""
        from Script.UI.Moudle import view

        constant = game("Script.Core.constant")
        save_handle = game("Script.Core.save_handle")
        world = game("tests.world")
        index = game("Script.Modules.save_load.index")
        power = game("Script.Modules.domains.power")
        economy = game("Script.Modules.domains.economy")
        self.wait(60)
        strategies = power.strategies()
        view.now_panel_id = constant.Panel.MANAGE_POWER_SYSTEM
        self.world.player.press(
            "供电策略调整", "[+]", "返回", "蓄电池管理", "[+]", "返回", "返回"
        )
        world.act(constant.panel_data[view.now_panel_id])
        self.world.player.check_done()
        self.assertNotEqual(power.strategies(), strategies, "面板里改了策略")
        self.assertEqual(power.plant()["batteries"], (1, 0, 0), "加了蓄电池")
        facility = game("Script.Modules.domains.facility")
        view.now_panel_id = constant.Panel.BUILDING
        self.world.player.press("访客区", "【升级】", "返回")
        world.act(constant.panel_data[view.now_panel_id])
        self.world.player.check_done()
        self.assertEqual(facility.level(13), 2, "访客区升到 2 级")
        before_save = self.state_json()
        save_handle.establish_save(SLOT)
        path = index.file(SLOT, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            first_file = json.load(f)
        self.assertGreaterEqual(first_file["version"], 36)
        self.assertNotIn(
            '"$frac"',
            json.dumps(first_file),
            "v36 定点数存档不含 Fraction 标签",
        )
        self.assertIn(power.PLANT, first_file["data"], "文件 2 里有动力设施")
        self.assertIn(facility.LEVEL, first_file["data"], "文件 2 里有设施等级")
        self.assertIn(economy.SHELVES, first_file["data"], "文件 2 里有货架")
        tallies = game("Script.Modules.domains.tallies")
        self.assertIn(tallies.KEY, first_file["data"], "文件 2 里有每日计数")

        random.seed(SEED)
        self.started.clear()
        self.wait(60)
        played = self.digest()
        self.assertGreater(
            len(self.started), 12, "接着玩的 60 分钟里开始了行动"
        )

        self.load(SLOT)
        self.assertTrue(
            self.state_json() == before_save, "读回的内核状态与存档前相同"
        )
        random.seed(SEED)
        self.started.clear()
        self.wait(60)
        replayed = self.digest()
        same = [a == b for a, b in zip(played, replayed, strict=True)]
        self.assertEqual(
            same, [True] * 5, "（内核状态，花名册，生理需求，行动序列，随机数）"
        )

        self.load(SLOT)
        save_handle.establish_save(SLOT)
        with open(path, encoding="utf-8") as f:
            second_file = json.load(f)
        for data in (first_file, second_file):
            data.pop("head")
        self.assertTrue(second_file == first_file, "再存一次，文件 2 不变")
        self.load(SLOT)
        self.assertTrue(self.state_json() == before_save)

    def test_broken_slots_are_refused(self) -> None:
        """
        save.json 截断、旧槽位文件 "2" 截断或标记不符时，读档均抛 SaveRefused 且消息含槽位名
        """
        save_handle = game("Script.Core.save_handle")
        index = game("Script.Modules.save_load.index")
        kernel_state = game("Script.Modules.save_load.kernel_state")
        legacy_save = game("tests.legacy_save")
        save_handle.establish_save(SLOT)
        path = index.file(SLOT, index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(text[: len(text) // 2])
        with self.assertRaisesRegex(index.SaveRefused, SLOT):
            save_handle.input_load_save(SLOT)
        save_handle.establish_save(SLOT)
        legacy_save.to_legacy(SLOT, legacy_save.old("Cache"))
        state_path = index.file(SLOT, kernel_state.LEGACY_FILE)
        with open(state_path, encoding="utf-8") as f:
            text = f.read()
        state = json.loads(text)
        state[kernel_state.TOKEN] = "another-save"
        for body in (text[: len(text) // 2], json.dumps(state)):
            with open(state_path, "w", encoding="utf-8") as f:
                f.write(body)
            with self.assertRaisesRegex(index.SaveRefused, SLOT):
                save_handle.input_load_save(SLOT)
