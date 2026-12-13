"""
面板判定查询后端测试
====================
PanelQueriesUiFreeTest 在无界面子进程中验证三项后端查询的隔离与返回值。
EatBlockTest 验证进食阻断查询在无目标、有目标、时停与特殊调味下的判定。
TargetPartsTest 验证避孕套部位查询在挂装饰、挤出、兽类素质与裸体下的结果。
ScoreAnswerTest 验证烹饪答题评分的档位判定、品质上下限与缺键处理。
"""

from Script.Config import game_config
from Script.Core import num
from Script.Modules.domains import abilities, hunger, modes
from Script.Modules.gameplay_resolution import canteen_service
from Script.Modules.gameplay_resolution import make_food_service
from Script.Modules.gameplay_resolution.canteen_service import EatBlock
from Script.System.Item_System import condom_handle
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

PARTNER = 1
""" 测试使用的交互对象角色编号（1）。 """
CLOTHES = [(1, 5), (1, 6), (1, 9), (1, 11)]
""" 默认服装配置下目标已穿着的服装部位元组列表。 """
BODY = [(0, cid) for cid in (0, 1, 3, 4, 5, 6, 8, 9, 10, 11, 16, 17, 18)]
""" 不含饮用部位与兽类素质部位的基础身体部位元组列表。 """
KINDS = ("eat", "drink", None)
""" 测试遍历的三类进食查询参数元组。 """
QUESTION = {
    "correct_answer": "甲",
    "wrong_answer_1": "乙",
    "wrong_answer_2": "丙",
    "wrong_answer_3": "丁",
}
""" 评分测试使用的标准四选项烹饪题目字典。 """
CHILD_RUN = """
from plugins import hunger as hunger_plugin
from Script.Core import num
from Script.Kernel import contract
from Script.Modules.domains import hunger, identity
from Script.Modules.gameplay_resolution import canteen_service
from Script.Modules.gameplay_resolution import make_food_service
from Script.System.Item_System import condom_handle
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim
from tests.world import STANDARD_OUTFIT, start_time

contract.mount_plugins(
    (hunger_plugin.PLUGIN,),
    legacy_reads={
        hunger_plugin.PLUGIN.id: (
            hunger_plugin.NEEDS_LEGACY_KEY,
            hunger_plugin.BEHAVIOR_LEGACY_KEY,
            hunger_plugin.OFFSTAGE_LEGACY_KEY,
        )
    },
)
kernel_data.reset_clock(start_time(), {})
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=1))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, STANDARD_OUTFIT)
kernel_data.set_needs(0, urine=num.Num(0))
kernel_data.put(hunger.set, 0, num.from_int(240))
kernel_data.set_needs(1, urine=num.from_int(240))
kernel_data.put(hunger.set, 1, num.Num(0))
blocks = []
for target in (0, 1):
    aim(0, target)
    for kind in ("eat", "drink"):
        for special in (False, True):
            block = canteen_service.eat_block(kind, special)
            blocks.append(None if block is None else [block.who, block.reason])
payload["blocks"] = blocks
payload["parts"] = [condom_handle.target_parts(m, 1) for m in ("hang", "squeeze")]
question = {"correct_answer": "a", "wrong_answer_3": "d"}
payload["scores"] = [
    make_food_service.score_answer(question, chosen, 2, 3)
    for chosen in ("a", "d", "b")
]
"""
""" 在无界面子进程中依次调用三项后端查询并收集返回结果的测试脚本。 """


TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_body_part,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_talent_type_data,
    game_config.load_body_manage_requirement,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


