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

import time
import tracemalloc
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Modules.gameplay_resolution import working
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
) -> tuple[int, float]:
    _ = core.preview(base, effects)
    kept: list[core.GameState] = []
    tracemalloc.start()
    try:
        before_current, _ = tracemalloc.get_traced_memory()
        t0 = time.process_time()
        acc = 0
        for _ in range(rounds):
            after = core.preview(base, effects)
            kept.append(after)
            val = core.value(after, "0", "k9")
            assert isinstance(val, int)
            acc += val
        elapsed = time.process_time() - t0
        after_current, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert acc == rounds * 10 and len(kept) == rounds
    return after_current - before_current, elapsed


def _measure_offstage_alloc(n_offstage: int, rounds: int) -> int:
    key = "test.scaling.off"
    base = _build_world(10, n_keys=8, n_global=8)
    with working.based_on(base) as seed_buf:
        for cid in range(1000, 1000 + n_offstage):
            working.put(str(cid), key, cid)
        seeded = core.preview(base, seed_buf.effects())
    with working.based_on(seeded) as warm:
        working.put("1000", key, 0)
        _ = core.preview(seeded, warm.effects())
    kept: list[core.GameState] = []
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        acc = 0
        for i in range(rounds):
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
    assert acc == rounds * (rounds + 1) // 2 and len(kept) == rounds
    return after_current - before


class PersistentStateSemanticsTest(KernelTestCase):
    """持久化状态不可变性、结构共享、哈希与回滚语义"""

    def test_state_maps_are_persistent_and_immutable(self) -> None:
        """角色表、全局数据与角色数据均为 immutables.Map 且拒绝原地赋值"""
        state = _build_world(5, n_keys=6, n_global=6)
        self.assertIsInstance(state.characters, Map)
        self.assertIsInstance(state.data, Map)
        self.assertIsInstance(state.characters["0"].data, Map)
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
            self.assertIs(after.characters[who], state.characters[who])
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
        alloc_small, cpu_small = _measure_round_alloc(small, effects, 200)
        alloc_large, cpu_large = _measure_round_alloc(large, effects, 200)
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
        """20 名与 200 名离场角色下单人写入提交，分配开销不随离场总人数线性增长"""
        self.enterContext(mock.patch.dict(working._keys))
        working.register("test.scaling.off", 0)
        alloc_small = _measure_offstage_alloc(20, 40)
        alloc_large = _measure_offstage_alloc(200, 40)
        self.assertLess(
            alloc_large / max(alloc_small, 1),
            2.5,
            f"offstage alloc ratio too high: small={alloc_small}, large={alloc_large}",
        )
