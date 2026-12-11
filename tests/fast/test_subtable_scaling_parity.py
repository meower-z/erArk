"""
持久化领域子表规模缩放、零重放与存档往返等价测试
================================================
- 单键修改与提交的 CPU 耗时与内存分配在 N=20 与 N=250 键规模下呈亚线性 O(log N) 增长，
  覆盖 abilities.talent、body.status 与 inventory.items 三张热点子表。
- 全部已迁移规则键写入期仅折叠一次，提交期发 commit 效果且 fold 零重放。
- 无操作写入短路不递增 revision、不产出效果；真实改动照常提交并保持定点数 int 类型。
- abilities.copy_tables 直接共享持久化 Map 引用，修改目标不影响源角色。
- 全部已迁移子表经 kernel_state.encode/decode 与 working.reconcile 往返后保持精确等价与 Map 类型。
"""

import json
import statistics
import time
import tracemalloc
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Core import num
from Script.Kernel import core, state as kernel_state_mod
from Script.Modules.domains import abilities, body_manage, economy, flags
from Script.Modules.domains import fridge, h_meters, identity, inventory
from Script.Modules.domains import needs, status, tallies, warehouse
from plugins import working_buffer as working
from Script.Modules.save_load import kernel_state
from tests.fast.kernel_toys import KernelTestCase

_CHAR_MAP_KEYS = (
    status.KEY,
    inventory.ITEMS,
    abilities.TALENT,
    needs.KEY,
    h_meters.KEY,
    flags.KEY,
    body_manage.KEY,
)
""" 角色数据中已迁移为持久化 Map 的代表键 """
_GLOBAL_MAP_KEYS = (
    needs.NOISE,
    tallies.KEY,
    economy.TRADED,
    economy.SUPPLY,
    economy.TRADERS,
    economy.AUTO_TRADE,
    economy.SHELVES,
    warehouse.KEY,
    fridge.KEY,
)
""" 全局数据中已迁移为持久化 Map 的代表键 """
_RULE_KEYS = (
    status.KEY,
    inventory.ITEMS,
    *abilities.PICKLED.values(),
    needs.KEY,
    h_meters.KEY,
    tallies.KEY,
    economy.INCOME,
    economy.TRADED,
    warehouse.KEY,
    fridge.KEY,
)
""" 本测试验证零重放与无操作短路的全部规则键 """


def _base_state(n_keys: int) -> core.GameState:
    table = kernel_state_mod.frozen_data({str(i): i for i in range(n_keys)})
    char_data = kernel_state_mod.frozen_data(
        {abilities.TALENT: table, status.KEY: table, inventory.ITEMS: table}
    )
    chars = Map(
        {
            who: core.Character(
                core.Action(who, core.idle.name, None, 0, 100),
                char_data if who == "1" else core.EMPTY_DATA,
            )
            for who in ("0", "1")
        }
    )
    return core.GameState(0, chars, core.EMPTY_DATA)


def _run_rounds(
    base: core.GameState,
    key: str,
    write_fn: Callable[[int], None],
    rounds: int,
    kept: list[core.GameState] | None = None,
) -> None:
    acc = 0
    for idx in range(1, rounds + 1):
        with working.based_on(base) as buf:
            write_fn(idx)
            after = core.preview(base, buf.effects())
            if kept is not None:
                kept.append(after)
            acc += cast(Mapping[str, int], core.value(after, "1", key))["0"]
    assert acc == rounds * (rounds + 1) // 2


def _measure_alloc(
    base: core.GameState, key: str, write_fn: Callable[[int], None], rounds: int
) -> int:
    _run_rounds(base, key, write_fn, 1)
    kept: list[core.GameState] = []
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        _run_rounds(base, key, write_fn, rounds, kept)
        after_mem, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(kept) == rounds
    return after_mem - before


def _measure_cpu(
    base: core.GameState, key: str, write_fn: Callable[[int], None], rounds: int
) -> float:
    t0 = time.process_time()
    _run_rounds(base, key, write_fn, rounds)
    return time.process_time() - t0