class PanelQueriesUiFreeTest(FastTestCase):
    """无界面子进程中三项后端查询的模块隔离与返回值测试。"""

    def test_queries_run_without_ui(self) -> None:
        """运行无界面子进程，验证三项后端查询不触碰受阻界面模块并返回预期结果。"""
        child = run_ui_free(CHILD_RUN, boot=TABLES)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload["blocks"],
            [
                None,
                [0, "no_target"],
                None,
                [0, "no_target"],
                [1, "full"],
                [1, "full"],
                [1, "not_thirsty"],
                [1, "not_thirsty"],
            ],
        )
        clothes = [list(part) for part in CLOTHES]
        body = [list(part) for part in BODY]
        self.assertEqual(
            child.payload["parts"], [[[0, 0], *clothes], [*body, *clothes]]
        )
        self.assertEqual(
            child.payload["scores"],
            [["right", 3], ["worst", 1], ["other", 2]],
        )


class EatBlockTest(FastTestCase):
    """canteen_service.eat_block 进食阻断判定测试。"""

    def setUp(self) -> None:
        """初始化博士与干员角色，并将双方饥饿值设为 240、尿意值设为 0。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(PARTNER, "干员")
        kernel_data.set_needs(0, urine=num.Num(0))
        kernel_data.put(hunger.set, 0, num.from_int(240))
        kernel_data.set_needs(PARTNER, urine=num.Num(0))
        kernel_data.put(hunger.set, PARTNER, num.from_int(240))

    def blocks(self, special: bool) -> list[EatBlock | None]:
        """
        按 KINDS 顺序批量查询进食阻断结果。
        Keyword arguments:
        special -- bool，是否为特殊调味食物
        Return arguments:
        list[EatBlock | None] -- 对应 ("eat", "drink", None) 的阻断结果列表
        """
        return [canteen_service.eat_block(kind, special) for kind in KINDS]

    def test_alone_player_needs_decide(self) -> None:
        """验证无交互目标时普通食物依玩家自身饥饿与尿意判定，特殊调味始终返回无目标。"""
        self.assertEqual(self.blocks(False), [None, None, None])
        self.assertEqual(self.blocks(True), [EatBlock(0, "no_target")] * 3)
        kernel_data.set_needs(0, urine=num.from_int(240))
        kernel_data.put(hunger.set, 0, num.Num(0))
        self.assertEqual(
            self.blocks(False),
            [EatBlock(0, "full"), EatBlock(0, "not_thirsty"), None],
        )
        self.assertEqual(self.blocks(True), [EatBlock(0, "no_target")] * 3)

    def test_target_needs_decide(self) -> None:
        """验证有交互目标时普通与特殊调味均依目标饥饿与尿意判定，不受玩家自身数值影响。"""
        aim(0, PARTNER)
        kernel_data.set_needs(0, urine=num.from_int(240))
        kernel_data.put(hunger.set, 0, num.Num(0))
        self.assertEqual(self.blocks(False), [None, None, None])
        self.assertEqual(self.blocks(True), [None, None, None])
        kernel_data.set_needs(PARTNER, urine=num.from_int(240))
        kernel_data.put(hunger.set, PARTNER, num.Num(0))
        sated = [
            EatBlock(PARTNER, "full"),
            EatBlock(PARTNER, "not_thirsty"),
            None,
        ]
        self.assertEqual(self.blocks(False), sated)
        self.assertEqual(self.blocks(True), sated)

    def test_unconscious_target_blocks_normal_food(self) -> None:
        """验证目标因时停意识不清醒时普通食物受阻、特殊调味不受阻，且不饿不渴优先返回。"""
        aim(0, PARTNER)
        kernel_data.set_world(modes.set_time_stop, True)
        self.assertEqual(
            self.blocks(False), [EatBlock(PARTNER, "unconscious")] * 3
        )
        self.assertEqual(self.blocks(True), [None, None, None])
        kernel_data.set_needs(PARTNER, urine=num.from_int(240))
        kernel_data.put(hunger.set, PARTNER, num.Num(0))
        self.assertEqual(
            self.blocks(False),
            [
                EatBlock(PARTNER, "full"),
                EatBlock(PARTNER, "not_thirsty"),
                EatBlock(PARTNER, "unconscious"),
            ],
        )

    def test_time_stop_alone_blocks_nothing(self) -> None:
        """验证无交互目标且开启时停时，普通食物不受阻断。"""
        kernel_data.set_world(modes.set_time_stop, True)
        self.assertEqual(self.blocks(False), [None, None, None])


class TargetPartsTest(FastTestCase):
    """condom_handle.target_parts 可选部位查询测试。"""

    def setUp(self) -> None:
        """初始化博士与默认着装的干员角色。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(PARTNER, "干员")

    def test_hang_offers_hair_and_worn_clothes(self) -> None:
        """验证挂装饰模式返回头发部位 (0, 0) 与目标已穿着的服装部位。"""
        self.assertEqual(
            condom_handle.target_parts("hang", PARTNER), [(0, 0), *CLOTHES]
        )

    def test_squeeze_skips_drink_parts_and_missing_traits(self) -> None:
        """验证挤出模式排除饮用部位与目标缺少对应素质的兽类部位，并附带已穿着服装。"""
        self.assertEqual(
            condom_handle.target_parts("squeeze", PARTNER), [*BODY, *CLOTHES]
        )

    def test_each_trait_opens_its_part(self) -> None:
        """验证分别赋予兽尾、兽角与兽耳素质时，挤出模式在基础部位外开放对应的该项部位。"""
        for part, talent in ((12, 113), (13, 112), (14, 111)):
            with self.subTest(part=part):
                with kernel_data.writing():
                    for other in (111, 112, 113):
                        abilities.talent(PARTNER)[other] = int(other == talent)
                expected = sorted([*BODY, (0, part)])
                self.assertEqual(
                    condom_handle.target_parts("squeeze", PARTNER),
                    [*expected, *CLOTHES],
                )

    def test_naked_target_offers_no_cloth_parts(self) -> None:
        """验证未穿戴任何服装的目标在挂装饰与挤出模式下均不返回服装部位。"""
        self.world.chara(2, "裸体干员", naked=True)
        self.assertEqual(condom_handle.target_parts("hang", 2), [(0, 0)])
        self.assertEqual(condom_handle.target_parts("squeeze", 2), BODY)


