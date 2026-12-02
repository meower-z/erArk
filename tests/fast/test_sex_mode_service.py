"""
隐奸与露出模式选择服务测试
==========================
SexModeUiFreeTest 在无界面子进程中验证模式提示构造、选指令与结算路径及模块隔离。
SexModePromptTest 验证不同场景人数、旁人意识、室内外与调试模式下两类提示的选项可用状态。
SexModeStartTest 验证隐奸与露出启动写入、被发现邀请判定、失败提示剧情包与返回无写入。
"""

from collections.abc import Mapping
from unittest import mock

from Script.Config import game_config
from Script.Core import constant
from Script.Design import instuct_judege, update
from Script.Modules.domains import achievement, flags, modes
from Script.Modules.gameplay_resolution import modal_hooks, player_reactions
from Script.Modules.gameplay_resolution import sex_mode_service
from Script.Modules.tk_ui import player_pick
from Script.Protocol.modal_prompts import ChoicePrompt, ChoiceResult
from Script.Protocol.narrative_payloads import StoryPayload, Text
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import BLOCKED, run_ui_free

PARTNER = 1
""" 测试使用的交互对象角色编号（1）。 """
THIRD = 2
""" 测试使用的同场景第三者角色编号（2）。 """
OUTDOOR = ["甲板", "甲板"]
""" 测试使用的室外场景路径列表（["甲板", "甲板"]）。 """
B = constant.Behavior
""" constant.Behavior 的简短别名。 """
CHILD_RUN = """
import importlib.util
import sys
import types
from contextlib import nullcontext

if importlib.util.find_spec("pandas") is None:
    stub = types.ModuleType("pandas")
    stub.DataFrame = object
    sys.modules["pandas"] = stub
from Script.Config import map_config
from Script.Design import instuct_judege, update
from Script.Kernel import core
from Script.Modules.domains import flags, identity, modes
from Script.Modules.gameplay_resolution import modal_hooks, pick_hooks
from Script.Modules.gameplay_resolution import narrative_hooks, player_reactions
from Script.Modules.gameplay_resolution import working
from Script.Modules.gameplay_resolution import sex_mode_service as service
from Script.Protocol.modal_prompts import ChoiceResult
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim, place
from tests.world import DEFAULT_SCENE, STANDARD_OUTFIT, start_time

map_config.init_map_data(edges=False)
kernel_data.reset_clock(start_time(), {})
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=1))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, STANDARD_OUTFIT)
    place(cid, DEFAULT_SCENE)
aim(0, 1)
core.reset_state(kernel_data.reprojected(core.state()))
notices, answers = [], []


class Picked(BaseException):
    pass


def choose(behavior_id, minutes, **kwargs):
    raise Picked(behavior_id, kwargs["judge"])


def back():
    raise AssertionError("back")


pick_hooks.on_pick(choose, back, lambda origin: nullcontext())
narrative_hooks.on_story(lambda story: notices.append(repr(story)))
modal_hooks.on_choice(
    lambda prompt: ChoiceResult(prompt.prompt_id, answers.pop(0))
)
instuct_judege.ask_judge = lambda *args, **kwargs: True
payload["prompts"] = [
    [p.prompt_id, p.title, [[o.option_id, o.availability] for o in p.options]]
    for p in (service.hidden_prompt(), service.exhibitionism_prompt())
]
with working.based_on(core.state()):
    modes.set_debug(True)
    answers[:] = ["2"]
    try:
        service.ask_hidden(False)
    except Picked as picked:
        payload["picked"] = list(picked.args)
    payload["modes"] = [flags.get(0, "hidden_sex_mode"), flags.get(1, "is_follow")]
    instuct_judege.calculation_instuct_judege = lambda *args, **kwargs: [0, 0, 0.0]
    answers[:] = ["1"]
    payload["refused"] = service.ask_exhibitionism(True)
    instuct_judege.calculation_instuct_judege = lambda *args, **kwargs: [1, 0, 0.0]
    update.in_resolution = lambda: True
    answers[:] = ["3"]
    payload["accepted"] = service.ask_exhibitionism(True)
    answers[:] = ["back"]
    payload["back"] = service.ask_hidden(True)
    payload["planned"] = player_reactions.planned_behaviors()
payload["notices"] = notices
"""
""" 在无界面子进程中验证模式提示构造、选指令、结算邀请、返回与模块隔离的测试脚本。 """


