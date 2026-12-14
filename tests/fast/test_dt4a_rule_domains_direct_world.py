"""
DT-4a 规则领域直连 World 单元测试
=================================
验证 10 个原规则领域模块（abilities、counts、economy、fridge、h_meters、
inventory、needs、status、tallies、warehouse）全部直连 domains._store 与列式 World，
保持写保护、夹紧与错误语义、四位定点 Num、离场角色读写、ReadOnlyWorldView / GameState 只读视图
及 pick-draft 回滚与重放一致性。
"""

import ast
from pathlib import Path

from Script.Config import game_config
from Script.Core import num
from Script.Core.num import Num
from Script.Kernel import core, schema
from Script.Modules.domains import (
    _store,
    abilities,
    counts,
    economy,
    fridge,
    h_meters,
    inventory,
    needs,
    roster,
    status,
    tallies,
    warehouse,
)
from tests import hunger_level as hunger
from Script.System.Cooking_System import cooking
from tests import kernel_project
from tests.education._outside_step import outside_step_keys
from tests.fast.base import FastTestCase
from tests.world import ROOT

MIGRATED_DOMAIN_FILES = (
    "Script/Modules/domains/abilities.py",
    "Script/Modules/domains/counts.py",
    "Script/Modules/domains/economy.py",
    "Script/Modules/domains/fridge.py",
    "Script/Modules/domains/h_meters.py",
    "Script/Modules/domains/inventory.py",
    "Script/Modules/domains/needs.py",
    "Script/Modules/domains/status.py",
    "Script/Modules/domains/tallies.py",
    "Script/Modules/domains/warehouse.py",
)
""" DT-4a 迁至直连 World 的 10 个领域模块路径 """