class ScoreAnswerTest(FastTestCase):
    """make_food_service.score_answer 烹饪答题评分测试。"""

    def score(self, chosen: str, quality: int) -> tuple[str, int]:
        """
        以上限 5 对标准题目 QUESTION 调用 score_answer。
        Keyword arguments:
        chosen -- str，选中的选项文本
        quality -- int，当前食物品质
        Return arguments:
        tuple[str, int] -- 评分档位与计算后的食物品质
        """
        return make_food_service.score_answer(QUESTION, chosen, quality, 5)

    def test_right_answer_adds_one_up_to_cap(self) -> None:
        """验证选中正确答案返回 "right" 且品质加 1，达到上限时保持上限不变。"""
        self.assertEqual(self.score("甲", 2), ("right", 3))
        self.assertEqual(self.score("甲", 5), ("right", 5))

    def test_worst_answer_takes_one_down_to_zero(self) -> None:
        """验证选中 3 号错误答案返回 "worst" 且品质减 1，品质下限为 0。"""
        self.assertEqual(self.score("丁", 2), ("worst", 1))
        self.assertEqual(self.score("丁", 0), ("worst", 0))

    def test_other_answers_keep_quality(self) -> None:
        """验证选中其余错误答案返回 "other" 且品质保持不变。"""
        self.assertEqual(self.score("乙", 2), ("other", 2))
        self.assertEqual(self.score("丙", 5), ("other", 5))

    def test_right_wins_and_missing_keys_read_empty(self) -> None:
        """验证正解与最错答案相同时优先判为 "right"，且题目缺少对应键时按空串匹配。"""
        same = {"correct_answer": "甲", "wrong_answer_3": "甲"}
        score = make_food_service.score_answer
        self.assertEqual(score(same, "甲", 1, 5), ("right", 2))
        self.assertEqual(score({}, "", 3, 5), ("right", 4))
        self.assertEqual(
            score({"correct_answer": "甲"}, "", 3, 5), ("worst", 2)
        )
