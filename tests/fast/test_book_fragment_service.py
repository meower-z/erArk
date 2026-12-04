"""
书籍摘录测试
============
- 摘录选取：验证无摘录时返回 None 且随机状态不变，单条与多条摘录按随机源选出且不发出任何输出。
- 口上调用：验证玩家读书时摘录作为剧情段开头与口上同包发出，非玩家读书与玩家其他行为不带摘录。
- 导入边界：验证屏蔽界面、输入输出与 Tk 模块的子进程可独立运行摘录服务。
"""

import json
import random
import subprocess
import sys
from unittest import mock

from Script.Config import game_config
from Script.Core import constant
from Script.Design import talk
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import library_service, working
from Script.Protocol.narrative_payloads import RichText, StoryPayload, Text
from Script.UI import Panel
from tests.fast.base import FastTestCase
from tests.ui_boundary import ROOT

ONE = 9001
""" 仅含一条摘录的测试书籍编号（9001）。 """
MANY = 9002
""" 含四条摘录的测试书籍编号（9002）。 """
EMPTY = 9003
""" 摘录列表为空的测试书籍编号（9003）。 """
MISSING = 9004
""" 未在摘录表中登记的测试书籍编号（9004）。 """
EXCERPTS = {ONE: ["独段"], MANY: ["甲段", "乙段", "丙段", "丁段"], EMPTY: []}
""" 测试用书籍编号到摘录列表的映射表。 """
SEED = 7
""" 验证随机抽取与随机状态一致性的固定随机种子（7）。 """
PANEL = "Script.UI.Panel.read_book_panel"
""" 口上调用测试在 sys.modules 中屏蔽的读书面板模块名。 """
TALK = (Text("\n"), RichText("口上"))
""" 测试口上「口上」在剧情段中的预期片段。 """


def framed(fragment: str) -> str:
    """返回为摘录正文 fragment 添加首尾换行与省略号边框后的预期剧情文本。"""
    return f"\n……{fragment}……\n"


class BookCase(FastTestCase):
    """书籍摘录测试基类，准备测试角色并注入测试摘录表。"""

    def setUp(self) -> None:
        """初始化玩家与测试干员，并注入测试摘录表。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "测试干员")
        self.enterContext(
            mock.patch.dict(game_config.config_book_excerpt_list, EXCERPTS)
        )

    def silent(self) -> None:
        """断言没有发出任何提示、剧情或数值载荷。"""
        self.assertEqual(
            (self.world.notice_texts, self.world.stories, self.world.summaries),
            ([], [], []),
        )


class ExcerptTest(BookCase):
    """library_service.book_excerpt 的摘录选取与静默测试。"""

    def test_no_excerpts_returns_none(self) -> None:
        """验证书籍缺失或摘录列表为空时返回 None、不改变随机状态且不发出输出。"""
        for book_id in (MISSING, EMPTY):
            with self.subTest(book_id=book_id):
                random.seed(SEED)
                before = random.getstate()
                self.assertIsNone(library_service.book_excerpt(book_id))
                self.assertEqual(random.getstate(), before)
        self.silent()

    def test_excerpt_follows_random_source(self) -> None:
        """验证单条与多条摘录场景均按随机源选出一条摘录、随机状态与独立生成器一致且不发出输出。"""
        for book_id in (ONE, MANY):
            with self.subTest(book_id=book_id):
                rng = random.Random(SEED)
                expected = rng.choice(EXCERPTS[book_id])
                random.seed(SEED)
                self.assertEqual(
                    library_service.book_excerpt(book_id), expected
                )
                self.assertTrue(random.getstate() == rng.getstate())
        self.silent()


class TalkCallerTest(BookCase):
    """口上输出函数 talk.handle_talk_draw 带出书籍摘录的条件测试。"""

    def talk(self, character_id: int, behavior_id: str) -> None:
        """设置角色当前书籍为 ONE 并在屏蔽读书面板后调用真实 talk.handle_talk_draw。"""
        with working.based_on(core.state()):
            activity.update_behavior(character_id, book_id=ONE)
            with (
                mock.patch.dict(sys.modules, {PANEL: None}),
                mock.patch.object(Panel, "read_book_panel", None, create=True),
            ):
                talk.handle_talk_draw(
                    character_id, "口上", "", common_behavior_id=behavior_id
                )

    def test_player_reading_packs_excerpt_with_talk(self) -> None:
        """验证玩家执行 READ_BOOK 行为时摘录作为剧情段开头，与口上装入同一剧情载荷。"""
        self.talk(0, constant.Behavior.READ_BOOK)
        self.assertEqual(
            self.world.stories,
            [StoryPayload(story=(Text(framed("独段")), *TALK))],
        )
        self.assertEqual(self.world.notice_texts, [])

    def test_other_cases_show_no_excerpt(self) -> None:
        """验证非玩家读书或玩家执行 SHARE_BLANKLY 行为时剧情载荷只含口上。"""
        for character_id, behavior_id in (
            (1, constant.Behavior.READ_BOOK),
            (0, constant.Behavior.SHARE_BLANKLY),
        ):
            with self.subTest(
                character_id=character_id, behavior_id=behavior_id
            ):
                self.world.stories.clear()
                self.talk(character_id, behavior_id)
                self.assertEqual(self.world.stories, [StoryPayload(story=TALK)])


BLOCKED_RUN = """
import importlib.abc, json, sys

BLOCKED = ("Script.UI", "Script.Core.io_init", "Script.Modules.tk_ui", "tkinter", "_tkinter")

def blocked(name):
    return any(name == root or name.startswith(root + ".") for root in BLOCKED)

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if blocked(fullname):
            raise ImportError(fullname)
        return None

sys.meta_path.insert(0, Block())
from Script.Config import game_config
from Script.Modules.gameplay_resolution import library_service

game_config.config_book_excerpt_list[9001] = ["独段"]
excerpt = library_service.book_excerpt(9001)
print(json.dumps([excerpt, sorted(m for m in sys.modules if blocked(m))]))
"""
"""
子进程脚本：屏蔽界面、输入输出与 Tk 模块后导入图书馆服务，
运行 book_excerpt 并输出选出的摘录与误加载模块列表。
"""


class BoundaryTest(FastTestCase):
    """图书馆服务的无界面子进程运行测试。"""

    def test_service_runs_with_ui_blocked(self) -> None:
        """验证在屏蔽界面与 Tk 模块的子进程中调用 book_excerpt 可选出单条摘录且零误加载。"""
        result = subprocess.run(
            [sys.executable, "-c", BLOCKED_RUN],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(
            json.loads(result.stdout.splitlines()[-1]),
            ["独段", []],
        )
