"""
冰箱操作纯 JSON 携带与存档往返等价测试
======================================
- 玩家选择草稿中调用 fridge.take、clear、remap、drop 后随 Edit 行动提交，
  经 kernel_state.encode/decode 往返后整个 GameState 与 Edit.action_data 保持精确等价。
- 存档解码后的 Edit 携带条目在基线状态上重放，与原状态产生完全一致的持久化 Map 冰箱表。
- fridge.take 的携带载荷仅引用被取角色，不整表嵌入其余角色的库存。
- 无操作与异常分支（缺键 take、重复/缺键 drop、无变化 fold）保持短路与错误语义。
"""

import json
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import cast
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state_mod
from Script.Modules import persisted_values
from Script.Modules.domains import fridge
from Script.Modules.gameplay_resolution import edits, working
from Script.Modules.save_load import kernel_state
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _seed_fridge(
    base: core.GameState,
    milk: Mapping[int, int] | None = None,
    urine: Mapping[int, int] | None = None,
) -> core.GameState:
    """
    在基准状态上写入初始冰箱库存并返回新 GameState
    Keyword arguments:
    base -- 基准状态
    milk -- 初始母乳表（角色id到存量）
    urine -- 初始尿液表（角色id到存量）
    Return arguments:
    GameState -- 写入冰箱库存后的状态
    """
    with working.based_on(base) as buf:
        for cid, amount in (milk or {}).items():
            fridge.add(fridge.MILK, cid, amount)
        for cid, amount in (urine or {}).items():
            fridge.add(fridge.URINE, cid, amount)
        return core.preview(base, buf.effects())


def _round_trip(state: core.GameState) -> core.GameState:
    """
    将 GameState 经存档 JSON 编码、序列化与解码往返一次
    Keyword arguments:
    state -- 待编码的 GameState
    Return arguments:
    GameState -- 经 JSON 往返解码后的 GameState
    """
    raw = json.dumps(kernel_state.encode(state), ensure_ascii=False)
    return kernel_state.decode(json.loads(raw), tagged=True)


def _contains_map(value: object) -> bool:
    """
    递归检查给定结构中是否嵌入了 immutables.Map
    Keyword arguments:
    value -- 待检查的任意 JSON 值
    Return arguments:
    bool -- 含任意 immutables.Map 时为 True
    """
    if isinstance(value, Map):
        return True
    if isinstance(value, Mapping):
        return any(_contains_map(item) for item in value.values())
    if isinstance(value, tuple | list):
        return any(_contains_map(item) for item in value)
    return False


