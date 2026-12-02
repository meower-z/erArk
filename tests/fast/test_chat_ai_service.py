"""
文本生成AI直接对话后端服务测试
==============================
ChatAiUiFreeTest 在无界面子进程中验证直接对话动作选择与开始结算的模块隔离。
EffectsTest 验证 effects 对消耗、关系、角色状态与经验字段的映射规则。
ChooseTest 验证 choose 将效果列表写入行动参数、结算生效且不污染配置表。
"""

import copy
from collections.abc import Mapping

from Script.Config import game_config
from Script.Core import constant
from Script.Design.handle_chat_ai import DirectModeResult
from Script.Modules.domains import abilities
from Script.Modules.gameplay_resolution import behavior_effects, chat_ai_service
from Script.Modules.tk_ui import player_pick
from Script.Settle import all_effects
from Script.System.Instruct_System import handle_instruct
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import BLOCKED, run_ui_free
from tests.world import act

EFFECTS_LOADED = all_effects
""" 保留 all_effects 模块引用以确保结算效果与指令在导入时完成注册。 """
NPC = 1
""" 测试使用的交互对象角色编号（1）。 """
CHAT = constant.Behavior.AI_CHAT_INSTRUCT
""" 直接对话对应的行为编号常量（constant.Behavior.AI_CHAT_INSTRUCT）。 """
CHILD_RUN = """
import importlib.util
import sys
import types
from contextlib import nullcontext

if importlib.util.find_spec("pandas") is None:
    stub = types.ModuleType("pandas")
    stub.DataFrame = object
    sys.modules["pandas"] = stub
from Script.Config import game_config, map_config, normal_config
from Script.Design import attr_calculation
from Script.Kernel import core
from Script.Modules.domains import abilities, identity, playthrough
from Script.Modules.gameplay_resolution import chat_ai_service, intent
from Script.Modules.gameplay_resolution import pick_hooks, player_starters, starts
from Script.Settle import all_effects
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim, place
from tests.world import DEFAULT_SCENE, STANDARD_OUTFIT, start_time

map_config.init_map_data(edges=False)
normal_config.system_setting = attr_calculation.get_system_setting_zero()
kernel_data.reset_clock(start_time(), {})
kernel_data.written(playthrough.reset_difficulty_and_birth)
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=1))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, STANDARD_OUTFIT)
    place(cid, DEFAULT_SCENE)
aim(0, 1)
core.reset_state(kernel_data.reprojected(core.state()))
row = list(game_config.config_behavior_effect_data["ai_chat_instruct"])


class Picked(BaseException):
    pass


def choose(behavior_id, minutes, *, kind, target=None, args=None, **kwargs):
    chosen = intent.Intent(behavior_id=behavior_id, minutes=minutes)
    if target is not None:
        chosen["target"] = target
    chosen["args"] = dict(args)
    raise Picked(intent.behavior_action(0, chosen, kind))


pick_hooks.on_pick(choose, lambda: None, lambda origin: nullcontext())
result = {"time": 7, "tired": 3, "relationship": 4, "character_state": [9, 20, 21],
          "experience": [81, 82], "text": ""}
try:
    chat_ai_service.choose(result)
except Picked as picked:
    action = picked.args[0]
payload["args"] = dict(action.action_data["args"])
kernel_data.written(starts.behave, action, player_starters.instruct)
payload["experience"] = [abilities.experience(1)[81], abilities.experience(1)[82]]
payload["row_kept"] = game_config.config_behavior_effect_data["ai_chat_instruct"] == row
"""
""" 在无界面子进程中执行 chat_ai_service.choose 与 starts.behave 并回传结果的测试脚本。 """
TABLES = {
    game_config.load_ability_type_data,
    game_config.load_behavior_effect_data,
    game_config.load_character_state_data,
    game_config.load_character_state_level,
    game_config.load_experience,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_mark_up_data,
    game_config.load_system_setting,
    game_config.load_abiity_lv_adjust,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


def result(
    tired: int = 2,
    relationship: int = 2,
    state: int | list[int] = -1,
    experience: int | list[int] = -1,
    minutes: int = 5,
) -> DirectModeResult:
    """
    构造测试用的 DirectModeResult 样本字典，text 固定为空字符串。
    Keyword arguments:
    tired -- int，体力气力消耗档位，默认为 2
    relationship -- int，关系变化档位，默认为 2
    state -- int | list[int]，角色状态编号或列表，默认为 -1
    experience -- int | list[int]，经验编号或列表，默认为 -1
    minutes -- int，行动耗时分钟数，默认为 5
    Return arguments:
    DirectModeResult -- 填充完毕的直接对话结果样本
    """
    return DirectModeResult(
        time=minutes,
        tired=tired,
        relationship=relationship,
        character_state=state,
        experience=experience,
        text="",
    )


FULL = result(3, 4, [9, 20, 21], [81, 82], minutes=7)
""" 覆盖消耗、关系、多状态与多经验字段的完整 DirectModeResult 测试样本。 """
FULL_EFFECTS = [13, 14, 21, 22, 51, 62, "CVE_A2_E|81_G_1", "CVE_A2_E|82_G_1"]
""" 与 FULL 样本对应的预期行为效果列表。 """


class ChatAiUiFreeTest(FastTestCase):
    """无界面子进程中直接对话动作选择与开始结算的模块隔离测试。"""

    def test_choose_and_start_without_ui(self) -> None:
        """验证屏蔽界面模块后执行 choose 与 starts.behave 能正常结算经验且不修改配置表。"""
        child = run_ui_free(
            CHILD_RUN,
            boot=TABLES,
            blocked=BLOCKED
            - {
                "Script.Settle",
                "Script.System.Instruct_System.handle_instruct",
            },
        )
        self.assertEqual((child.attempted, child.loaded), ([], []))
        self.assertEqual(
            child.payload["args"],
            {
                handle_instruct.TARGET_WAIT: True,
                behavior_effects.EFFECTS: FULL_EFFECTS,
            },
        )
        self.assertEqual(child.payload["experience"], [1, 1])
        self.assertIs(child.payload["row_kept"], True)


class EffectsTest(FastTestCase):
    """chat_ai_service.effects 各字段效果编号映射规则测试。"""

    def test_effect_ids_per_field(self) -> None:
        """验证 effects 按消耗、关系、状态区间与经验字段生成对应的效果列表。"""
        cases = [
            (result(1, 1, 8), [11, 12, 23]),
            (result(2, 2, 9, 81), [12, 13, 51, "CVE_A2_E|81_G_1"]),
            (result(2, 3, 20, [-1]), [12, 13, 21, 62, "CVE_A2_E|-1_G_1"]),
            (
                result(3, 4, [21, 10], [81, 82]),
                [13, 14, 21, 22, 52] + ["CVE_A2_E|81_G_1", "CVE_A2_E|82_G_1"],
            ),
            (result(2, 5, -1, -1), [12, 13]),
            (FULL, FULL_EFFECTS),
        ]
        for given, expected in cases:
            self.assertEqual(chat_ai_service.effects(given), expected)


class ChooseTest(FastTestCase):
    """chat_ai_service.choose 携带效果列表与结算生效行为测试。"""

    def setUp(self) -> None:
        """初始化两名角色与交互目标，并深拷贝行为效果配置表作为基线。"""
        super().setUp()
        self.world.chara(0, "c0")
        self.world.chara(NPC, "c1")
        aim(0, NPC)
        self.row = copy.deepcopy(game_config.config_behavior_effect_data)

    def experience(self) -> list[int]:
        """读取交互对象 81 与 82 号经验的当前数值列表。"""
        table = abilities.experience(NPC)
        return [table[81], table[82]]

    def test_choose_carries_effects_in_args(self) -> None:
        """验证 choose 将等待标记与效果列表写入行动参数，并保持配置表不变。"""
        with self.assertRaises(player_pick.Chosen) as chosen:
            chat_ai_service.choose(FULL)
        data = chosen.exception.action.action_data
        assert isinstance(data, Mapping)
        self.assertEqual((data["behavior_id"], data["minutes"]), (CHAT, 7))
        self.assertEqual(
            data["args"],
            {
                handle_instruct.TARGET_WAIT: True,
                behavior_effects.EFFECTS: FULL_EFFECTS,
            },
        )
        self.assertEqual(game_config.config_behavior_effect_data, self.row)

    def test_start_settles_carried_effects(self) -> None:
        """验证执行 choose 选出的行动后携带的经验效果生效，且配置表不变。"""
        before = self.experience()
        act(lambda: chat_ai_service.choose(FULL))
        self.assertEqual(self.experience(), [before[0] + 1, before[1] + 1])
        self.assertEqual(game_config.config_behavior_effect_data, self.row)

    def test_plain_start_after_chat_uses_config_row(self) -> None:
        """验证直接对话结束后无参数启动 AI_CHAT_INSTRUCT 按配置表结算，不沿用上次携带效果。"""
        act(lambda: chat_ai_service.choose(FULL))
        after_chat = self.experience()
        act(
            lambda: handle_instruct.chara_handle_instruct_common_settle(
                CHAT, duration=5
            )
        )
        self.assertEqual(self.experience(), after_chat)
        self.assertEqual(game_config.config_behavior_effect_data, self.row)
