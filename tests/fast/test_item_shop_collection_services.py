"""
道具使用、成人用品商店与收藏品奖励服务测试
==========================================
- ItemUseServiceTest：覆盖药剂各分支效果、赠礼药剂拦截与改名卡消耗品结算。
- ItemShopServiceTest：覆盖购买扣款与首购成就、调试模式堆叠上限及失败分支。
- CollectionBonusTest：覆盖藏品统计、奖励领取、读档上限修补及打开面板只读行为。
- UiFreeServicesTest：验证三项服务在无界面子进程中运行且不加载界面模块。
"""

from unittest import mock

from Script.Config import game_config
from Script.Core import flow_handle, num
from Script.Kernel import core
from Script.Modules.domains import achievement, h_meters, identity, inventory
from Script.Modules.domains import modes, needs, player_ability
from Script.Modules.domains import player_collection, warehouse
from Script.Modules.gameplay_resolution import collection_service
from Script.Modules.gameplay_resolution import item_shop_service as shop
from Script.Modules.gameplay_resolution import item_use_service as use
from plugins import working_buffer as working
from Script.Modules.save_load import reset
from Script.UI.Panel import collection_panel
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

Effect = use.DrugEffect
""" item_use_service.DrugEffect 的简写别名。 """
Outcome = shop.BuyOutcome
""" item_shop_service.BuyOutcome 的简写别名。 """
OPERATOR = 1
""" 测试用一号干员角色编号。 """
OTHER = 2
""" 测试用二号干员角色编号。 """
CHILD_RUN = """
from Script.Config import game_config
from Script.Core import num
from Script.Modules.domains import abilities, h_meters, identity, inventory
from Script.Modules.domains import needs, player_ability
from Script.Modules.domains import warehouse
from Script.Modules.gameplay_resolution import collection_service
from Script.Modules.gameplay_resolution import item_shop_service
from Script.Modules.gameplay_resolution import item_use_service
from tests import kernel_data
from tests.world import start_time
kernel_data.reset_clock(start_time(), {})
rows = []
with kernel_data.writing():
    identity.put(identity.Identity(0, name="p"))
    abilities.talent(0).merge({t: 0 for t in game_config.config_talent})
    for item_id in (0, 11, 12, 16, 17, 21, 161):
        inventory.set_item(0, item_id, 2)
    needs.set(0, sanity=num.Num(0), sanity_max=100, drunk=num.from_int(50))
    h_meters.set(0, semen=num.Num(0), semen_max=100)
    player_ability.set(0, jj_size=1)
    warehouse.start({4: 100})
    for item_id in (0, 11, 12, 12, 16, 17, 21):
        used = item_use_service.use_drug(item_id)
        rows.append([item_id, used.effect.value, used.amount])
    item_use_service.use_consumable(161, "q")
    purchase = item_shop_service.buy(0, 2)
    rows.append([purchase.outcome.value, purchase.price])
    rows.append(collection_service.claim_bonus(1))
    collection_service.refresh_all_bonus()
payload["rows"] = rows
payload["items"] = [inventory.items(0)[i] for i in (0, 12, 161)]
payload["name"] = identity.of(0).name
"""
""" 在无界面子进程中依次驱动药剂、消耗品、商店与收藏品服务的脚本源码。 """