class Dt4aRuleDomainsDirectWorldTest(FastTestCase):
    """验证 10 个原规则领域直连列式 World 的读写、护栏、离场与草稿回滚语义"""

    def _fresh_world(self) -> core.World:
        """构造含玩家 0 与干员 1 的独立 World 并通过 core.reset_world 激活"""
        w = core.World(schema.default_schema(), clock=100)
        for who in ("0", "1"):
            w.add_character(
                who,
                core.Action(
                    who,
                    core.idle.name,
                    None,
                    100,
                    0,
                    core.ActionStatus.FINISHED,
                    None,
                    True,
                ),
            )
        core.reset_world(w)
        return w

    def test_ten_domains_have_zero_rule_registrations(self) -> None:
        """10 个迁移模块均不再登记 @core.rule"""
        for rel in MIGRATED_DOMAIN_FILES:
            src = (Path(ROOT) / rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "rule"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "core"
                ):
                    self.fail(f"{rel} still registers @core.rule")

    def test_mutations_outside_writable_context_raise_runtime_error(
        self,
    ) -> None:
        """在结算、选择草稿与事务外写入 10 个领域均报 RuntimeError，只读锁内报 ReadOnlyViolationError"""
        w = self._fresh_world()
        outside_calls = (
            lambda: abilities.ability(1).__setitem__(1, 5),
            lambda: abilities.clear(1),
            lambda: economy.add_income(10),
            lambda: economy.set_income(5),
            lambda: economy.open_shop("shop_a"),
            lambda: economy.add_traded(1, 3),
            lambda: fridge.add(fridge.MILK, 1, 20),
            lambda: h_meters.set(1, eja_max=100),
            lambda: h_meters.add(1, "eja", num.from_int(5)),
            lambda: inventory.set_item(1, 100, 2),
            lambda: needs.set(1, hit_max=500),
            lambda: needs.add(1, "hit", num.from_int(10)),
            lambda: needs.note_woken(1, 0),
            lambda: status.set(1, 0, num.from_int(3)),
            lambda: tallies.add(tallies.SEMEN, 5),
            lambda: tallies.set(tallies.AROMATHERAPY, 2),
            lambda: warehouse.set(1, 50),
            lambda: warehouse.set_extra_modules(1),
            lambda: counts.record("1", inventory.ITEMS, "set", {"1": 1}),
        )
        for fn in outside_calls:
            with self.assertRaises(RuntimeError):
                fn()

        with w.transaction():
            with w.read_only_guard():
                with self.assertRaises(core.ReadOnlyViolationError):
                    needs.add(1, "tired", num.from_int(1))
                with self.assertRaises(core.ReadOnlyViolationError):
                    abilities.ability(1)[2] = 3
                with self.assertRaises(core.ReadOnlyViolationError):
                    economy.add_income(1)

    def test_dense_struct_initial_write_preserves_all_default_fields(
        self,
    ) -> None:
        """首次单字段写 needs、h_meters、fridge 时完整保留结构体默认键，并保持四位定点 Num 与夹紧语义"""
        w = self._fresh_world()
        with w.transaction():
            needs.add(
                1,
                "tired",
                num.from_ratio(1, 3),
                max=num.from_int(160),
                min=Num(0),
            )
            h_meters.add(
                1,
                "eja",
                num.from_ratio(5, 2),
                max=num.from_int(100),
                min=Num(0),
            )
            fridge.add(fridge.MILK, 1, 40)

        got_needs = needs.of(1)
        self.assertEqual(set(got_needs), set(needs.DEFAULT))
        self.assertEqual(got_needs["tired"], 3_333)
        self.assertEqual(got_needs["urine"], 0)
        self.assertEqual(hunger.get(1), 2_400_000)
        self.assertIs(type(got_needs["tired"]), int)
        self.assertEqual(needs.get(1, "tired"), 3_333)

        got_h = h_meters.of(1)
        self.assertEqual(set(got_h), set(h_meters.DEFAULT))
        self.assertEqual(got_h["eja"], 25_000)
        self.assertIs(type(got_h["eja"]), int)

        self.assertEqual(fridge.table(fridge.MILK), {1: 40})
        self.assertEqual(fridge.table(fridge.URINE), {})
        snap = w.to_game_state()
        self.assertEqual(needs.of(1, snap)["tired"], 3_333)
        self.assertEqual(hunger.get(1, snap), 2_400_000)
        self.assertEqual(h_meters.of(1, snap)["eja"], 25_000)
        self.assertEqual(fridge.table(fridge.MILK, snap), {1: 40})

        with w.transaction():
            tired_key = needs.KEYS["tired"]
            rev_before = w.table_rev(tired_key)
            needs.add(1, "tired", Num(-100_000), min=Num(0))
            self.assertEqual(needs.get(1, "tired"), 0)
            self.assertGreater(w.table_rev(tired_key), rev_before)
            rev_clamped = w.table_rev(tired_key)
            needs.add(1, "tired", Num(-10), min=Num(0))
            self.assertEqual(w.table_rev(tired_key), rev_clamped)

    def test_all_ten_domains_read_write_readonly_views_and_errors(self) -> None:
        """覆盖 10 个领域在 World、ReadOnlyWorldView 与 GameState 上的读写、夹紧与异常语义"""
        w = self._fresh_world()
        recipe_id = min(game_config.config_recipes)
        snack = cooking.create_food("0", recipe_id)
        snack.quality = 7
        with w.transaction():
            abilities.ability(1)[2] = 4
            abilities.ability(1).merge({3: 9, 2: 6})
            economy.add_income(30)
            economy.add_income(12)
            economy.open_shop("alpha")
            economy.set_supply_demand({3: 1.25})
            economy.add_traded(3, 50)
            economy.set_main_trader("t1", 1)
            economy.set_auto_trade(3, {"buy_on": True, "buy_stock": 20})
            fridge.add(fridge.URINE, 1, 15)
            h_meters.set(1, eja_max=500, semen=num.from_int(10))
            h_meters.set_shoot_position(3)
            inventory.set_item(1, 100, 98)
            inventory.add_item(1, 100, 5, max=99)
            inventory.put_food(1, snack)
            needs.set(1, hit=num.from_int(80), hit_max=100)
            needs.note_woken(1, 0)
            status.set(1, 0, num.from_int(5))
            status.add(1, 0, num.from_ratio(1, 3), max=num.from_int(30))
            status.setdefault(1, 0, num.from_int(99))
            status.setdefault(1, 4, num.from_int(2))
            tallies.add(tallies.FAVORABILITY, 250)
            tallies.set(tallies.AROMATHERAPY, 3)
            warehouse.set_all({1: 100, 31: 5})
            warehouse.add(1, -25)
            warehouse.ensure(31)
            warehouse.ensure(32)
            warehouse.set_extra_modules(2)

        ro = w.read_only_view()
        snap = w.to_game_state()
        for view in (None, w, ro, snap):
            self.assertEqual(abilities.ability(1, view).copy(), {2: 6, 3: 9})
            self.assertEqual(economy.income(view), 42)
            self.assertEqual(economy.shops_open(view), ("alpha",))
            self.assertEqual(economy.supply_demand(view), {3: 1.25})
            self.assertEqual(economy.traded_today(view), {3: 50})
            self.assertEqual(economy.main_traders(view), {"t1": 1})
            self.assertEqual(fridge.table(fridge.URINE, view), {1: 15})
            self.assertEqual(h_meters.of(1, view)["eja_max"], 500)
            self.assertEqual(h_meters.shoot_position(view), 3)
            self.assertEqual(inventory.items(1, view)[100], 99)
            self.assertEqual(
                list(inventory.clone_mutable_snapshot_foods(1, view)),
                [snack.uid],
            )
            self.assertEqual(needs.get(1, "hit", view), 800_000)
            self.assertEqual(status.of(1, view)[0], 53_333)
            self.assertEqual(status.of(1, view)[4], 20_000)
            self.assertEqual(tallies.get(tallies.FAVORABILITY, view), 250)
            self.assertEqual(tallies.get(tallies.AROMATHERAPY, view), 3)
            self.assertEqual(warehouse.amount(1, view), 75)
            self.assertEqual(warehouse.amount(32, view), 0)
            self.assertEqual(warehouse.extra_modules(view), 2)

        with w.transaction():
            self.assertEqual(needs.take_woken(1), 0)
            with self.assertRaises(KeyError):
                needs.take_woken(1)
            with self.assertRaises(KeyError):
                del abilities.ability(1)[999]
            with self.assertRaises(KeyError):
                status.add(1, 999, num.from_int(1))
            with self.assertRaises(KeyError):
                inventory.add_item(1, 999, 1)
            with self.assertRaises(KeyError):
                warehouse.add(999, 1)
            with self.assertRaises(KeyError):
                fridge.take(fridge.MILK, 999)
            self.assertEqual(fridge.take(fridge.URINE, 1), 15)
            self.assertEqual(inventory.take_food(1, snack.uid).uid, snack.uid)
            inventory.drop_item(1, 100)
            self.assertNotIn(100, inventory.items(1))

    def test_offstage_character_reads_and_writes(self) -> None:
        """离场角色（roster.offstage）上的 abilities、needs、h_meters、inventory、status 读写与取回一致"""
        w = self._fresh_world()
        _store.park_character(w, "1")
        self.assertFalse(w.has_character("1"))

        with w.transaction():
            abilities.talent(1)[10] = 2
            needs.add(1, "tired", num.from_int(12))
            h_meters.set(1, semen_max=200, semen=num.from_int(40))
            inventory.set_item(1, 55, 7)
            status.set(1, 8, num.from_int(9))

        self.assertEqual(abilities.talent(1)[10], 2)
        self.assertEqual(needs.get(1, "tired"), 120_000)
        self.assertEqual(needs.of(1)["urine"], 0)
        self.assertEqual(hunger.get(1), 2_400_000)
        self.assertEqual(h_meters.of(1)["semen_max"], 200)
        self.assertEqual(h_meters.of(1)["semen"], 400_000)
        self.assertEqual(inventory.items(1)[55], 7)
        self.assertEqual(status.of(1)[8], 90_000)

        _store.unpark_character(w, "1")
        self.assertTrue(w.has_character("1"))
        self.assertEqual(abilities.talent(1)[10], 2)
        self.assertEqual(needs.get(1, "tired"), 120_000)
        self.assertEqual(h_meters.of(1)["semen"], 400_000)
        self.assertEqual(inventory.items(1)[55], 7)
        self.assertEqual(status.of(1)[8], 90_000)

    def test_pick_draft_rollback_and_replay_across_domains(self) -> None:
        """pick-draft 期间对各规则领域的修改在 end_pick_draft 完整回滚，replay_pick_draft 精确还原"""
        w = self._fresh_world()
        with w.transaction():
            abilities.ability(1)[1] = 2
            warehouse.set(1, 100)
            status.set(1, 0, num.from_int(5))

        with w.read_only_guard():
            draft = core.begin_pick_draft()
            abilities.ability(1)[1] = 8
            economy.add_income(77)
            fridge.add(fridge.MILK, 1, 25)
            h_meters.add(1, "eja", num.from_int(3))
            inventory.set_item(1, 100, 4)
            needs.add(1, "tired", num.from_int(5))
            status.add(1, 0, num.from_int(2))
            tallies.add(tallies.SEMEN, 12)
            warehouse.add(1, 50)
            self.assertEqual(abilities.ability(1)[1], 8)
            self.assertEqual(economy.income(), 77)
            self.assertEqual(warehouse.amount(1), 150)
            carried, interrupts = core.end_pick_draft(draft)

        self.assertEqual(abilities.ability(1)[1], 2)
        self.assertEqual(economy.income(), 0)
        self.assertEqual(fridge.table(fridge.MILK), {})
        self.assertEqual(h_meters.of(1)["eja"], 0)
        self.assertNotIn(100, inventory.items(1))
        self.assertEqual(needs.get(1, "tired"), 0)
        self.assertEqual(status.of(1)[0], 50_000)
        self.assertEqual(tallies.get(tallies.SEMEN), 0)
        self.assertEqual(warehouse.amount(1), 100)
        self.assertEqual(interrupts, ())
        self.assertGreater(len(carried), 0)

        with w.transaction():
            core.replay_pick_draft(carried)

        self.assertEqual(abilities.ability(1)[1], 8)
        self.assertEqual(economy.income(), 77)
        self.assertEqual(fridge.table(fridge.MILK), {1: 25})
        self.assertEqual(h_meters.of(1)["eja"], 30_000)
        self.assertEqual(inventory.items(1)[100], 4)
        self.assertEqual(needs.get(1, "tired"), 50_000)
        self.assertEqual(status.of(1)[0], 70_000)
        self.assertEqual(tallies.get(tallies.SEMEN), 12)
        self.assertEqual(warehouse.amount(1), 150)

    def test_outside_step_auto_commit_counts_and_struct_setters(self) -> None:
        """auto_commit_outside_step 对 counts.record 与 needs/h_meters.set 生效且守卫不弱化"""
        w = self._fresh_world()
        saved_store = {
            attr: getattr(_store, attr)
            for attr in (
                "put",
                "set_field",
                "delete_field",
                "set_family_entry",
                "delete_family_entry",
                "delete_table",
            )
        }

        saved_roster = {
            attr: getattr(roster, attr)
            for attr in ("add_character", "remove_character", "forget")
        }

        def restore_store() -> None:
            for attr, fn in saved_store.items():
                setattr(_store, attr, fn)
            for attr, fn in saved_roster.items():
                setattr(roster, attr, fn)

        self.addCleanup(restore_store)
        kernel_project.auto_commit_outside_step(
            outside_step_keys() | {*needs.ALL_KEYS, h_meters.KEY}
        )

        status.set(1, 0, num.from_int(5))
        status.add(1, 0, num.from_int(3))
        inventory.set_item(1, 100, 4)
        inventory.add_item(1, 100, 2)
        inventory.drop_item(1, 100)
        needs.set(1, tired=num.from_int(12))
        h_meters.set(1, eja=num.from_int(7))

        self.assertEqual(status.of(1)[0], 80_000)
        self.assertNotIn(100, inventory.items(1))
        self.assertEqual(needs.get(1, "tired"), 120_000)
        self.assertEqual(h_meters.of(1)["eja"], 70_000)

        with kernel_project.stepping():
            with self.assertRaises(RuntimeError):
                status.add(1, 0, num.from_int(1))
            with self.assertRaises(RuntimeError):
                needs.set(1, tired=num.from_int(1))
            with self.assertRaises(RuntimeError):
                h_meters.set(1, eja=num.from_int(1))

        with self.assertRaises(RuntimeError):
            tallies.add(tallies.SEMEN, 5)

        with w.read_only_guard():
            with self.assertRaises(core.ReadOnlyViolationError):
                status.add(1, 0, num.from_int(1))
            with self.assertRaises(core.ReadOnlyViolationError):
                needs.set(1, tired=num.from_int(1))
            with self.assertRaises(core.ReadOnlyViolationError):
                h_meters.set(1, eja=num.from_int(1))
