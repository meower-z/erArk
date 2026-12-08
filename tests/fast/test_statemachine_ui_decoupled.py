"""
StateMachine 移动提示界面解耦测试
=================================
- 提示发出（MoveIntentNoticeTest）：玩家与 NPC 同处出发地且开启提示时，
  general_movement_module 发出一个默认选项的移动提示剧情包，且不直接绘制。
- 抑制条件（MoveIntentNoticeTest）：关闭 show_info_flag、绘制设置项 8 为 0 或玩家移至他处时，不发剧情包。
- 计划文本（QueuedSayNoticeTest）：队列行动经 starts.begin 开始时发出早安问候提示剧情包并忽略 say_wait。
"""

from unittest import mock

from Script.Config import normal_config
from Script.Core import constant, get_text
from Script.Design import map_handle
from Script.Kernel import core
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import intent, starts
from plugins import working_buffer as working
from Script.Modules.npc_action_choice import goals, npc_hook
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.StateMachine import default
from Script.UI.Moudle import draw
from tests import kernel_data
from tests.fast.base import FastTestCase

START = ["宿舍", "1区", "101"]
""" 测试中玩家与 NPC 的初始场景路径（宿舍/1区/101）。 """
TARGET = ["中枢", "博士办公室"]
""" 测试中 NPC 寻路的目标场景路径（中枢/博士办公室）。 """
ELSEWHERE = ["中枢", "会议室"]
""" 用于将玩家移离出发地点的另一场景路径（中枢/会议室）。 """
MOVE_INTENT = 8
""" 绘制设置（draw_setting）中控制 NPC 移动提示的设置编号（8）。 """


def notice(text: str, style: str | None = None) -> StoryPayload:
    """
    构造不折行的单段纯提示剧情包。
    Keyword arguments:
    text -- str，提示文本
    style -- str | None，样式名，默认为 None
    Return arguments:
    StoryPayload -- 只含该段提示的剧情包
    """
    return StoryPayload(notice=(Text(text, style),))


class MoveIntentCase(FastTestCase):
    """移动提示测试基类，准备同处出发地点的玩家与 NPC 以及开启的提示设置。"""

    def setUp(self) -> None:
        """准备目标与备用场景、同处 START 的玩家与 NPC、工作集上下文、开启的提示设置以及预期提示文本。"""
        super().setUp()
        self.world.scene(TARGET)
        self.world.scene(ELSEWHERE)
        self.world.chara(0, "博士", position=START)
        self.npc = self.world.chara(1, "干员1", position=START)
        self.enterContext(working.based_on(core.state()))
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting, {MOVE_INTENT: 1}
            )
        )
        self.expected = get_text._("{0}打算前往{1}\n").format(
            self.npc.name, self.scene_name(TARGET)
        )

    @staticmethod
    def scene_name(path: list[str]) -> str:
        """
        按地图路径列表查询对应场景的显示名称。
        Keyword arguments:
        path -- list[str]，场景在地图系统下的路径段列表
        Return arguments:
        str -- constant.scene_data 中对应的场景名称
        """
        key = map_handle.get_map_system_path_str_for_list(path)
        return constant.scene_data[key].scene_name

    def move(self, show_info_flag: bool = True) -> None:
        """
        调用 general_movement_module 让测试 NPC 寻路前往 TARGET，并断言返回 True 且行为状态为 MOVE。
        Keyword arguments:
        show_info_flag -- bool，是否允许发出移动提示，默认为 True
        Return arguments:
        None -- 无返回值
        """
        self.assertTrue(
            default.general_movement_module(
                self.npc.cid, list(TARGET), show_info_flag
            )
        )
        self.assertEqual(
            activity.behavior(self.npc.cid).behavior_id,
            constant.Behavior.MOVE,
        )


class MoveIntentNoticeTest(MoveIntentCase):
    """验证 general_movement_module 发出与抑制移动提示剧情包的行为。"""

    def test_same_place_emits_notice(self) -> None:
        """验证玩家与 NPC 同处出发地点且提示开启时，只发出一个带默认显示参数的移动提示剧情包，且不直接绘制。"""
        drawn = self.enterContext(
            mock.patch.object(draw.NormalDraw, "draw", autospec=True)
        )
        self.move()
        self.assertEqual(self.world.stories, [notice(self.expected)])
        drawn.assert_not_called()

    def test_no_notice_when_apart_hidden_or_quiet(self) -> None:
        """验证关闭 show_info_flag、关闭绘制设置项 8 或玩家移至其他地点时，不发出剧情包。"""
        self.move(show_info_flag=False)
        normal_config.system_setting.draw_setting[MOVE_INTENT] = 0
        self.move()
        normal_config.system_setting.draw_setting[MOVE_INTENT] = 1
        self.world.move(0, ELSEWHERE)
        self.move()
        self.assertEqual(self.world.stories, [])


class QueuedSayNoticeTest(FastTestCase):
    """验证计划队列中的行动经 starts.begin 开始时把提示文本作为纯提示剧情包发出。"""

    def setUp(self) -> None:
        """准备同处 START 的玩家与 NPC。"""
        super().setUp()
        self.world.chara(0, "博士", position=START)
        self.npc = self.world.chara(1, "干员1", position=START)

    def test_salutation_say_starts_without_wait(self) -> None:
        """
        验证 character_morning_salutation_1 写入私有目标并经 starts.begin 开始时，
        发出一个 gold_enrod 样式、不折行的早安问候提示剧情包并消费目标。
        """
        plan = default.character_morning_salutation_1(self.npc.cid)
        kernel_data.written(goals.set_plan, plan)
        act = goals.action_for(self.npc.cid)
        assert act is not None
        head = goals.get(self.npc.cid)
        assert head is not None
        with kernel_data.writing():
            npc_hook.consume_goal(act)
            starts.begin(self.npc.cid, act, head[1])
        self.assertIsNone(goals.get(self.npc.cid))
        text = get_text._("\n{0}来进行早安问候了\n").format(self.npc.name)
        self.assertEqual(self.world.stories, [notice(text, "gold_enrod")])

    def test_legacy_say_wait_arg_is_ignored(self) -> None:
        """
        验证 args 含 say_wait 为真与 say_style 为 gold_enrod 的意图经 starts.begin 开始时，
        忽略 say_wait 并发出一个 gold_enrod 样式、不折行的提示剧情包。
        """
        head: intent.Intent = {
            "behavior_id": constant.Behavior.SHARE_BLANKLY,
            "minutes": 5,
            "args": {"say_wait": True, "say_style": "gold_enrod"},
            "say": "旧存档的提示\n",
        }
        act = intent.behavior_action(self.npc.cid, head)
        kernel_data.put(starts.begin, self.npc.cid, act, head)
        self.assertEqual(
            self.world.stories, [notice("旧存档的提示\n", "gold_enrod")]
        )