class ItemUseServiceTest(FastTestCase):
    """道具使用服务（item_use_service）的单元测试。"""

    def setUp(self) -> None:
        """创建玩家角色、打开工作集上下文并预置各测试药剂与改名卡库存。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        for item_id in (0, 1, 2, 3, 11, 12, 16, 17, 21, use.RENAME_CARD):
            inventory.set_item(0, item_id, 2)

    def test_sanity_drugs_restore_up_to_max(self) -> None:
        """验证编号 0 至 3 的理智药剂扣减库存并按上限恢复理智值。"""
        for item_id in (0, 1, 2, 3):
            needs.set(0, sanity=num.from_int(5), sanity_max=100)
            effect = game_config.config_item[item_id].effect
            self.assertEqual(
                use.use_drug(item_id), use.DrugUse(Effect.SANITY, effect)
            )
            self.assertEqual(
                needs.of(0)["sanity"], num.from_int(min(5 + effect, 100))
            )
            self.assertEqual(inventory.items(0)[item_id], 1)

    def test_semen_drug_adds_percent_of_max(self) -> None:
        """验证编号 11 精力剂按最大精液量百分比恢复精液并返回配置效果值。"""
        h_meters.set(0, semen=num.from_int(90), semen_max=200)
        self.assertEqual(use.use_drug(11), use.DrugUse(Effect.SEMEN, 20))
        self.assertEqual(h_meters.of(0)["semen"], num.from_int(130))
        self.assertEqual(use.use_drug(11), use.DrugUse(Effect.SEMEN, 20))
        self.assertEqual(h_meters.of(0)["semen"], num.from_int(170))
        self.assertEqual(inventory.items(0)[11], 0)

    def test_hangover_drug_refunds_when_sober(self) -> None:
        """验证未醉酒时使用编号 12 解酒药返回 NOT_DRUNK 且退还道具不改醉酒值。"""
        needs.set(0, drunk=num.from_int(10))
        self.assertEqual(use.use_drug(12), use.DrugUse(Effect.NOT_DRUNK))
        self.assertEqual(inventory.items(0)[12], 2)
        self.assertEqual(needs.of(0)["drunk"], num.from_int(10))

    def test_hangover_drug_weakens_with_drunk_value(self) -> None:
        """验证醉酒值为 50 时使用编号 12 解酒药按衰减公式减少 19 点醉酒值并扣减库存。"""
        needs.set(0, drunk=num.from_int(50))
        self.assertEqual(use.use_drug(12), use.DrugUse(Effect.SOBERED, 19))
        self.assertEqual(needs.of(0)["drunk"], num.from_int(31))
        self.assertEqual(inventory.items(0)[12], 1)

    def test_size_drugs_stop_at_three_and_zero(self) -> None:
        """验证编号 16 与 17 药剂分别增减 jj_size 并在上限 3 与下限 0 处截断。"""
        inventory.set_item(0, 16, 3)
        player_ability.set(0, jj_size=2)
        sizes = []
        for item_id in (16, 16, 17, 17, 17, 17):
            inventory.set_item(0, item_id, 1)
            effect = use.use_drug(item_id).effect
            sizes.append((effect, player_ability.get(0, "jj_size")))
        self.assertEqual(
            sizes,
            [
                (Effect.GREW, 3),
                (Effect.GREW, 3),
                (Effect.SHRANK, 2),
                (Effect.SHRANK, 1),
                (Effect.SHRANK, 0),
                (Effect.SHRANK, 0),
            ],
        )

    def test_gift_drug_is_not_used(self) -> None:
        """验证编号 21 赠礼药剂返回 GIFT_ONLY 且不扣减库存。"""
        self.assertEqual(use.use_drug(21), use.DrugUse(Effect.GIFT_ONLY))
        self.assertEqual(inventory.items(0)[21], 2)

    def test_rename_card_takes_one_and_renames(self) -> None:
        """验证可直接使用判定，以及使用改名卡扣减 1 个道具并更新玩家姓名。"""
        self.assertTrue(use.can_use_directly(use.RENAME_CARD))
        self.assertFalse(use.can_use_directly(120))
        use.use_consumable(use.RENAME_CARD, "凯尔希")
        self.assertEqual(inventory.items(0)[use.RENAME_CARD], 1)
        self.assertEqual(identity.of(0).name, "凯尔希")


class ItemShopServiceTest(FastTestCase):
    """成人用品商店服务（item_shop_service）的单元测试。"""

    def setUp(self) -> None:
        """创建玩家角色、打开工作集上下文并将道具 0 的初始库存置零。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        inventory.set_item(0, 0, 0)

    def test_buy_pays_and_settles_first_buy(self) -> None:
        """验证正常购买扣减粉红凭证、入库并记录列表，首购解锁成就 211 且再购不重复解锁。"""
        warehouse.set(4, 100)
        price = game_config.config_item[0].price * 2
        self.assertEqual(
            shop.buy(0, 2), shop.Purchase(Outcome.BOUGHT, price, (211,))
        )
        self.assertEqual(warehouse.amount(4), 100 - price)
        self.assertEqual(inventory.items(0)[0], 2)
        self.assertEqual(achievement.get("buy_item_count_list"), [0])
        self.assertEqual(shop.buy(0).achievements, ())

    def test_debug_buy_stops_at_stack_cap(self) -> None:
        """验证调试模式下购买数量超过余量时仍成功且库存停在堆叠上限 STACK_CAP。"""
        inventory.set_item(0, 0, 98)
        modes.set_debug(True)
        self.assertIs(shop.buy(0, 5).outcome, Outcome.BOUGHT)
        self.assertEqual(inventory.items(0)[0], shop.STACK_CAP)

    def test_failed_buys_write_nothing_but_settle(self) -> None:
        """验证达上限与凭证不足分支不改库存、资源和购买列表，仍结算购买道具成就。"""
        achievement.put("buy_item_count_list", [5])
        inventory.set_item(0, 0, shop.STACK_CAP)
        self.assertEqual(
            shop.buy(0, 1), shop.Purchase(Outcome.AT_CAP, 20, (211,))
        )
        inventory.set_item(0, 0, 3)
        self.assertEqual(
            shop.buy(0, 1), shop.Purchase(Outcome.NO_FUNDS, 20, ())
        )
        self.assertEqual(inventory.items(0)[0], 3)
        self.assertEqual(warehouse.amount(4), 0)
        self.assertEqual(achievement.get("buy_item_count_list"), [5])


