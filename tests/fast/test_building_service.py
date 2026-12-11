"""
基建设施服务测试
================
- LevelUpTest：覆盖设施升级扣款、开线、疗养庭院差值与各阻断条件。
- TradeBuildTest：覆盖贸易区可修建类型、过滤、修建写入、名额上限与满级拦截。
- UiFreeBuildingTest：验证无界面子进程运行升级与修建命令且不加载界面模块。
"""

from collections.abc import Callable

from Script.Config import game_config
from Script.Kernel import core
from Script.Modules.domains import economy, facility, recruit, tallies
from Script.Modules.domains import warehouse
from Script.Modules.gameplay_resolution import building_service as building
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

Blocker = building.Blocker
""" building_service.Blocker 的简写别名。 """
CENTER = 0
""" 控制中枢的设施编号（0）。 """
HR = 7
""" 文职部的设施编号（7）。 """
TRADE = 11
""" 贸易区的设施编号（11）。 """
COURTYARD = 16
""" 疗养庭院的设施编号（16）。 """
RESTAURANTS = (152, 154, 156, 157, 160, 162, 164, 165, 168)
""" 贸易区餐馆类子设施的开放编号元组。 """
FUN = (155, 158, 159, 161, 163)
""" 贸易区娱乐设施类子设施的开放编号元组。 """
HOTELS = (151, 153, 166, 167)
""" 贸易区酒店类子设施的开放编号元组。 """
CHILD_RUN = """
from Script.Modules.domains import economy, facility, warehouse
from Script.Modules.gameplay_resolution import building_service
from tests import kernel_data
with kernel_data.writing():
    warehouse.start({1: 25000})
    raised = building_service.level_up(71)
    poor = building_service.level_up(72)
    hotel = building_service.build_trade(151)
    shop = building_service.build_trade(152)
payload["rows"] = [
    [[b.value for b in raised.blockers], raised.level],
    [[b.value for b in poor.blockers], poor.level],
    [hotel.built, shop.built],
    [warehouse.amount(1), facility.level(7), facility.is_open(152)],
    list(economy.shops_open()),
]
"""
""" 在无界面子进程中依次执行设施升级与贸易区修建命令的脚本源码。 """


def effect_cid(cid: int) -> int:
    """
    读取设施当前等级在 config_facility_effect_data 中对应的效果编号。
    Keyword arguments:
    cid -- int，设施在 config_facility 中的编号
    Return arguments:
    int -- 当前等级对应的设施效果编号
    """
    name = game_config.config_facility[cid].name
    return game_config.config_facility_effect_data[name][facility.level(cid)]


def run[T](command: Callable[[int], T], arg: int) -> tuple[T, tuple[int, ...]]:
    """
    在当前列式 World 事务中执行单参命令，同步至内核状态并返回结果与写记录标记元组。
    Keyword arguments:
    command -- Callable[[int], T]，待执行的服务命令函数
    arg -- int，传给命令函数的编号参数
    Return arguments:
    tuple[T, tuple[int, ...]] -- 命令返回值与写计数元组（零写入时为空元组）
    """
    w = core.world()
    before = w.journal.pending_feed_count
    with kernel_data.writing():
        done = command(arg)
        wrote = w.journal.pending_feed_count - before
    return done, tuple(range(max(0, wrote)))


def shop_name(open_cid: int) -> str:
    """
    读取指定开放编号在 config_facility_open 中对应的子设施名称。
    Keyword arguments:
    open_cid -- int，子设施在 config_facility_open 中的开放编号
    Return arguments:
    str -- 对应子设施的配置名称
    """
    return game_config.config_facility_open[open_cid].name


