"""
新游戏初始化的周目成就
======================
在子进程中载入测试世界并执行第 1 周目新游戏初始化（new_game_service.game_start），
验证它解锁周目成就 1 并发出不暂停的成就提示。
"""

import json
import os
import subprocess
import sys

from tests.slow.base import ChildProcessTestCase
from tests.world import ROOT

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


class GameStartTest(ChildProcessTestCase):
    """新游戏初始化入口（new_game_service.game_start）周目成就结算的测试。"""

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