class FridgeJsonOpsTest(KernelTestCase):
    """验证冰箱草稿携带操作均为纯 JSON、支持存档往返等价与持久化 Map 存储"""

    def _run_fridge_edit(
        self,
        seed: core.GameState,
        mutate: Callable[[], object],
    ) -> tuple[core.GameState, core.Action]:
        """
        以 seed 为起点执行一次携带 mutate 写入的 0 分钟 Edit 步骤
        Keyword arguments:
        seed -- 起始状态（玩家 "0" 已到期可行动）
        mutate -- 在玩家选择草稿中执行的冰箱写操作
        Return arguments:
        tuple[core.GameState, core.Action] -- 提交后的状态与角色 "0" 上的冻结 Edit 行动
        """
        picker = Toy()

        @picker.input_hook(core.pick_next_action)
        def _pick(_who: str) -> core.Intercept[core.Action]:
            buf = working.open_pick()
            mutate()
            carried, interrupts = working.finish_pick(buf)
            return core.Intercept(
                edits.edit_action("fridge", interrupts, carried)
            )

        core.load((working, edits, fridge, picker.module))
        core.reset_state(seed)
        core.step()
        after = core.state()
        return after, after.characters["0"].action

    def test_edit_carrying_fridge_ops_round_trips_identically(self) -> None:
        """take、clear、remap、drop 随 Edit 携带后经存档编解码往返与原状态精确相等"""
        cases: tuple[
            tuple[str, Callable[[], object], dict[int, int], dict[int, int]],
            ...,
        ] = (
            (
                "take",
                lambda: fridge.take(fridge.MILK, 1),
                {2: 45},
                {1: 10, 2: 20},
            ),
            (
                "clear",
                lambda: fridge.clear(fridge.MILK),
                {},
                {1: 10, 2: 20},
            ),
            (
                "remap",
                lambda: fridge.remap({1: 7}),
                {2: 45, 7: 120},
                {2: 20, 7: 10},
            ),
            (
                "drop",
                lambda: fridge.drop({1}),
                {2: 45},
                {2: 20},
            ),
            (
                "add",
                lambda: fridge.add(fridge.MILK, 3, 60),
                {1: 120, 2: 45, 3: 60},
                {1: 10, 2: 20},
            ),
        )
        base = _seed_fridge(
            game(10, {"0": 10, "1": 100}),
            milk={1: 120, 2: 45},
            urine={1: 10, 2: 20},
        )
        for name, mutate, want_milk, want_urine in cases:
            with self.subTest(op=name):
                saved, act = self._run_fridge_edit(base, mutate)
                decoded = _round_trip(saved)
                self.assertEqual(decoded.characters["0"].action, act)
                self.assertEqual(decoded, saved)
                self.assertFalse(_contains_map(act.action_data), name)
                self.assertEqual(fridge.table(fridge.MILK, decoded), want_milk)
                self.assertEqual(
                    fridge.table(fridge.URINE, decoded), want_urine
                )
                raw = cast(
                    Mapping[str, core.JSON],
                    core.value(saved, None, fridge.KEY),
                )
                self.assertIs(type(raw), Map)
                self.assertEqual(
                    (type(raw[fridge.MILK]), type(raw[fridge.URINE])),
                    (Map, Map),
                )

                decoded_data = cast(
                    Mapping[str, core.JSON],
                    decoded.characters["0"].action.action_data,
                )
                with working.based_on(base) as replay_buf:
                    working.replay(
                        cast(tuple[core.JSON, ...], decoded_data["effects"]),
                        cast(tuple[str, ...], decoded_data["interrupts"]),
                    )
                    replayed = core.preview(base, replay_buf.effects())
                self.assertEqual(
                    core.value(replayed, None, fridge.KEY),
                    core.value(saved, None, fridge.KEY),
                )

    def test_take_payload_does_not_embed_remaining_fridge_entries(self) -> None:
        """大表上执行 fridge.take 时，Edit 携带载荷仅含目标键而不嵌入其余库存"""
        stock = {cid: cid * 10 for cid in range(1, 21)}
        base = _seed_fridge(game(10, {"0": 10}), milk=stock)
        saved, act = self._run_fridge_edit(
            base, lambda: fridge.take(fridge.MILK, 1)
        )
        serialized = json.dumps(
            kernel_state.encode(saved)["characters"]["0"]["action"][
                "action_data"
            ],
            ensure_ascii=False,
        )
        self.assertNotIn('"20"', serialized)
        self.assertNotIn('"15"', serialized)
        self.assertNotIn(1, fridge.table(fridge.MILK, saved))
        self.assertEqual(len(fridge.table(fridge.MILK, saved)), 19)
        self.assertEqual(_round_trip(saved), saved)

    def test_take_missing_and_drop_edge_cases(self) -> None:
        """缺失角色 take 报 KeyError 且不记操作，drop 去重计数且空命中短路"""
        base = _seed_fridge(
            game(10, {"0": 10}),
            milk={1: 120, 2: 45},
            urine={1: 10},
        )
        core.load((working, fridge))
        with working.based_on(base) as buf:
            rev = working.revision(fridge.KEY)
            with self.assertRaises(KeyError):
                fridge.take(fridge.MILK, 99)
            self.assertEqual(fridge.drop([99, 100]), 0)
            self.assertEqual(working.revision(fridge.KEY), rev)
            self.assertEqual(buf.effects(), ())
            self.assertEqual(fridge.drop([1, 1]), 2)
            after = core.preview(base, buf.effects())
        self.assertEqual(fridge.table(fridge.MILK, after), {2: 45})
        self.assertEqual(fridge.table(fridge.URINE, after), {})
        stored = core.value(after, None, fridge.KEY)
        self.assertIs(
            fridge.fold(stored, "set", {fridge.MILK: {"2": 45}}),
            stored,
        )
        with self.assertRaises(ValueError):
            fridge.fold(stored, "unknown", {})

    def test_fridge_normalizer_fast_path_compat_and_validation(self) -> None:
        """已校验完整/稀疏/空冰箱 O(1) 复用且不建 MapBatch，混合/旧槽位/未校验 Map 均正确归一化"""
        milk = kernel_state_mod.frozen_data({"1": 10})
        urine = kernel_state_mod.frozen_data({"2": 20})
        full = kernel_state_mod.frozen_data(
            {fridge.MILK: milk, fridge.URINE: urine}
        )
        sparse = kernel_state_mod.frozen_data({fridge.MILK: milk})
        empty = kernel_state_mod.EMPTY_DATA

        with mock.patch.object(
            kernel_state_mod,
            "MapBatch",
            side_effect=AssertionError("unexpected MapBatch"),
        ):
            for name, table in (
                ("full", full),
                ("sparse", sparse),
                ("empty", empty),
            ):
                with self.subTest(fast_path=name):
                    self.assertIs(
                        persisted_values.normalize(fridge.KEY, table), table
                    )
            unverified_valid = Map({fridge.MILK: Map({"1": 10})})
            checked = persisted_values.normalize(fridge.KEY, unverified_valid)
            self.assertIs(type(checked), Map)
            assert isinstance(checked, Map)
            self.assertTrue(kernel_state_mod._is_verified_map(checked))
            self.assertTrue(
                kernel_state_mod._is_verified_map(checked[fridge.MILK])
            )
            with self.assertRaises(TypeError):
                persisted_values.normalize(
                    fridge.KEY, cast(core.JSON, Map({fridge.MILK: Map({0: 1})}))
                )

        mixed_cases: tuple[tuple[str, core.JSON], ...] = (
            (
                "map outer mixed child",
                Map(
                    {
                        fridge.MILK: milk,
                        fridge.URINE: MappingProxyType({"2": 5}),
                    }
                ),
            ),
            (
                "proxy outer mixed child",
                MappingProxyType(
                    {
                        fridge.MILK: milk,
                        fridge.URINE: MappingProxyType({"2": 5}),
                    }
                ),
            ),
        )
        for name, raw in mixed_cases:
            with self.subTest(mixed=name):
                res = persisted_values.normalize(fridge.KEY, raw)
                self.assertIs(type(res), Map)
                assert isinstance(res, Map)
                self.assertTrue(kernel_state_mod._is_verified_map(res))
                self.assertIs(res[fridge.MILK], milk)
                got_urine = res[fridge.URINE]
                self.assertIs(type(got_urine), Map)
                assert isinstance(got_urine, Map)
                self.assertTrue(kernel_state_mod._is_verified_map(got_urine))
                self.assertEqual(dict(got_urine), {"2": 5})

        legacy = MappingProxyType(
            {
                fridge.MILK: milk,
                "legacy_slot": MappingProxyType({"3": 7}),
                "note": 9,
            }
        )
        got_legacy = persisted_values.normalize(fridge.KEY, legacy)
        self.assertIs(type(got_legacy), Map)
        assert isinstance(got_legacy, Map)
        self.assertIs(got_legacy[fridge.MILK], milk)
        got_slot = got_legacy["legacy_slot"]
        self.assertIs(type(got_slot), Map)
        assert isinstance(got_slot, Map)
        self.assertTrue(kernel_state_mod._is_verified_map(got_slot))
        self.assertEqual(dict(got_slot), {"3": 7})
        self.assertEqual(got_legacy["note"], 9)

        self.assertIsNone(persisted_values.normalize(fridge.KEY, None))
        self.assertEqual(persisted_values.normalize(fridge.KEY, 42), 42)

    def test_persisted_values_as_map_passthrough_and_duplicate_guard(
        self,
    ) -> None:
        """as_map 复用已校验单层 Map、保留有序子映射，未登记键原样透传且重复登记报 RuntimeError"""
        verified = kernel_state_mod.frozen_data({"a": 1})
        self.assertIs(persisted_values.as_map(verified), verified)
        unverified = persisted_values.as_map(Map({"a": 1}))
        self.assertIs(type(unverified), Map)
        assert isinstance(unverified, Map)
        self.assertTrue(kernel_state_mod._is_verified_map(unverified))

        nested = MappingProxyType({"s": MappingProxyType({"z": 1, "a": 2})})
        normalized = persisted_values.as_map(nested)
        self.assertIs(type(normalized), Map)
        assert isinstance(normalized, Map)
        child = normalized["s"]
        assert isinstance(child, MappingProxyType)
        self.assertEqual(list(child), ["z", "a"])

        self.assertIsNone(persisted_values.as_map(None))
        self.assertEqual(persisted_values.as_map((1, 2)), (1, 2))
        self.assertIs(
            persisted_values.normalize("unregistered.key", nested), nested
        )
        with self.assertRaisesRegex(RuntimeError, "registered twice"):
            persisted_values.register(fridge.KEY, persisted_values.as_map)