class LevelUpTest(FastTestCase):
    """设施升级服务（building_service.level_up）的单元测试。"""

    def setUp(self) -> None:
        """创建玩家角色并将香薰疗愈次数初始化为 2。"""
        super().setUp()
        self.world.chara(0, "博士")
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 2)

    def run_level_up(
        self, cid: int
    ) -> tuple[building.LevelUp, tuple[int, ...]]:
        """按设施当前效果编号在工作集中执行一次 level_up 并返回结果与效果元组。"""
        return run(building.level_up, effect_cid(cid))

    def test_pays_cost_and_raises(self) -> None:
        """验证文职部 1 级升 2 级扣除 20000 龙门币并升至 2 级，招募线为 [0]。"""
        kernel_data.put(warehouse.set, 1, 20000)
        done, _ = self.run_level_up(HR)
        self.assertEqual(done, building.LevelUp((), "文职部", 2))
        self.assertEqual(warehouse.amount(1), 0)
        self.assertEqual(facility.level(HR), 2)
        self.assertEqual(sorted(recruit.lines()), [0])

    def test_lines_open_sessions_kept(self) -> None:
        """验证文职部升至 3 级扣款并开启招募线 1，且香薰疗愈次数保持 2。"""
        kernel_data.set_facility_level(CENTER, 2)
        kernel_data.set_facility_level(HR, 2)
        kernel_data.put(warehouse.set, 1, 150000)
        done, _ = self.run_level_up(HR)
        self.assertEqual(done.level, 3)
        self.assertEqual(warehouse.amount(1), 50000)
        self.assertEqual(sorted(recruit.lines()), [0, 1])
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)

    def test_courtyard_adds_difference(self) -> None:
        """验证疗养庭院 3 级且次数为 0 时连升至 5 级按定额差累计得 2 次并扣尽 1500000 龙门币。"""
        kernel_data.set_facility_level(CENTER, 4)
        kernel_data.set_facility_level(COURTYARD, 3)
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 0)
        kernel_data.put(warehouse.set, 1, 1500000)
        self.assertEqual(self.run_level_up(COURTYARD)[0].level, 4)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 1)
        self.assertEqual(self.run_level_up(COURTYARD)[0].level, 5)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)
        self.assertEqual(warehouse.amount(1), 0)

    def test_short_money_blocks(self) -> None:
        """验证龙门币差 1 单位时返回 NO_MONEY 且不产生状态写入。"""
        kernel_data.put(warehouse.set, 1, 19999)
        done, effects = self.run_level_up(HR)
        self.assertEqual(
            done, building.LevelUp((Blocker.NO_MONEY,), "文职部", 1)
        )
        self.assertEqual(effects, ())

    def test_center_level_gates(self) -> None:
        """验证中枢等级不足时按序返回双阻断或单阻断，中枢升至 2 级后允许升至 3 级。"""
        kernel_data.set_facility_level(HR, 2)
        kernel_data.put(warehouse.set, 1, 99999)
        both = (Blocker.NO_MONEY, Blocker.NEEDS_CENTER)
        self.assertEqual(
            self.run_level_up(HR), (building.LevelUp(both, "文职部", 2), ())
        )
        kernel_data.put(warehouse.set, 1, 100000)
        self.assertEqual(
            self.run_level_up(HR)[0].blockers, (Blocker.NEEDS_CENTER,)
        )
        kernel_data.set_facility_level(CENTER, 2)
        self.assertEqual(
            self.run_level_up(HR)[0], building.LevelUp((), "文职部", 3)
        )

    def test_top_level_blocks(self) -> None:
        """验证设施已达 5 级时即使资金充足也返回 MAX_LEVEL 且不写入状态。"""
        kernel_data.set_facility_level(HR, 5)
        kernel_data.put(warehouse.set, 1, 9000000)
        done, effects = self.run_level_up(HR)
        self.assertEqual(
            done, building.LevelUp((Blocker.MAX_LEVEL,), "文职部", 5)
        )
        self.assertEqual(effects, ())