def notice(text: str) -> StoryPayload:
    """
    构造默认样式、不折行的单段纯提示剧情包。
    Keyword arguments:
    text -- str，提示文本
    Return arguments:
    StoryPayload -- 只含该段提示的剧情包
    """
    return StoryPayload(notice=(Text(text),))


def availability(prompt: ChoicePrompt) -> dict[str, str]:
    """
    提取 ChoicePrompt 中各选项的可用状态映射。
    Keyword arguments:
    prompt -- ChoicePrompt，待检查的模式选项提示
    Return arguments:
    dict[str, str] -- 选项标识到可用状态字符串的映射
    """
    return {option.option_id: option.availability for option in prompt.options}


TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_body_manage_requirement,
    game_config.load_instruct_config,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


class SexModeUiFreeTest(FastTestCase):
    """无界面子进程中 sex_mode_service 提示构造、启动与模块隔离测试。"""

    def test_prompts_and_starts_without_ui(self) -> None:
        """运行无界面子进程，验证两类提示、选指令、结算邀请、返回与零界面导入。"""
        child = run_ui_free(
            CHILD_RUN,
            boot=TABLES,
            blocked=BLOCKED - {"Script.System.Instruct_System.handle_instruct"},
        )
        prompts = child.payload["prompts"]
        assert isinstance(prompts, list)
        hidden, shown = prompts
        self.assertEqual(hidden[:2], ["hidden_sex_mode", "选择隐奸模式"])
        self.assertEqual(shown[:2], ["exhibitionism_sex_mode", "选择露出H模式"])
        self.assertEqual(
            hidden[2],
            [["1", "open"]]
            + [[str(m), "blocked"] for m in range(2, 5)]
            + [["back", "open"]],
        )
        self.assertEqual([o[0] for o in shown[2]], ["1", "2", "3", "4", "back"])
        self.assertEqual(child.payload["picked"], [B.ASK_HIDDEN_SEX, "隐奸"])
        self.assertEqual(child.payload["modes"], [2, 0])
        self.assertIs(child.payload["refused"], True)
        self.assertIs(child.payload["accepted"], False)
        self.assertIs(child.payload["back"], False)
        self.assertEqual(
            child.payload["planned"],
            [B.OTHER_SEX_BE_FOUND_TO_EXHIBITIONISM_SEX],
        )
        self.assertEqual(
            child.payload["notices"], [repr(notice("\n邀请露出失败\n"))]
        )
        self.assertEqual((child.attempted, child.loaded), ([], []))


