# -*- coding: UTF-8 -*-
"""
角色的能力、经验、宝珠与素质表在内核状态里的读写
================================================
abilities.Table 的读写与同内容的 dict 相同。不在一步、玩家选择或缓冲区里写时报 RuntimeError。
不在花名册里的角色的表存在 roster.offstage 里，上了花名册后存在角色数据里。
旧存档角色对象上的四张表搬进内核状态，素质表去掉 Talent.csv 里没有的 6 与 7。
copy_tables 整张抄表，clear 换成空表，carry 交回的表经 carried 读回。
"""

from collections.abc import Mapping
from types import SimpleNamespace
from unittest import mock

from Script.Kernel import core
from Script.Modules.domains import abilities, roster
from Script.Modules.gameplay_resolution import working
from tests import kernel_data
from tests.fast.base import FastTestCase

NPC = 7
""" 测试用干员的角色id """


class TableTest(FastTestCase):
    """Table 的读写与同内容的 dict 相同，缓冲区之外的写入报错，表跟着角色存放"""

    def setUp(self) -> None:
        """玩家与一名干员，干员的能力表为 {1: 0, 2: 3}"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        with kernel_data.writing():
            abilities.ability(NPC).replace({1: 0, 2: 3})

    def test_reads_and_writes_match_a_dict(self) -> None:
        """
        对 Table 与 dict 做同一串 +=、setdefault、赋值与删除后，两者的内容、顺序、len、get 与 in 相同，
        缺键取值与删除报 KeyError。with 块结束后内核状态里的表与 dict 相同
        """
        expected = {1: 0, 2: 3}
        with kernel_data.writing():
            table = abilities.ability(NPC)
            for one in (table, expected):
                one[2] += 4
                one.setdefault(9, 5)
                one.setdefault(1, 8)
                one[3] = 1
                del one[1]
            self.assertEqual(table.copy(), expected)
            self.assertEqual(set(table), set(expected))
            self.assertEqual(len(table), len(expected))
            self.assertEqual(table.get(4, -1), expected.get(4, -1))
            self.assertIn(9, table)
            self.assertNotIn(1, table)
            with self.assertRaises(KeyError):
                table[1]
            with self.assertRaises(KeyError):
                del table[1]
        self.assertEqual(abilities.ability(NPC).copy(), expected)

    def test_merge_keeps_order_and_replace_swaps_whole(self) -> None:
        """merge 改已有项并加入新项，replace 换掉整张表"""
        with kernel_data.writing():
            abilities.ability(NPC).merge({5: 1, 2: 0})
        self.assertEqual(
            dict(abilities.ability(NPC).items()), {1: 0, 2: 0, 5: 1}
        )
        with kernel_data.writing():
            abilities.ability(NPC).replace({4: 4})
        self.assertEqual(abilities.ability(NPC).copy(), {4: 4})

    def test_write_outside_a_step_raises(self) -> None:
        """不在一步、玩家选择或缓冲区里写能力表报 RuntimeError，这张表不变"""
        with self.assertRaises(RuntimeError):
            abilities.ability(NPC)[1] = 1
        self.assertEqual(abilities.ability(NPC).copy(), {1: 0, 2: 3})

    def test_absent_table_reads_empty(self) -> None:
        """没写过表的角色读到空表，取值报 KeyError"""
        self.assertEqual(abilities.juel(NPC + 1).copy(), {})
        with self.assertRaises(KeyError):
            abilities.juel(NPC + 1)[0]

    def test_table_lives_with_the_character(self) -> None:
        """
        不在花名册里的角色的表存在 roster.offstage 里。
        角色上了花名册后，表存在角色数据里，键为编号的字符串，读到的表不变
        """
        kernel_data.put(roster.discard, NPC)
        offstage = core.value(core.state(), None, working.OFFSTAGE)
        assert isinstance(offstage, Mapping)
        tables = offstage[str(NPC)]
        assert isinstance(tables, Mapping)
        ability_off = tables[abilities.ABILITY]
        assert isinstance(ability_off, Mapping)
        self.assertEqual(dict(ability_off), {"1": 0, "2": 3})
        kernel_data.put(roster.add, NPC)
        held = core.state().characters[str(NPC)].data
        ability_on = held[abilities.ABILITY]
        assert isinstance(ability_on, Mapping)
        self.assertEqual(dict(ability_on), {"1": 0, "2": 3})
        self.assertEqual(abilities.ability(NPC).copy(), {1: 0, 2: 3})

    def test_lazy_views_skip_copy_and_read_once(self) -> None:
        """
        遍历 Table 与 keys/items/values 及成员检查均不调用 copy，
        对多条目表的单次迭代只读一次 working.get，且视图支持集合运算与相等比较
        """
        expected = {i: i * 10 for i in range(1, 21)}
        with kernel_data.writing():
            abilities.ability(NPC).replace(expected)
        table = abilities.ability(NPC)
        with mock.patch.object(
            abilities.Table,
            "copy",
            autospec=True,
            side_effect=abilities.Table.copy,
        ) as copied:
            self.assertEqual(set(table), set(expected))
            self.assertEqual(set(table.keys()), set(expected.keys()))
            self.assertEqual(dict(table.items()), expected)
            self.assertEqual(sorted(table.values()), sorted(expected.values()))
            self.assertEqual(table.keys(), expected.keys())
            self.assertEqual(table.items(), expected.items())
            self.assertEqual(table.keys() & {1, 99}, {1})
            self.assertEqual(table.items() & {(1, 10), (99, 0)}, {(1, 10)})
            self.assertIn(1, table)
            self.assertIn(1, table.keys())
            self.assertIn((1, 10), table.items())
            self.assertIn(10, table.values())
            self.assertNotIn(99, table)
            self.assertNotIn(99, table.keys())
            self.assertNotIn((99, 0), table.items())
            self.assertNotIn(999, table.values())
            it_keys = iter(table)
            first_key, second_key = next(it_keys), next(it_keys)
            self.assertIn(first_key, expected)
            self.assertIn(second_key, expected)
            self.assertNotEqual(first_key, second_key)
            first_k, first_v = next(iter(table.items()))
            self.assertEqual(expected[first_k], first_v)
            self.assertIn(next(iter(table.values())), expected.values())
            self.assertEqual(copied.call_count, 0)

        for read in (
            lambda: list(iter(table)),
            lambda: list(iter(table.keys())),
            lambda: list(iter(table.items())),
            lambda: list(iter(table.values())),
        ):
            with mock.patch.object(working, "get", wraps=working.get) as reads:
                read()
                self.assertEqual(reads.call_count, 1)

    def test_views_reflect_writes_and_survive_mutation_during_iteration(
        self,
    ) -> None:
        """
        keys/items/values 是实时视图，随后续写入更新，显式 copy 不受影响。
        迭代开始后在循环内增改或删除表项不报错，当次迭代按开始时的快照走完
        """
        table = abilities.ability(NPC)
        snap = table.copy()
        ks = table.keys()
        items = table.items()
        vals = table.values()
        with kernel_data.writing():
            table[9] = 5
            del table[1]
            self.assertEqual(snap, {1: 0, 2: 3})
            self.assertEqual(len(ks), 2)
            self.assertEqual(set(ks), {2, 9})
            self.assertEqual(dict(items), {2: 3, 9: 5})
            self.assertEqual(sorted(vals), [3, 5])

            seen_keys: list[int] = []
            for tid in table:
                seen_keys.append(tid)
                table[tid] += 10
                table[99] = 1
            self.assertEqual(set(seen_keys), {2, 9})
            self.assertEqual(table.copy(), {2: 13, 9: 15, 99: 1})

            seen_items: list[tuple[int, int]] = []
            for tid, val in table.items():
                seen_items.append((tid, val))
                del table[tid]
            self.assertEqual(dict(seen_items), {2: 13, 9: 15, 99: 1})
            self.assertEqual(table.copy(), {})

    def test_membership_rejects_non_int_and_bool_keys(self) -> None:
        """非整数键与布尔键不在 Table 及 keys/items 里，非二元组也不在 items 里"""
        table = abilities.ability(NPC)
        self.assertNotIn("1", table)
        self.assertNotIn("1", table.keys())
        self.assertNotIn(("1", 0), table.items())
        self.assertNotIn(True, table)
        self.assertNotIn(True, table.keys())
        self.assertNotIn((True, 0), table.items())
        self.assertNotIn(1, table.items())
        self.assertNotIn((1, 0, 0), table.items())
        self.assertNotIn((1, 999), table.items())
        self.assertIn((1, 0), table.items())
        self.assertIn(3, table.values())
        self.assertNotIn(999, table.values())


class FoldTest(FastTestCase):
    """fold 的三种操作"""

    def test_ops(self) -> None:
        """set 改已有项并加新项，drop 去掉项，replace 换成整张表，三者都不改原表。别的操作名报 ValueError"""
        old = {"1": 0, "2": 3}
        after_set = abilities.fold(old, "set", {"2": 5, "4": 1})
        assert isinstance(after_set, Mapping)
        self.assertEqual(dict(after_set), {"1": 0, "2": 5, "4": 1})
        after_drop = abilities.fold(old, "drop", ("1",))
        assert isinstance(after_drop, Mapping)
        self.assertEqual(dict(after_drop), {"2": 3})
        after_replace = abilities.fold(old, "replace", {"9": 9})
        assert isinstance(after_replace, Mapping)
        self.assertEqual(dict(after_replace), {"9": 9})
        self.assertEqual(old, {"1": 0, "2": 3})
        with self.assertRaises(ValueError):
            abilities.fold(old, "add", {})


class OldSaveTest(FastTestCase):
    """adopt_old_save 搬表，copy_tables、clear、carry 与 carried 读写内核状态里的表"""

    def test_adopt_moves_tables_and_drops_gone_talents(self) -> None:
        """
        带着四个属性的角色对象交出它们，表按角色id写进内核状态，素质表去掉 6 与 7，交回去掉的项数 2。
        不带这些属性的角色对象不变，它的素质表读到空表
        """
        old = SimpleNamespace(
            ability={1: 2},
            experience={3: 4},
            juel={5: 6},
            talent={6: 1, 7: 0, 8: 1},
        )
        new = SimpleNamespace(name="新角色")
        loaded = {"character_data": {NPC: old, NPC + 1: new}}
        with kernel_data.writing():
            dropped = abilities.adopt_old_save(loaded)
        self.assertEqual(dropped, 2)
        self.assertEqual(vars(old), {})
        self.assertEqual(vars(new), {"name": "新角色"})
        self.assertEqual(abilities.ability(NPC).copy(), {1: 2})
        self.assertEqual(abilities.experience(NPC).copy(), {3: 4})
        self.assertEqual(abilities.juel(NPC).copy(), {5: 6})
        self.assertEqual(abilities.talent(NPC).copy(), {8: 1})
        self.assertEqual(abilities.talent(NPC + 1).copy(), {})

    def test_copy_clear_and_carry(self) -> None:
        """
        copy_tables 把整张表抄给另一个角色。carry 交回的表经 carried 按 int 编号读回，没有的角色读到空表。
        clear 把四张表换成空表
        """
        with kernel_data.writing():
            abilities.talent(NPC).replace({1: 1})
            abilities.experience(NPC).replace({2: 30})
            abilities.copy_tables(NPC, NPC + 1)
        self.assertEqual(abilities.talent(NPC + 1).copy(), {1: 1})
        self.assertEqual(abilities.experience(NPC + 1).copy(), {2: 30})
        carried = abilities.carry([NPC, 0], core.state())
        self.assertEqual(abilities.carried(carried, NPC, "experience"), {2: 30})
        self.assertEqual(abilities.carried(carried, 99, "ability"), {})
        with kernel_data.writing():
            abilities.clear(NPC)
        for name in abilities.PICKLED:
            self.assertEqual(
                abilities.Table(NPC, abilities.PICKLED[name]).copy(), {}
            )
