"""
Script.Settle.default 无界面测试
================================
本测试在单个独立子进程中放行 Script.Settle，并保留 Script.UI 等其余默认拦截项。
子进程导入 Script.Settle.default，在 working.based_on 上下文中运行七个结算函数，
并按发生顺序记录 narrative_hooks 的剧情包与数值包后将结果写入 payload。子进程失败时，setUpClass
抛出 RuntimeError。测试类核对子进程未加载也未尝试导入受拦截模块，并校验七个函数的
提示与状态结果。
"""

from typing import Any, cast

from Script.Config import game_config
from Script.Core import get_text
from Script.Modules.gameplay_resolution import achievement_service
from Script.Protocol.narrative_payloads import StoryPayload, SummaryPayload
from Script.Protocol.narrative_payloads import Text
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import BLOCKED, run_ui_free

unlocked_text = achievement_service.unlocked_text
""" achievement_service.unlocked_text 的别名，用于构造预期成就获得提示文本。 """
GIFT_ACHIEVEMENT = 1031
""" 首次送礼达成的成就编号（Achievement.csv 编号 1031）。 """
READ_ACHIEVEMENT = 1011
""" 首次读书达成的成就编号（Achievement.csv 编号 1011）。 """
CHILD_RUN = """
import datetime
import random
from Script.Config import game_config, map_config
from Script.Core import constant, game_type
from Script.Design import attr_calculation
from Script.Kernel import core
from Script.Modules.domains import abilities, chara_life, flags, hypnosis
from Script.Modules.domains import identity, inventory, needs, playthrough
from Script.Modules.domains import warehouse
from Script.Modules.gameplay_resolution import narrative_hooks, player_reactions
from Script.Modules.gameplay_resolution import working
from Script.Settle import default
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim, behave, place
from tests.world import DEFAULT_SCENE, STANDARD_OUTFIT, start_time

map_config.init_map_data(edges=False)
kernel_data.reset_clock(start_time(), {})
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=cid))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, STANDARD_OUTFIT)
    kernel_data.put(inventory.replace_items, cid, attr_calculation.get_item_zero({}))
    kernel_data.set_needs(cid, hit_max=100, hit=100, mana_max=100, mana=100)
    place(cid, DEFAULT_SCENE)
aim(0, 1)
aim(1, 1)
core.reset_state(kernel_data.reprojected(core.state()))
random.seed(0)
notices = []


@narrative_hooks.on_story
def keep_story(story):
    notices.append(["story", repr(story)])


@narrative_hooks.on_summary
def keep_summary(summary):
    notices.append(["summary", repr(summary)])


def run(name, effect, cid=0):
    notices.clear()
    effect(cid, 1, game_type.CharacterStatusChange(), datetime.datetime(2025, 1, 1))
    payload[name] = list(notices)


with working.based_on(core.state()):
    playthrough.reset_difficulty_and_birth()
    warehouse.start({})
    run("weakness", default.handle_target_get_weeknesss_by_dr)
    payload["weakness_talent"] = abilities.talent(1)[402]
    before = [needs.of(1)["hit_max"], needs.of(1)["mana_max"]]
    run("exercise_alone", default.handle_add_hpmp_max, 1)
    payload["exercise_gain"] = [
        needs.of(1)["hit_max"] - before[0],
        needs.of(1)["mana_max"] - before[1],
    ]
    run("invite_without_target", default.handle_invite_visitor_add_adjust)
    apology = min(
        gid for gid, gift in game_config.config_gift_items.items() if gift.type == 2
    )
    behave(0, gift_id=apology)
    run("apology_gift", default.handle_give_gift_add_adjust)
    book = min(game_config.config_book)
    behave(0, book_id=book)
    run("read", default.handle_read_add_adjust)
    payload["book"] = book
    payload["read_progress"] = chara_life.read_book_progress(0)[book]
    chara_life.read_book_progress.set_item(0, book, 99)
    run("read_finish", default.handle_read_add_adjust)
    run("read_done", default.handle_read_add_adjust)
    needs.set(0, sanity=0)
    flags.set(1, unconscious_h=1)
    run("sanity_out", default.handle_hypnosis_one)
    payload["unconscious_h"] = flags.get(1, "unconscious_h")
    run("active_h_on", default.handle_target_hypnosis_active_h_switch_change)
    payload["active_h"] = hypnosis.get(1, "active_h")
    payload["planned_h"] = constant.Behavior.H in player_reactions.planned_behaviors()
"""
"""在无界面子进程中初始化测试状态并运行七个 Script.Settle.default 结算函数的代码片段。"""


