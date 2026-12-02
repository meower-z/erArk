"""
新游戏初始化的周目成就
======================
在子进程中载入测试世界并执行第 1 周目新游戏初始化（new_game_service.game_start），
验证 MinimalWorld 载入全量口上与角色模板且不导入界面流程，并解锁周目成就 1、发出金色纯提示故事载荷且不暂停。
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
from Script.Config import character_config, game_config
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
notices = [[p.text, p.style] for s in world.stories for p in s.notice]
shown = [[t, style, t in world.wait_texts] for t, style in notices if t in unlocked]
out = {
    "done": done,
    "gold": shown,
    "want": [[achievement_service.unlocked_text(1), "gold_enrod", False]],
    "has_sleep_talk": any(
        getattr(t, "behavior_id", "") == "sleep"
        for t in game_config.config_talk.values()
    ),
    "has_templates": len(character_config.character_tem_list) > 0,
    "flow_loaded": "Script.UI.Flow" in sys.modules,
}
sys.__stdout__.write(json.dumps(out, ensure_ascii=True) + "\\n")
"""
""" 在子进程中加载测试世界并执行第 1 周目新游戏初始化的脚本源码。 """


class GameStartTest(ChildProcessTestCase):
    """新游戏初始化入口（new_game_service.game_start）周目成就结算的测试。"""

    def test_game_start_unlocks_round_achievement(self) -> None:
        """验证 MinimalWorld 载入全量口上与模板且不导入界面流程，同时第 1 周目 game_start 解锁成就 1 并提示。"""
        child = subprocess.run(
            [sys.executable, "-c", START_RUN],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ROOT},
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=300,
        )
        data = json.loads(child.stdout.splitlines()[-1])
        self.assertEqual(data["done"], [True, False])
        self.assertEqual(data["gold"], data["want"])
        self.assertTrue(data["has_sleep_talk"])
        self.assertTrue(data["has_templates"])
        self.assertFalse(data["flow_loaded"])