class TradeBuildTest(FastTestCase):
    """贸易区子设施查询与修建服务的单元测试。"""

    def setUp(self) -> None:
        """创建玩家角色并将香薰疗愈次数初始化为 2。"""
        super().setUp()
        self.world.chara(0, "博士")
        kernel_data.put(tallies.set, tallies.AROMATHERAPY, 2)

    def run_build(
        self, open_cid: int
    ) -> tuple[building.ShopBuild, tuple[int, ...]]:
        """在工作集中执行一次 build_trade 并返回结果与效果元组。"""
        return run(building.build_trade, open_cid)

    def test_level_gates_kinds(self) -> None:
        """验证贸易区 1 至 4 级按等级依次开放餐馆、娱乐设施与酒店候选项。"""
        for level, shops in (
            (1, RESTAURANTS),
            (2, RESTAURANTS),
            (3, RESTAURANTS + FUN),
            (4, RESTAURANTS + FUN + HOTELS),
        ):
            kernel_data.set_facility_level(TRADE, level)
            self.assertEqual(building.buildable_shops(), tuple(sorted(shops)))

    def test_skips_open_and_named(self) -> None:
        """验证 buildable_shops 过滤已开放房间与已登记商店名的候选项。"""
        kernel_data.put(facility.set_open, 152, True)
        kernel_data.put(economy.open_shop, shop_name(154))
        self.assertEqual(building.buildable_shops(), RESTAURANTS[2:])

    def test_build_opens_shop(self) -> None:
        """验证修建子设施开放房间并登记商店名，且不改龙门币、香薰次数与贸易区等级。"""
        kernel_data.put(warehouse.set, 1, 500)
        done, _ = self.run_build(152)
        self.assertEqual(done, building.ShopBuild(True, shop_name(152)))
        self.assertTrue(facility.is_open(152))
        self.assertEqual(economy.shops_open(), (shop_name(152),))
        self.assertEqual(warehouse.amount(1), 500)
        self.assertEqual(tallies.get(tallies.AROMATHERAPY), 2)
        self.assertEqual(facility.level(TRADE), 1)

    def test_slots_limit(self) -> None:
        """验证贸易区 1 级修满 3 个名额后拒绝再建且不写状态，升至 2 级后恢复可建。"""
        for open_cid in RESTAURANTS[:2]:
            self.assertTrue(self.run_build(open_cid)[0].built)
        self.assertTrue(building.can_build_shop())
        self.assertTrue(self.run_build(RESTAURANTS[2])[0].built)
        self.assertFalse(building.can_build_shop())
        done, effects = self.run_build(RESTAURANTS[3])
        self.assertEqual((done.built, effects), (False, ()))
        kernel_data.set_facility_level(TRADE, 2)
        self.assertTrue(building.can_build_shop())

    def test_rejects_locked_kind(self) -> None:
        """验证贸易区 1 级修建未解锁的酒店与娱乐设施返回 built=False 且不写入状态。"""
        for open_cid in (HOTELS[0], FUN[0]):
            done, effects = self.run_build(open_cid)
            self.assertEqual(
                done, building.ShopBuild(False, shop_name(open_cid))
            )
            self.assertEqual(effects, ())

    def test_top_level_builds_nothing(self) -> None:
        """验证贸易区 5 级时 can_build_shop 为 False，调用 build_trade 被拒且不写状态。"""
        kernel_data.set_facility_level(TRADE, 5)
        self.assertFalse(building.can_build_shop())
        self.assertEqual(
            self.run_build(RESTAURANTS[0]),
            (building.ShopBuild(False, shop_name(RESTAURANTS[0])), ()),
        )


CHILD_TABLES = {
    game_config.load_facility,
    game_config.load_facility_effect,
    game_config.load_facility_open,
    game_config.load_resouce,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class UiFreeBuildingTest(FastTestCase):
    """基建设施服务无界面运行边界的子进程测试。"""

    def test_commands_run_without_ui(self) -> None:
        """验证无界面子进程驱动升级与修建分支后返回值与状态正确，且未加载或尝试加载界面模块。"""
        child = run_ui_free(CHILD_RUN, boot=CHILD_TABLES)
        self.assertEqual((child.loaded, child.attempted), ([], []))
        self.assertEqual(
            child.payload["rows"],
            [
                [[], 2],
                [["no_money", "needs_center"], 2],
                [False, True],
                [5000, 2, True],
                [shop_name(152)],
            ],
        )