class SexModePromptTest(FastTestCase):
    """隐奸与露出模式提示在不同场景条件下的选项可用状态测试。"""

    def setUp(self) -> None:
        """初始化博士与对方两名角色，并将博士交互目标指向 PARTNER。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(PARTNER, "对方")
        aim(0, PARTNER)

    def test_hidden_modes_by_scene(self) -> None:
        """验证两人、清醒第三者、无意识第三者与调试模式下隐奸模式 1 至 4 的可用状态。"""
        two = availability(sex_mode_service.hidden_prompt())
        self.assertEqual(
            two,
            {
                "1": "open",
                "2": "open",
                "3": "open",
                "4": "open",
                "back": "open",
            },
        )
        self.world.chara(THIRD, "旁人")
        crowd = availability(sex_mode_service.hidden_prompt())
        self.assertEqual(
            crowd, {**two, "2": "blocked", "3": "blocked", "4": "blocked"}
        )
        kernel_data.put(flags.set, THIRD, unconscious_h=1)
        self.assertEqual(availability(sex_mode_service.hidden_prompt()), two)
        kernel_data.put(flags.set, THIRD, unconscious_h=0)
        kernel_data.put(modes.set_debug, True)
        self.assertEqual(availability(sex_mode_service.hidden_prompt()), two)

    def test_exhibitionism_modes_by_scene(self) -> None:
        """验证室内外两人、清醒与无意识第三者及调试模式下露出模式的可用状态。"""
        cases = []
        cases.append(availability(sex_mode_service.exhibitionism_prompt()))
        self.world.move(0, OUTDOOR)
        self.world.move(PARTNER, OUTDOOR)
        cases.append(availability(sex_mode_service.exhibitionism_prompt()))
        self.world.chara(THIRD, "旁人", OUTDOOR)
        cases.append(availability(sex_mode_service.exhibitionism_prompt()))
        kernel_data.put(flags.set, THIRD, unconscious_h=1)
        cases.append(availability(sex_mode_service.exhibitionism_prompt()))
        kernel_data.put(modes.set_debug, True)
        cases.append(availability(sex_mode_service.exhibitionism_prompt()))
        opened = [[k for k, v in case.items() if v == "open"] for case in cases]
        self.assertEqual(
            opened,
            [
                ["1", "back"],
                ["2", "back"],
                ["3", "back"],
                ["4", "back"],
                ["1", "2", "3", "4", "back"],
            ],
        )


class SexModeStartTest(FastTestCase):
    """隐奸与露出模式启动写入、被发现邀请判定与返回无写入测试。"""

    def setUp(self) -> None:
        """初始化三名角色并开启调试模式，打桩通知、指令判定、选项提问与成就记录回调。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(PARTNER, "对方")
        self.world.chara(THIRD, "旁人")
        aim(0, PARTNER)
        kernel_data.put(modes.set_debug, True)
        self.judged: list[str] = []
        """ 测试桩按顺序记录的指令判定名称列表。 """
        self.passes = True
        """ 控制打桩指令判定是否返回通过的布尔标志。 """
        self.answers: list[str] = []
        """ 打桩选择处理器按顺序消耗的预设选项标识列表。 """
        self.records: dict[str, object] = {}
        """ 测试桩捕获的成就记录键与内容映射。 """
        for owner, name, value in (
            (instuct_judege, "calculation_instuct_judege", self.judge),
            (instuct_judege, "ask_judge", lambda *args, **kwargs: True),
            (modal_hooks, "_ask", self.ask),
            (achievement, "put", self.records.__setitem__),
        ):
            self.enterContext(mock.patch.object(owner, name, value))

    def judge(
        self, cid: int, target: int, name: str, **kwargs: bool
    ) -> list[float]:
        """
        记录判定名称并按 self.passes 返回通过或失败的三元素判定结果。
        Keyword arguments:
        cid -- int，发起判定的角色编号，此桩实现不使用
        target -- int，判定对象角色编号，此桩实现不使用
        name -- str，指令判定名称
        kwargs -- bool，其余关键字参数，此桩实现不使用
        Return arguments:
        list[float] -- 首项为 1 或 0 的三元素判定结果列表
        """
        self.judged.append(name)
        return [1 if self.passes else 0, 0, 0.0]

    def ask(self, prompt: ChoicePrompt) -> ChoiceResult:
        """
        从 self.answers 弹出首项并构造对应 ChoiceResult。
        Keyword arguments:
        prompt -- ChoicePrompt，待应答的选项提示
        Return arguments:
        ChoiceResult -- 指向弹出选项标识的选择结果
        """
        return ChoiceResult(prompt.prompt_id, self.answers.pop(0))

    def picked(
        self, ask: str, answer: str, key: str
    ) -> tuple[object, tuple[int, ...]]:
        """
        在选指令写入事务中调用指定询问函数，捕获 Chosen 异常并返回行为编号与状态元组。
        Keyword arguments:
        ask -- str，sex_mode_service 上待调用的询问函数名
        answer -- str，模拟玩家选择的模式选项标识
        key -- str，需读取的双方模式标志字段名
        Return arguments:
        tuple[object, tuple[int, ...]] -- 选定行为编号与 (主角模式, 对象模式, 跟随, is_h) 元组
        """
        self.answers = [answer]
        with kernel_data.writing():
            with self.assertRaises(player_pick.Chosen) as raised:
                getattr(sex_mode_service, ask)(False)
            seen = (
                flags.get(0, key),
                flags.get(PARTNER, key),
                flags.get(PARTNER, "is_follow"),
                int(flags.get(0, "is_h")),
            )
        data = raised.exception.action.action_data
        assert isinstance(data, Mapping)
        return data["behavior_id"], seen

    def test_hidden_pick_writes_modes(self) -> None:
        """验证选指令路径下隐奸模式 1 至 4 的标志、is_h 与成就记录写入且不提前判定。"""
        for mode, is_h in ((1, 0), (2, 0), (3, 1), (4, 1)):
            with self.subTest(mode=mode):
                kernel_data.put(flags.set, 0, is_h=True)
                kernel_data.put(flags.set, PARTNER, is_follow=1)
                self.assertEqual(
                    self.picked("ask_hidden", str(mode), "hidden_sex_mode"),
                    (B.ASK_HIDDEN_SEX, (mode, mode, 0, is_h)),
                )
                self.assertEqual(
                    self.records["hidden_sex_record"],
                    {1: mode, 2: 1, 3: 0, 4: 0},
                )
        self.assertEqual(self.judged, [])

    def test_exhibitionism_pick_writes_modes(self) -> None:
        """验证选指令路径下露出模式 4 的标志、跟随清零与成就记录写入且不提前判定。"""
        kernel_data.put(flags.set, 0, is_h=True)
        kernel_data.put(flags.set, PARTNER, is_follow=1)
        self.assertEqual(
            self.picked("ask_exhibitionism", "4", "exhibitionism_sex_mode"),
            (B.ASK_EXHIBITIONISM_SEX, (4, 4, 0, 1)),
        )
        self.assertEqual(
            self.records["exhibitionism_sex_record"], {1: 4, 2: 1, 3: 0, 4: 0}
        )
        self.assertEqual(self.judged, [])

    def test_discovered_invite_rolls_once(self) -> None:
        """验证被发现路径邀请失败仅发提示剧情包不写入，通过时写入状态并排入转换行为。"""
        self.enterContext(
            mock.patch.object(update, "in_resolution", return_value=True)
        )
        self.passes = False
        self.answers = ["2", "3"]
        failed = kernel_data.written(sex_mode_service.ask_hidden, True)
        failed_too = kernel_data.written(
            sex_mode_service.ask_exhibitionism, True
        )
        self.assertEqual((failed, failed_too), (True, True))
        self.assertEqual(
            self.world.stories,
            [notice("\n邀请隐奸失败\n"), notice("\n邀请露出失败\n")],
        )
        self.assertEqual(self.judged, ["隐奸", "露出"])
        self.assertEqual(
            (
                flags.get(0, "hidden_sex_mode"),
                flags.get(0, "exhibitionism_sex_mode"),
            ),
            (0, 0),
        )
        self.assertEqual(
            (self.records, player_reactions.planned_behaviors()), ({}, [])
        )
        self.passes = True
        self.answers = ["2"]
        self.assertFalse(kernel_data.written(sex_mode_service.ask_hidden, True))
        self.assertEqual(
            (flags.get(0, "hidden_sex_mode"), flags.get(PARTNER, "is_follow")),
            (2, 0),
        )
        self.assertEqual(
            player_reactions.planned_behaviors(),
            [B.OTHER_SEX_BE_FOUND_TO_HIDDEN_SEX],
        )

    def test_back_writes_nothing(self) -> None:
        """验证两类模式在两种路径选择返回均返回 False 且不写入状态、不判定。"""
        before = (
            flags.get(0, "hidden_sex_mode"),
            flags.get(PARTNER, "is_follow"),
        )
        for ask in (
            sex_mode_service.ask_hidden,
            sex_mode_service.ask_exhibitionism,
        ):
            for discovered in (False, True):
                with self.subTest(ask=ask.__name__, discovered=discovered):
                    self.answers = ["back"]
                    self.assertFalse(kernel_data.written(ask, discovered))
        after = (
            flags.get(0, "hidden_sex_mode"),
            flags.get(PARTNER, "is_follow"),
        )
        self.assertEqual((before, self.judged, self.records), (after, [], {}))
