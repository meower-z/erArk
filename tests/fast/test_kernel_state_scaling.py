# -*- coding: UTF-8 -*-
"""
内核持久化状态映射语义与规模缩放回归测试
========================================
- GameState.characters、GameState.data 与 Character.data 均为不可变 immutables.Map，
  支持结构共享、值相等与可哈希（叶子可哈希时），写入旧快照不会受影响，失败回滚保持原状态。
- StateBatch 单步批量提交对 K 条修改仅按改动条目数分配节点，未触碰角色与键保持对象同一性。
- 规模回归锁：对比 N=20 与 N=200（及 N=500）角色下的单步提交内存分配与 CPU 耗时，
  验证步骤提交随角色数 N 呈亚线性 / O(delta) 增长，防止未来回退为整表复制。
- 离场表持久化提交：对比 20 名与 200 名离场角色下单人离场写入的内存分配，验证呈亚线性。
"""

import statistics
import time
import tracemalloc
from dataclasses import replace
from types import MappingProxyType
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import abilities, identity, status
from plugins import working_buffer as working
from tests.fast.kernel_toys import KernelTestCase, Toy


def _build_world(
    n_chars: int, n_keys: int = 38, n_global: int = 51
) -> core.GameState:
    char_data = Map({f"k{i}": i for i in range(n_keys)})
    chars_mut = core.EMPTY_CHARACTERS.mutate()
    for cid in range(n_chars):
        who = str(cid)
        chars_mut[who] = core.Character(
            core.Action(who, core.idle.name, None, 0, 100),
            char_data,
        )
    global_data = Map({f"g{i}": i for i in range(n_global)})
    return core.GameState(0, chars_mut.finish(), global_data)


def _measure_round_alloc(
    base: core.GameState, effects: core.Effects, rounds: int
) -> int:
    _ = core.preview(base, effects)
    kept: list[core.GameState] = []
    tracemalloc.start()
    try:
        before_current, _ = tracemalloc.get_traced_memory()
        acc = 0
        for _ in range(rounds):
            after = core.preview(base, effects)
            kept.append(after)
            val = core.value(after, "0", "k9")
            assert isinstance(val, int)
            acc += val
        after_current, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert acc == rounds * 10 and len(kept) == rounds
    return after_current - before_current


def _measure_round_cpu(
    base: core.GameState, effects: core.Effects, rounds: int
) -> float:
    t0 = time.process_time()
    acc = 0
    for _ in range(rounds):
        after = core.preview(base, effects)
        val = core.value(after, "0", "k9")
        assert isinstance(val, int)
        acc += val
    elapsed = time.process_time() - t0
    assert acc == rounds * 10
    return elapsed


def _seed_offstage_world(
    n_offstage: int, keys_per_char: int = 16
) -> tuple[core.GameState, str]:
    keys = [f"test.scaling.off.k{i}" for i in range(keys_per_char)]
    base = _build_world(10, n_keys=8, n_global=8)
    with working.based_on(base) as seed_buf:
        for cid in range(1000, 1000 + n_offstage):
            who = str(cid)
            for idx, key in enumerate(keys):
                working.put(who, key, cid + idx)
        seeded = core.preview(base, seed_buf.effects())
    return seeded, keys[0]


def _measure_offstage_commit(
    seeded: core.GameState, key: str, alloc_rounds: int, cpu_rounds: int
) -> tuple[int, float]:
    with working.based_on(seeded) as warm:
        working.put("1000", key, 0)
        _ = core.preview(seeded, warm.effects())
    kept: list[core.GameState] = []
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        acc = 0
        for i in range(alloc_rounds):
            with working.based_on(seeded) as buf:
                working.put("1000", key, i + 1)
                after = core.preview(seeded, buf.effects())
                kept.append(after)
                val = working.get("1000", key, after)
                assert isinstance(val, int)
                acc += val
        after_current, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert acc == alloc_rounds * (alloc_rounds + 1) // 2
    assert len(kept) == alloc_rounds

    t0 = time.process_time()
    acc = 0
    for i in range(cpu_rounds):
        with working.based_on(seeded) as buf:
            working.put("1000", key, i + 1)
            after = core.preview(seeded, buf.effects())
            val = working.get("1000", key, after)
            assert isinstance(val, int)
            acc += val
    elapsed = time.process_time() - t0
    assert acc == cpu_rounds * (cpu_rounds + 1) // 2
    return after_current - before, elapsed