class CollectionBonusTest(FastTestCase):
    """收藏品统计、奖励领取与读档上限修补的单元测试。"""

    def setUp(self) -> None:
        """创建玩家与两名干员、打开工作集上下文并缓存收集奖励配置表。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(OPERATOR, "临光")
        self.world.chara(OTHER, "凯尔希")
        self.buffer = self.enterContext(working.based_on(core.state()))
        self.bonus = game_config.config_collection_bonus_data

    def test_collected_counts_each_kind(self) -> None:
        """验证 collected 分别按规则统计信物、内裤与袜子的持有干员列表和总数。"""
        player_collection.update(
            token_list={OPERATOR: True, OTHER: False},
            first_panties={OPERATOR: "白色内裤"},
            npc_panties={OPERATOR: ["a"], OTHER: ["b", "c"]},
            npc_socks={OTHER: ["d"]},
        )
        self.assertEqual(collection_service.collected("信物"), ([OPERATOR], 1))
        self.assertEqual(
            collection_service.collected("内裤"), ([OPERATOR, OTHER], 4)
        )
        self.assertEqual(collection_service.collected("袜子"), ([OTHER], 1))

    def test_token_claim_grants_prime_and_raises_limit(self) -> None:
        """验证信物奖励在不足时失败、满足或调试时解锁发放至纯源石并抬升装备上限。"""
        player_collection.update(token_list={OPERATOR: True})
        player_collection.set_eqip_token(1, [OPERATOR])
        self.assertFalse(collection_service.claim_bonus(2))
        self.assertFalse(player_collection.bonus(2))
        self.assertEqual(warehouse.amount(3), 0)
        self.assertTrue(collection_service.claim_bonus(1))
        self.assertTrue(player_collection.bonus(1))
        self.assertEqual(warehouse.amount(3), self.bonus[1].effect_1)
        self.assertEqual(
            player_collection.get("eqip_token"),
            [max(1, self.bonus[1].effect_2), [OPERATOR]],
        )
        modes.set_debug(True)
        self.assertTrue(collection_service.claim_bonus(3))
        self.assertEqual(
            player_collection.get("eqip_token")[0], self.bonus[3].effect_2
        )

    def test_panties_claims_reward_only_the_first(self) -> None:
        """验证内裤奖励 101 发放源石返回 True，102 仅解锁不发源石返回 False 且不改上限。"""
        player_collection.update(npc_panties={OPERATOR: ["a"] * 30})
        self.assertTrue(collection_service.claim_bonus(101))
        self.assertFalse(collection_service.claim_bonus(102))
        self.assertTrue(player_collection.bonus(102))
        self.assertEqual(warehouse.amount(3), self.bonus[101].effect_1)
        self.assertEqual(player_collection.get("eqip_token"), [1, []])

    def test_load_repair_raises_stale_limit(self) -> None:
        """验证读档阶段执行 repairs 步骤会将过低的信物装备上限抬升至已解锁奖励值。"""
        for bonus_id in (1, 3):
            player_collection.set_bonus(bonus_id)
        player_collection.set_eqip_token(1, [OPERATOR])
        step = next(s for s in reset.STEPS if s.name == "repairs")
        step.run(core.state(), {"cause": "load"})
        self.assertEqual(
            player_collection.get("eqip_token"),
            [self.bonus[3].effect_2, [OPERATOR]],
        )

    def test_opening_panel_writes_nothing(self) -> None:
        """验证打开并退出收藏品面板时不产生任何状态写入且不修改过低的装备上限。"""
        player_collection.set_bonus(3)
        player_collection.set_eqip_token(1, [OPERATOR])
        before = self.buffer.effects()
        self.enterContext(
            mock.patch.object(flow_handle, "askfor_all", return_value="返回")
        )
        collection_panel.Collection_Panel(120).draw()
        self.assertEqual(self.buffer.effects(), before)
        self.assertEqual(player_collection.get("eqip_token"), [1, [OPERATOR]])


CHILD_TABLES = {
    game_config.load_collection_bonus_data,
    game_config.load_resouce,
    game_config.load_item,
    game_config.load_talent_type_data,
    game_config.load_drunk_level,
    game_config.load_achievement,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class UiFreeServicesTest(FastTestCase):
    """三项服务无界面运行边界的子进程测试。"""

    def test_services_run_without_ui(self) -> None:
        """验证子进程驱动三项服务各分支后返回值与状态正确，且未加载或尝试加载界面模块。"""
        run = run_ui_free(CHILD_RUN, boot=CHILD_TABLES)
        self.assertEqual((run.loaded, run.attempted), ([], []))
        self.assertEqual(
            run.payload["rows"],
            [
                [0, "sanity", 10],
                [11, "semen", 20],
                [12, "sobered", 19],
                [12, "sobered", 23],
                [16, "grew", 0],
                [17, "shrank", 0],
                [21, "gift_only", 0],
                ["bought", 40],
                False,
            ],
        )
        self.assertEqual(run.payload["items"], [3, 0, 1])
        self.assertEqual(run.payload["name"], "q")