def _identity_record(name: str) -> core.JSON:
    return {
        "name": name,
        "sex": 0,
        "talk_size": 0,
        "text_color": "",
        "birthday": (1, 1, 1),
        "adv": 0,
        "profession": 0,
        "race": 0,
        "token_text": "",
    }


class SubtableScalingAndParityTest(KernelTestCase):
    """持久化子表缩放、零重放、短路、引用共享与存档往返等价测试"""

    def setUp(self) -> None:
        """载入工作集与全部待测领域模块"""
        super().setUp()
        core.load(
            (
                working,
                abilities,
                body_manage,
                economy,
                flags,
                fridge,
                h_meters,
                identity,
                inventory,
                needs,
                status,
                tallies,
                warehouse,
            )
        )

    def test_single_key_edit_and_commit_scales_sublinearly(self) -> None:
        """abilities.talent、body.status、inventory.items 在 N=20 与 N=250 下呈 O(log N)"""
        small, large = _base_state(20), _base_state(250)
        targets: tuple[tuple[str, Callable[[int], None]], ...] = (
            (abilities.TALENT, lambda v: abilities.talent(1).__setitem__(0, v)),
            (status.KEY, lambda v: status.set(1, 0, num.Num(v))),
            (inventory.ITEMS, lambda v: inventory.set_item(1, 0, v)),
        )
        for key, write_fn in targets:
            with self.subTest(key=key):
                alloc_s = _measure_alloc(small, key, write_fn, 60)
                alloc_l = _measure_alloc(large, key, write_fn, 60)
                pairs = [
                    (
                        _measure_cpu(small, key, write_fn, 40),
                        _measure_cpu(large, key, write_fn, 40),
                    )
                    for _ in range(5)
                ]
                cpu_s = statistics.median(small_t for small_t, _ in pairs)
                cpu_l = statistics.median(large_t for _, large_t in pairs)
                self.assertLess(alloc_l / max(alloc_s, 1), 2.5, key)
                self.assertLess(cpu_l / max(cpu_s, 1e-6), 3.0, key)
                with working.based_on(large) as buf:
                    write_fn(999)
                    after = core.preview(large, buf.effects())
                stored = core.value(after, "1", key)
                self.assertIs(type(stored), kernel_state_mod.PersistentMap)
                assert kernel_state_mod.is_persistent_map(stored)
                self.assertEqual((stored["0"], stored["249"]), (999, 249))

    def test_migrated_rules_fold_once_with_zero_flush_replay(self) -> None:
        """全部已迁移规则键每步写入仅折一次，套用期发 commit 效果且 fold 零重放"""
        base = core.with_value(
            _base_state(4),
            None,
            warehouse.KEY,
            kernel_state_mod.frozen_data({"1": 10}),
        )
        counts: dict[str, int] = dict.fromkeys(_RULE_KEYS, 0)
        patched: dict[str, Any] = {}
        for key in _RULE_KEYS:
            spec = working._keys[key]
            self.assertTrue(spec.direct_commit, key)
            assert spec.fold is not None

            def _make_spy(k: str, fn: working.Fold) -> working.Fold:
                def _spy(
                    old: core.JSON, op: str, operand: core.JSON
                ) -> core.JSON:
                    counts[k] += 1
                    return fn(old, op, operand)

                return _spy

            patched[key] = replace(spec, fold=_make_spy(key, spec.fold))

        with mock.patch.dict(working._keys, patched):
            with working.based_on(base) as buf:
                for step in (5, 2):
                    status.add(1, 0, num.Num(step))
                    inventory.add_item(1, 0, step)
                    needs.add(1, "tired", num.Num(step))
                    h_meters.add(1, "eja", num.Num(step))
                    tallies.add(tallies.SEMEN, step)
                    economy.add_income(step * 10)
                    economy.add_traded(1, step)
                    warehouse.add(1, step)
                    fridge.add(fridge.MILK, 1, step)
                    for key in abilities.PICKLED.values():
                        abilities.Table(1, key)[10] = step
                effects = buf.effects()

            for key in _RULE_KEYS:
                self.assertEqual(counts[key], 2, key)
            changes = [e for e in effects if isinstance(e, core.Change)]
            self.assertEqual(len(changes), len(_RULE_KEYS))
            self.assertTrue(all(ch.op == "commit" for ch in changes))
            after = core.preview(base, effects)
            for key in _RULE_KEYS:
                self.assertEqual(counts[key], 2, key)

        got = (
            status.of(1, after)[0],
            inventory.items(1, after)[0],
            abilities.talent(1, after)[10],
            needs.of(1, after)["tired"],
            h_meters.of(1, after)["eja"],
            tallies.get(tallies.SEMEN, after),
            economy.income(after),
            economy.traded_today(after)[1],
            warehouse.amount(1, after),
            fridge.table(fridge.MILK, after),
        )
        self.assertEqual(got, (7, 7, 2, 7, 7, 7, 70, 7, 17, {1: 7}))

    def test_noop_writes_skip_revision_and_preserve_type_sensitivity(
        self,
    ) -> None:
        """各领域无操作写入短路不递增 revision、不产出效果，数值类型变更照常提交"""
        base = _base_state(4)
        with working.based_on(base) as seed:
            warehouse.set(1, 10)
            fridge.add(fridge.MILK, 1, 20)
            flags.set(1, is_h=True)
            body_manage.set(1, 5, 1)
            tallies.set(tallies.SEMEN, 7)
            economy.set_income(12)
            economy.add_traded(1, 9)
            seeded = core.preview(base, seed.effects())

        keys = (*_RULE_KEYS, flags.KEY, body_manage.KEY)
        with working.based_on(seeded) as buf:
            rev_before = working.revision(*keys)
            status.add(1, 0, num.Num(0))
            status.set(1, 1, num.Num(1))
            status.replace(1, status.of(1))
            inventory.set_item(1, 1, 1)
            inventory.drop_item(1, 999)
            abilities.talent(1)[1] = 1
            needs.add(1, "tired", num.Num(0))
            needs.add(1, "tired", num.Num(-5), min=num.Num(0))
            h_meters.set(1, eja=num.Num(0))
            tallies.set(tallies.SEMEN, 7)
            economy.add_income(0)
            economy.add_traded(1, 0)
            warehouse.add(1, 0)
            fridge.add(fridge.MILK, 1, 0)
            flags.set(1, is_h=True)
            body_manage.set(1, 5, 1)
            self.assertEqual(working.revision(*keys), rev_before)
            self.assertEqual(buf.effects(), ())

            status.set(1, 0, num.from_ratio(1, 2))
            needs.set(1, tired=num.from_ratio(1, 2))
            effects = buf.effects()
        after = core.preview(seeded, effects)
        self.assertEqual(len(effects), 2)
        self.assertIs(type(status.of(1, after)[0]), int)
        self.assertIs(type(needs.of(1, after)["tired"]), int)
        self.assertEqual(status.of(1, after)[0], num.from_ratio(1, 2))
        self.assertEqual(needs.of(1, after)["tired"], num.from_ratio(1, 2))

    def test_abilities_copy_tables_shares_persistent_maps(self) -> None:
        """abilities.copy_tables 直接共享持久化 Map 引用，改写目标不影响源角色"""
        base = _base_state(20)
        with working.based_on(base) as seed:
            abilities.ability(1).replace({1: 2, 2: 4})
            abilities.experience(1).replace({3: 10})
            abilities.juel(1).replace({4: 20})
            seeded = core.preview(base, seed.effects())
        with working.based_on(seeded) as buf:
            abilities.copy_tables(1, 0)
            after = core.preview(seeded, buf.effects())
        for key in abilities.PICKLED.values():
            src = core.value(after, "1", key)
            dst = core.value(after, "0", key)
            self.assertTrue(kernel_state_mod.same_map(dst, src))
            self.assertIs(type(dst), kernel_state_mod.PersistentMap)
        with working.based_on(after) as buf:
            abilities.talent(0)[0] = 77
            diverged = core.preview(after, buf.effects())
        self.assertEqual(abilities.talent(0, diverged)[0], 77)
        self.assertEqual(abilities.talent(1, diverged)[0], 0)

    def test_save_load_round_trip_parity_for_map_subtables(self) -> None:
        """全部已迁移在编、离场与全局子表经编解码与 reconcile 往返后保持精确等价与 Map 类型"""
        base = core.with_value(
            _base_state(4),
            None,
            identity.KEY,
            {
                "0": _identity_record("博士"),
                "1": _identity_record("干员"),
                "7": _identity_record("离场干员"),
            },
        )
        with working.based_on(base) as buf:
            status.set(1, 0, num.from_ratio(1, 3))
            inventory.set_item(1, 2, 9)
            abilities.talent(1)[5] = 2
            needs.set(1, tired=num.from_ratio(5, 2))
            needs.note_woken(1, 0)
            h_meters.set(1, eja=num.from_ratio(7, 4), semen=num.from_int(12))
            tallies.add(tallies.SEMEN, 40)
            economy.add_income(88)
            economy.add_traded(1, 15)
            economy.set_supply_demand({1: 1.25})
            economy.set_main_trader("材料", 1)
            economy.set_auto_trade(1, {"buy_on": True, "buy_stock": 10})
            economy.stock(5, {"10": {"u2": 6, "u1": 4}, "2": {"u3": 5}})
            warehouse.set_all({1: 100, 4: 20})
            fridge.add(fridge.MILK, 1, 50)
            fridge.add(fridge.URINE, 1, 15)
            flags.set(1, is_h=True, is_follow=2)
            body_manage.set(1, 24, 1)
            status.set(7, 0, num.from_int(3))
            abilities.talent(7)[1] = 1
            saved = core.preview(base, buf.effects())

        raw = json.dumps(kernel_state.encode(saved), ensure_ascii=False)
        reconciled = working.reconcile(
            kernel_state.decode(json.loads(raw), tagged=True)
        )
        self.assertEqual(reconciled, saved)

        for who, key_set in (("1", _CHAR_MAP_KEYS), (None, _GLOBAL_MAP_KEYS)):
            for key in key_set:
                self.assertIs(
                    type(core.value(reconciled, who, key)),
                    kernel_state_mod.PersistentMap,
                    key,
                )

        fridge_raw = cast(
            Mapping[str, core.JSON], core.value(reconciled, None, fridge.KEY)
        )
        self.assertEqual(
            (type(fridge_raw[fridge.MILK]), type(fridge_raw[fridge.URINE])),
            (kernel_state_mod.PersistentMap, kernel_state_mod.PersistentMap),
        )
        shelf = economy.shelf(5, reconciled)
        self.assertTrue(kernel_state_mod.is_persistent_map(shelf))
        self.assertEqual(
            {r: dict(row) for r, row in shelf.items()},
            {"10": {"u2": 6, "u1": 4}, "2": {"u3": 5}},
        )
        self.assertEqual(
            (
                type(status.of(1, reconciled)[0]),
                type(needs.of(1, reconciled)["tired"]),
                type(h_meters.of(1, reconciled)["eja"]),
            ),
            (int, int, int),
        )
        self.assertEqual(
            (
                status.of(1, reconciled)[0],
                needs.of(1, reconciled)["tired"],
                h_meters.of(1, reconciled)["eja"],
            ),
            (num.from_ratio(1, 3), num.from_ratio(5, 2), num.from_ratio(7, 4)),
        )
        with working.based_on(reconciled) as post:
            abilities.talent(1)[5] = 3
            post_after = core.preview(reconciled, post.effects())
        self.assertEqual(abilities.talent(1, post_after)[5], 3)