class PersistentStateSemanticsTest(KernelTestCase):
    """持久化状态不可变性、结构共享、哈希与回滚语义"""

    def test_state_maps_are_persistent_and_immutable(self) -> None:
        """角色表、全局数据与角色数据均为 immutables.Map 且拒绝原地赋值"""
        state = _build_world(5, n_keys=6, n_global=6)
        self.assertTrue(kernel_state.is_characters_map(state.characters))
        self.assertTrue(kernel_state.is_persistent_map(state.data))
        self.assertTrue(
            kernel_state.is_persistent_map(state.characters["0"].data)
        )
        for mapping in (
            state.characters,
            state.data,
            state.characters["0"].data,
        ):
            bad: Any = mapping
            with self.assertRaises(TypeError):
                bad["x"] = 1

    def test_structural_sharing_and_hash_equality(self) -> None:
        """单步修改一名角色后，其余角色与未改键均共享原对象，且等价状态可哈希相等"""
        state = _build_world(20, n_keys=10, n_global=10)
        effects = (
            core.StateChange("0", "k0", 0, 99),
            core.StateChange("0", "k1", 1, 100),
            core.StateChange(None, "g0", 0, 42),
        )
        after = core.preview(state, effects)
        self.assertEqual(core.value(state, "0", "k0"), 0)
        self.assertEqual(core.value(after, "0", "k0"), 99)
        self.assertEqual(core.value(after, None, "g0"), 42)
        for cid in range(1, 20):
            who = str(cid)
            self.assertTrue(
                kernel_state.same_character(
                    after.characters[who], state.characters[who]
                )
            )
        rebuilt = core.with_value(
            core.with_value(
                core.with_value(state, "0", "k0", 99), "0", "k1", 100
            ),
            None,
            "g0",
            42,
        )
        self.assertEqual(after, rebuilt)
        self.assertEqual(hash(after), hash(rebuilt))

    def test_failed_batch_leaves_original_state_intact(self) -> None:
        """批次中途 StateChange 失败抛错时，原状态完全不受影响"""
        state = _build_world(10, n_keys=6, n_global=6)
        bad_effects = (
            core.StateChange("0", "k0", 0, 1),
            core.StateChange("1", "k1", 999, 2),
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.preview(state, bad_effects)
        self.assertEqual(core.value(state, "0", "k0"), 0)
        self.assertEqual(core.value(state, "1", "k1"), 1)

    def test_step_tie_breaker_uses_char_key_lex_order(self) -> None:
        """多名角色同时到期时，按角色键字符串字典序稳定决出先后，与构造顺序无关"""
        toy = Toy()
        picked: list[str] = []

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            picked.append(who)
            return core.Intercept(core.new_action(work, who, 10))

        chars = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, 0, 0)
                )
                for who in ("9", "10", "2", "0")
            }
        )
        self.start(core.GameState(0, chars), toy)
        for _ in range(4):
            core.step()
        self.assertEqual(picked, ["0", "10", "2", "9"])

    def test_reconcile_normalizes_mapping_proxy_offstage_to_map(self) -> None:
        """working.reconcile 搬移在编子表、保留有身份离场子表、丢弃无身份项并拒绝双处重复键"""
        base = _build_world(1, n_keys=1, n_global=1)
        record: core.JSON = {
            "name": "干员",
            "sex": 0,
            "talk_size": 0,
            "text_color": "",
            "birthday": (1, 1, 1),
            "adv": 0,
            "profession": 0,
            "race": 0,
            "token_text": "",
        }
        with_id = core.with_value(
            base, None, identity.KEY, {"0": record, "7": record}
        )
        non_empty = replace(
            with_id,
            data=with_id.data.set(
                working.OFFSTAGE,
                MappingProxyType(
                    {
                        "0": MappingProxyType(
                            {
                                abilities.TALENT: MappingProxyType({"5": 2}),
                                "note": "moved",
                            }
                        ),
                        "7": MappingProxyType(
                            {
                                status.KEY: MappingProxyType({"0": 3}),
                                "k": 1,
                            }
                        ),
                        "99": MappingProxyType({"drop": True}),
                    }
                ),
            ),
        )
        reconciled = working.reconcile(non_empty)
        active_talent = core.value(reconciled, "0", abilities.TALENT)
        self.assertIs(type(active_talent), kernel_state.PersistentMap)
        assert kernel_state.is_persistent_map(active_talent)
        self.assertEqual(dict(active_talent), {"5": 2})
        self.assertEqual(core.value(reconciled, "0", "note"), "moved")
        offstage = core.value(reconciled, None, working.OFFSTAGE)
        self.assertIs(type(offstage), kernel_state.PersistentMap)
        assert kernel_state.is_persistent_map(offstage)
        self.assertEqual(set(offstage), {"7"})
        entry = offstage["7"]
        self.assertIs(type(entry), kernel_state.PersistentMap)
        assert kernel_state.is_persistent_map(entry)
        parked_status = entry[status.KEY]
        self.assertIs(type(parked_status), kernel_state.PersistentMap)
        assert kernel_state.is_persistent_map(parked_status)
        self.assertEqual((dict(parked_status), entry["k"]), ({"0": 3}, 1))

        duplicate = replace(
            with_id,
            data=with_id.data.set(
                working.OFFSTAGE,
                MappingProxyType({"0": MappingProxyType({"k0": 99})}),
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "in two places"):
            working.reconcile(duplicate)

        empty_proxy = replace(
            with_id,
            data=with_id.data.set(working.OFFSTAGE, MappingProxyType({})),
        )
        reconciled_empty = working.reconcile(empty_proxy)
        self.assertIs(
            type(core.value(reconciled_empty, None, working.OFFSTAGE)),
            kernel_state.PersistentMap,
        )


class StepCommitScalingTest(KernelTestCase):
    """步骤提交规模回归锁：验证单步提交不随总角色数 N 线性退化"""

    def test_single_character_round_scales_sublinearly_with_roster_size(
        self,
    ) -> None:
        """20 人与 200 人（10 倍规模）执行相同 10 条修改批次，单步分配与耗时比均远低于线性"""
        effects = tuple(
            core.StateChange("0", f"k{i}", i, i + 1) for i in range(10)
        )
        small = _build_world(20)
        large = _build_world(200)
        alloc_small = _measure_round_alloc(small, effects, 200)
        alloc_large = _measure_round_alloc(large, effects, 200)
        cpu_small_runs: list[float] = []
        cpu_large_runs: list[float] = []
        for _ in range(3):
            cpu_small_runs.append(_measure_round_cpu(small, effects, 120))
            cpu_large_runs.append(_measure_round_cpu(large, effects, 120))
        cpu_small = statistics.median(cpu_small_runs)
        cpu_large = statistics.median(cpu_large_runs)
        self.assertLess(
            alloc_large / max(alloc_small, 1),
            2.5,
            f"alloc ratio too high: small={alloc_small}, large={alloc_large}",
        )
        self.assertLess(
            cpu_large / max(cpu_small, 1e-6),
            3.0,
            f"cpu ratio too high: small={cpu_small:.6f}s, large={cpu_large:.6f}s",
        )

    def test_offstage_single_character_commit_scales_sublinearly(self) -> None:
        """20 名与 359 名离场角色（每人 16 键）下单人写入提交，分配与 CPU 耗时均保持 O(1)"""
        self.enterContext(mock.patch.dict(working._keys))
        for i in range(16):
            working.register(f"test.scaling.off.k{i}", 0)
        seeded_small, key = _seed_offstage_world(20, keys_per_char=16)
        seeded_large, _ = _seed_offstage_world(359, keys_per_char=16)
        alloc_small, _ = _measure_offstage_commit(seeded_small, key, 40, 1)
        alloc_large, _ = _measure_offstage_commit(seeded_large, key, 40, 1)
        cpu_small_runs: list[float] = []
        cpu_large_runs: list[float] = []
        for _ in range(3):
            _, c_s = _measure_offstage_commit(seeded_small, key, 1, 80)
            _, c_l = _measure_offstage_commit(seeded_large, key, 1, 80)
            cpu_small_runs.append(c_s)
            cpu_large_runs.append(c_l)
        cpu_small = statistics.median(cpu_small_runs)
        cpu_large = statistics.median(cpu_large_runs)
        self.assertLess(
            alloc_large / max(alloc_small, 1),
            2.5,
            f"offstage alloc ratio too high: small={alloc_small}, large={alloc_large}",
        )
        self.assertLess(
            cpu_large / max(cpu_small, 1e-6),
            3.0,
            f"offstage cpu ratio too high: small={cpu_small:.6f}s, large={cpu_large:.6f}s",
        )

    def test_verified_nested_map_commit_is_o1(self) -> None:
        """经 MapBatch 更新 359 项嵌套持久化 Map 中的单键后提交，CPU 与 20 项相比保持 O(1)"""

        def _build_nested(
            n: int,
        ) -> tuple[core.GameState, kernel_state.StateData]:
            outer = kernel_state.MapBatch()
            for idx in range(n):
                inner = kernel_state.MapBatch()
                for k in range(16):
                    inner[f"f{k}"] = idx + k
                outer[str(idx)] = inner.finish()
            nested = outer.finish()
            return (
                core.with_value(_build_world(2, 2, 2), None, "idx", nested),
                nested,
            )

        state_s, map_s = _build_nested(20)
        state_l, map_l = _build_nested(359)

        def _time_updates(
            state: core.GameState, base_map: kernel_state.StateData, rounds: int
        ) -> float:
            t0 = time.process_time()
            for i in range(rounds):
                inner = kernel_state.MapBatch(
                    base_map["0"]
                    if kernel_state.is_persistent_map(base_map["0"])
                    else {}
                )
                inner["f0"] = i + 1
                outer = kernel_state.MapBatch(base_map)
                outer["0"] = inner.finish()
                updated = core.with_value(state, None, "idx", outer.finish())
                stored = core.value(updated, None, "idx")
                assert kernel_state.is_persistent_map(stored)
                assert kernel_state.same_map(stored["1"], base_map["1"])
            return time.process_time() - t0

        cpu_s = statistics.median(
            _time_updates(state_s, map_s, 120) for _ in range(3)
        )
        cpu_l = statistics.median(
            _time_updates(state_l, map_l, 120) for _ in range(3)
        )
        self.assertLess(
            cpu_l / max(cpu_s, 1e-6),
            3.0,
            f"nested map cpu ratio too high: small={cpu_s:.6f}s, large={cpu_l:.6f}s",
        )