TABLES = {
    game_config.load_ability_type_data,
    game_config.load_book_data,
    game_config.load_book_type,
    game_config.load_character_state_data,
    game_config.load_character_state_level,
    game_config.load_clothing_type,
    game_config.load_facility,
    game_config.load_facility_effect,
    game_config.load_resouce,
    game_config.load_experience,
    game_config.load_item,
    game_config.load_juel,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_system_setting,
    game_config.load_body_manage_requirement,
    game_config.load_hypnosis_type,
    game_config.load_hypnosis_talent_of_player,
    game_config.load_gift_items,
    game_config.load_achievement,
    game_config.load_supply_strategy,
    game_config.load_abiity_lv_adjust,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


def story(text: str, style: str | None = None, wrap: bool = False) -> list[str]:
    """
    构造子进程记录中一个单段纯提示剧情包的条目。
    Keyword arguments:
    text -- str，提示文本
    style -- str | None，样式名，默认为 None
    wrap -- bool，为真时按文本宽度折行，默认为 False
    Return arguments:
    list[str] -- ["story", 剧情包的 repr]
    """
    return ["story", repr(StoryPayload(notice=(Text(text, style, wrap),)))]


class SettleDefaultUiFreeTest(FastTestCase):
    """Script.Settle.default 的无界面子进程导入与运行测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """放行 Script.Settle 并在无界面子进程中执行 CHILD_RUN。子进程失败时抛出 RuntimeError。"""
        super().setUpClass()
        cls.child = run_ui_free(
            CHILD_RUN, boot=TABLES, blocked=BLOCKED - {"Script.Settle"}
        )
        cls.payload = cast(dict[str, Any], cls.child.payload)

    def test_no_blocked_module_loaded(self) -> None:
        """断言子进程未加载也未尝试导入任何受拦截模块。"""
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_weakness_notice_uses_text_width(self) -> None:
        """
        断言 handle_target_get_weeknesss_by_dr 发出一个无样式且按文本宽度折行的
        纯提示剧情包。同时断言角色 1 的天赋 402 为 1。
        """
        text = get_text._("\n{0}获得了【被博士持有把柄】\n").format("c1")
        self.assertEqual(self.payload["weakness"], [story(text, wrap=True)])
        self.assertEqual(self.payload["weakness_talent"], 1)

    def test_exercise_alone_reports_gain_then_blank_line(self) -> None:
        """
        断言角色 1 独自执行 handle_add_hpmp_max 后只发出一个数值包。其第一段含实测
        hit_max 与 mana_max 增量，按文本宽度折行；第二段为采用默认参数的换行符。
        """
        hp, mp = self.payload["exercise_gain"]
        text = get_text._("\n{0}的体力上限增加{1},气力上限增加{2}").format(
            "c1", str(hp), str(mp)
        )
        pieces = (Text(text, use_text_width=True), Text("\n"))
        self.assertEqual(
            self.payload["exercise_alone"],
            [["summary", repr(SummaryPayload(pieces))]],
        )

    def test_invite_without_target_prompts_player(self) -> None:
        """
        断言未设邀请目标时，handle_invite_visitor_add_adjust 发出一个无样式且按文本宽度
        折行的纯提示剧情包。
        """
        text = get_text._("\n请先使用邀请系统选择邀请的对象，再进行邀请\n")
        self.assertEqual(
            self.payload["invite_without_target"], [story(text, wrap=True)]
        )

    def test_apology_gift_waits_in_gold(self) -> None:
        """
        断言传入类型为 2 的礼物时，handle_give_gift_add_adjust 先发出礼物提示的纯提示剧情包，
        再发出成就 1031 的纯提示剧情包。两者样式均为 gold_enrod，均不按文本宽度折行。
        """
        text = get_text._("\n  {0}的反发刻印从1级降为了0\n\n").format("c1")
        self.assertEqual(
            self.payload["apology_gift"],
            [
                story(text, "gold_enrod"),
                story(unlocked_text(GIFT_ACHIEVEMENT), "gold_enrod"),
            ],
        )

    def test_reading_reports_progress_in_gold(self) -> None:
        """
        断言 handle_read_add_adjust 在常规阅读与已读完重读时发出 gold_enrod 摘要包，
        在读完书籍时发出 gold_enrod 纯提示剧情包，并保留成就 1011 的纯提示剧情包。
        """
        progress = self.payload["read_progress"]
        self.assertTrue(0 < progress < 100)
        name = game_config.config_book[self.payload["book"]].name
        text = get_text._("\n{0}阅读了{1}，").format("c0", name)
        text += get_text._("阅读进度增加了{0}%，从{1}%增加到{2}%").format(
            progress, 0, progress
        )
        self.assertEqual(
            self.payload["read"],
            [
                [
                    "summary",
                    repr(SummaryPayload((Text(text + "。\n", "gold_enrod"),))),
                ],
                story(unlocked_text(READ_ACHIEVEMENT), "gold_enrod"),
            ],
        )
        self.assertGreaterEqual(len(self.payload["read_finish"]), 1)
        self.assertEqual(self.payload["read_finish"][0][0], "story")
        self.assertIn("读完了这本书", self.payload["read_finish"][0][1])
        self.assertIn("'gold_enrod'", self.payload["read_finish"][0][1])
        done_text = get_text._("\n{0}阅读了{1}，").format(
            "c0", name
        ) + get_text._("不过已经读完过了，无法再增加阅读进度。\n")
        self.assertEqual(
            self.payload["read_done"],
            [
                [
                    "summary",
                    repr(SummaryPayload((Text(done_text, "gold_enrod"),))),
                ]
            ],
        )

    def test_sanity_out_ends_hypnosis(self) -> None:
        """
        断言理智为 0 时，handle_hypnosis_one 末条记录为采用默认参数的纯提示剧情包。同时断言
        角色 1 的 unconscious_h 归零。
        """
        text = get_text._("\n{0}的理智耗尽，催眠结束\n\n").format("c0")
        self.assertEqual(self.payload["sanity_out"][-1], story(text))
        self.assertEqual(self.payload["unconscious_h"], 0)

    def test_active_h_on_plans_h(self) -> None:
        """
        断言 handle_target_hypnosis_active_h_switch_change 不发出提示。同时断言角色 1
        的 active_h 为真。并断言角色 0 的计划队列包含 constant.Behavior.H。
        """
        self.assertEqual(self.payload["active_h_on"], [])
        self.assertTrue(self.payload["active_h"])
        self.assertTrue(self.payload["planned_h"])
