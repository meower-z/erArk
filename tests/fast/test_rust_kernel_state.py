"""
Rust 内核持久化状态、批量提交与提交期路由的快速层单元测试
======================================================
覆盖 Rust PersistentMap 的结构共享标识、Mapping 协议、immutables.Map
跨类型判等与哈希一致性、PersistentMapMutation 与 apply_map_updates、
CommitRouter 与 transition_snapshot，以及 RustGameState / RustStateBatch 桥接类型。
"""

import copy
import gc
import math
import weakref
from collections.abc import ItemsView, KeysView, Mapping, ValuesView
from dataclasses import replace
from enum import IntEnum, StrEnum
from fractions import Fraction
from types import ModuleType
from typing import Any, cast

from immutables import Map

from Script.Kernel import _native, commit_hooks, core, state as kernel_state
from Script.Modules.domains import dirty_codec
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, game


class _KeyEnum(StrEnum):
    """用于测试 StrEnum 键归一化的示例枚举"""

    TAG = "tag"


class _ValIntEnum(IntEnum):
    """用于测试非精确整数枚举拒绝的示例枚举"""

    ONE = 1


class _PlainStrSub(str):
    """非枚举字符串子类，用于验证只读查找与标准映射一致"""


class RustPersistentMapTest(FastTestCase):
    """验证 Rust PersistentMap 结构共享标识、Mapping 协议、判等与哈希及瞬态修改器"""

    def _native_mod(self) -> ModuleType:
        """获取已加载的原生扩展模块，未编译且非强制环境时跳过测试"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        return mod

    def test_structural_identity_and_zero_leak(self) -> None:
        """相同 Arc 根共享底层 identity_id，空表返回全局单例，临时表 GC 后无泄漏"""
        mod = self._native_mod()
        pm = mod.PersistentMap

        self.assertEqual(
            kernel_state.map_identity(kernel_state.EMPTY_DATA),
            pm().identity_id(),
        )
        self.assertEqual(pm().identity_id(), pm({}).identity_id())
        self.assertIs(pm({"x": 1}).delete("x"), kernel_state.EMPTY_DATA)
        self.assertIs(type(pm()), pm)
        self.assertIsInstance(pm(), Mapping)
        self.assertFalse(bool(pm()))

        nested = pm({"leaf": 7})
        before = pm({"2": nested, "seq": (1, "a", nested), "count": 1})
        after = before.set("count", 2)
        self.assertTrue(kernel_state.same_map(after["2"], before["2"]))
        self.assertTrue(kernel_state.same_map(after["2"], nested))
        self.assertEqual(after["seq"], before["seq"])
        self.assertTrue(kernel_state.same_map(after["seq"][2], nested))
        self.assertEqual(before["seq"], (1, "a", nested))
        self.assertIn("'count': 2", repr(after))
        self.assertTrue(kernel_state.same_map(pm(before), before))
        self.assertIs(copy.copy(before), before)
        self.assertTrue(kernel_state.same_map(before.mutate().finish(), before))

        batch = kernel_state.MapBatch(before)
        self.assertIs(batch.finish(), before)

        ephemeral = pm({"tmp": 123})
        ref = weakref.ref(ephemeral)
        self.assertIs(ref(), ephemeral)
        del ephemeral
        gc.collect()
        self.assertIsNone(ref())

        inner_seq_map = pm({"inner": 1})
        seq_holder = pm({"seq": (inner_seq_map,)})
        self.assertTrue(
            kernel_state.same_map(seq_holder["seq"][0], inner_seq_map)
        )
        inner_ref = weakref.ref(inner_seq_map)
        del inner_seq_map, seq_holder
        gc.collect()
        self.assertIsNone(inner_ref())

        bad_obj: Any = before
        with self.assertRaises(TypeError):
            bad_obj["x"] = 1
        with self.assertRaises(AttributeError):
            bad_obj.extra = 1

    def test_equality_and_hash_parity_with_immutables_map(self) -> None:
        """PersistentMap 与 immutables.Map 遵循 Python 数值相等与哈希一致语义"""
        mod = self._native_mod()
        pm = mod.PersistentMap

        self.assertEqual(hash(pm()), hash(Map()))
        self.assertEqual(pm(), Map())

        rust_m = pm(
            {
                "a": 1,
                "z": 0,
                "b": (2, pm({"c": Fraction(3, 1), "half": Fraction(1, 2)})),
            }
        )
        imm_m = Map(
            {
                "a": 1.0,
                "z": -0.0,
                "b": (2, Map({"c": 3, "half": 0.5})),
            }
        )
        self.assertEqual(rust_m, imm_m)
        self.assertEqual(imm_m, rust_m)
        self.assertFalse(rust_m != imm_m)
        self.assertEqual(hash(rust_m), hash(imm_m))

        self.assertEqual(pm({"t": True, "f": False}), pm({"t": 1, "f": 0}))
        self.assertEqual(
            hash(pm({"t": True, "f": False})), hash(pm({"t": 1, "f": 0}))
        )
        self.assertEqual(pm({"p": 2**53}), pm({"p": float(2**53)}))
        self.assertNotEqual(pm({"p": 2**53 + 1}), pm({"p": float(2**53)}))

        self.assertFalse(rust_m == {"a": 1})
        self.assertFalse({"a": 1} == rust_m)
        self.assertTrue(rust_m != {"a": 1})

        nan_a = pm({"x": math.nan})
        nan_b = pm({"x": math.nan})
        self.assertTrue(nan_a == nan_a)
        self.assertFalse(nan_a == nan_b)
        self.assertTrue(nan_a != nan_b)

        self.assertEqual(list(rust_m.keys()), ["a", "b", "z"])
        self.assertEqual(rust_m.keys(), {"a", "b", "z"})
        self.assertEqual(list(rust_m), ["a", "b", "z"])
        self.assertEqual(
            list(rust_m.values()), [rust_m["a"], rust_m["b"], rust_m["z"]]
        )

    def test_mutation_and_apply_map_updates(self) -> None:
        """验证 PersistentMapMutation 的增改删弹出语义与 apply_map_updates 局部更新"""
        mod = self._native_mod()
        pm = mod.PersistentMap

        base = pm({"a": 1, "b": 2})
        mut = base.mutate()
        self.assertEqual(len(mut), 2)
        self.assertTrue(bool(mut))
        self.assertIn("a", mut)
        self.assertEqual(mut["a"], 1)
        self.assertEqual(mut.get("missing", 9), 9)
        self.assertEqual(mut.pop("missing", None), None)
        with self.assertRaises(KeyError):
            mut.pop("missing")
        self.assertEqual(mut.pop("b"), 2)
        mut[_KeyEnum.TAG] = [10, 20]
        del mut["a"]
        built = mut.finish()
        self.assertEqual(built, pm({"tag": (10, 20)}))
        with self.assertRaises(ValueError):
            mut["again"] = 1
        with self.assertRaises(ValueError):
            mut.finish()

        same, touched, changed = kernel_state.apply_map_updates(
            built, {"absent": kernel_state.DELETE}
        )
        self.assertIs(same, built)
        self.assertEqual(touched, ())
        self.assertFalse(changed)

        updates: Any = {"tag": kernel_state.DELETE, "k": {"nested": [1]}}
        updated, touched2, changed2 = kernel_state.apply_map_updates(
            built, updates
        )
        self.assertTrue(changed2)
        self.assertEqual(touched2, ("tag", "k"))
        self.assertNotIn("tag", updated)
        nested = updated["k"]
        self.assertIs(type(nested), pm)
        assert isinstance(nested, Mapping)
        self.assertEqual(nested["nested"], (1,))

        norm, touched3, changed3 = kernel_state.apply_map_updates(
            None, {"absent": kernel_state.DELETE}
        )
        self.assertIs(norm, kernel_state.EMPTY_DATA)
        self.assertEqual(touched3, ())
        self.assertTrue(changed3)

    def test_commit_router_and_rust_state_bridge(self) -> None:
        """验证 CommitRouter 键路由顺序去重与 RustAction/RustGameState/RustStateBatch 桥接"""
        mod = self._native_mod()
        router = mod.CommitRouter()
        self.assertFalse(router.has_loaded())
        with self.assertRaises(ValueError):
            router.add_host("m1", 1)
        with self.assertRaises(TypeError):
            router.add_host("m1", 1, char_keys="bare_str")

        router.add_host("unloaded", 99, char_keys=("pos",), roster=True)
        router.add_host(
            "inner", 1, char_keys=("pos", "hp"), global_keys=("g",), roster=True
        )
        router.add_host("outer", 2, char_keys=("pos",))
        router.add_host("inner", 3, global_keys=("g",))
        router.load(("inner", "outer"))

        self.assertTrue(router.has_loaded())
        self.assertTrue(router.is_loaded("inner"))
        self.assertFalse(router.is_loaded("unloaded"))
        self.assertEqual(router.match_delta(("pos",), ("g",), True), (1, 3, 2))
        self.assertEqual(router.match_delta((), ("none",), False), ())

        router.add_host("outer", 4, global_keys=("dyn",))
        self.assertEqual(router.match_delta((), ("dyn",), False), (4,))

        act0 = mod.RustAction("0", "idle", {"step": 1}, 10, 20)
        self.assertEqual(act0.end_time, 30)
        self.assertEqual(act0.elapsed, 20)
        self.assertIs(type(act0.action_data), dict)
        self.assertIs(type(act0.frozen_copy().action_data), mod.PersistentMap)

        interrupted = mod.RustAction(
            "0",
            "walk",
            None,
            10,
            20,
            status=core.ActionStatus.INTERRUPTED,
            interrupted_at=18,
        )
        self.assertEqual(interrupted.end_time, 18)
        self.assertEqual(interrupted.elapsed, 8)

        with self.assertRaises(ValueError):
            mod.RustAction("0", "bad", None, 0, -1)
        with self.assertRaises(ValueError):
            mod.RustAction(
                "0",
                "bad",
                None,
                10,
                5,
                status=core.ActionStatus.INTERRUPTED,
                interrupted_at=15,
            )

        ch0 = mod.RustCharacter(act0, {"hp": 100})
        ch1 = mod.RustCharacter(
            mod.RustAction("1", "idle", None, 10, 20), {"hp": 50}
        )
        gs = mod.RustGameState(10, {"0": ch0, "1": ch1}, {"rooms": {"a": 1}})
        gs_idx = gs.with_index("by_room", {"a": {"0": 0}})
        self.assertEqual(gs, gs_idx)
        self.assertEqual(gs_idx.index_value("by_room")["a"]["0"], 0)

        clean_batch = gs.batch()
        self.assertFalse(clean_batch.dirty)
        clean_out = clean_batch.finish()
        self.assertEqual(
            clean_out.characters_identity_id, gs.characters_identity_id
        )
        self.assertTrue(kernel_state.same_map(clean_out.data, gs.data))

        batch = gs.batch()
        batch.set_value("0", "hp", 80)
        self.assertTrue(batch.dirty)
        self.assertTrue(batch.data_only)
        self.assertEqual(batch.value("0", "hp"), 80)
        after_data = batch.finish()
        self.assertTrue(batch.data_only)
        self.assertEqual(batch.changed_slots, [("c", "0", "hp")])
        self.assertTrue(
            kernel_state.same_map(
                after_data.character("1").data, gs.character("1").data
            )
        )

        batch2 = after_data.batch()
        self.assertTrue(
            batch2.update_map(
                None,
                "rooms",
                {"b": 2, "a": kernel_state.DELETE},
                kernel_state.DELETE,
            )
        )
        batch2.add_character(
            "2", mod.RustAction("2", "idle", None, 10, 0), {"hp": 10}
        )
        batch2.remove_character("1")
        final_gs = batch2.finish()
        self.assertFalse(batch2.data_only)
        self.assertEqual(batch2.roster_touched, ["1", "2"])
        self.assertIn(("gs", "rooms", "b"), batch2.changed_slots)
        self.assertTrue(final_gs.contains_character("2"))
        self.assertFalse(final_gs.contains_character("1"))
        self.assertEqual(final_gs.character_count(), 2)
        with self.assertRaises(ValueError):
            batch2.finish()


class TransitionSnapshotTest(KernelTestCase):
    """验证 commit_hooks.transition_snapshot 统一快照提交入口与时钟不变性校验"""

    def test_transition_snapshot_routes_and_enforces_invariants(self) -> None:
        """transition_snapshot 按载入序执行命中维护钩子、汇总写槽并拒绝时钟篡改"""
        table = commit_hooks.CommitHookTable()
        seen: list[str] = []

        def sync_first(
            _before: core.GameState,
            current: core.GameState,
            delta: commit_hooks.CommitDelta,
        ) -> core.GameState:
            seen.append(f"first:{sorted(delta.global_keys)}")
            return core.with_index(current, "idx.a", current.data["src"])

        def sync_second(
            _before: core.GameState,
            current: core.GameState,
            _delta: commit_hooks.CommitDelta,
        ) -> core.GameState:
            seen.append("second")
            return core.with_index(current, "idx.b", current.index["idx.a"])

        sync_first.__module__ = "mod_a"
        sync_second.__module__ = "mod_b"
        table.add(sync_first, global_keys=("src",))
        table.add(sync_second, global_keys=("src",))
        table.load(("mod_a", "mod_b"))

        before = game(5, {"0": 10})
        after = core.with_value(before, None, "src", 77)
        slots: set[commit_hooks.Slot] = {("g", "src")}
        final, needs_rebuild, trig_rebuild = commit_hooks.transition_snapshot(
            table,
            before,
            after,
            slots,
            set(),
            track_sched=True,
            track_writes=True,
        )
        self.assertEqual(seen, ["first:['src']", "second"])
        self.assertEqual(final.index["idx.a"], 77)
        self.assertEqual(final.index["idx.b"], 77)
        self.assertFalse(needs_rebuild)
        self.assertFalse(trig_rebuild)
        self.assertIn(("i", "idx.a"), slots)
        self.assertIn(("i", "idx.b"), slots)

        bad_table = commit_hooks.CommitHookTable()

        def mutate_clock(
            _before: core.GameState,
            current: core.GameState,
            _delta: commit_hooks.CommitDelta,
        ) -> core.GameState:
            return replace(current, clock=current.clock + 1)

        mutate_clock.__module__ = "bad_mod"
        bad_table.add(mutate_clock, global_keys=("src",))
        bad_table.load(("bad_mod",))
        with self.assertRaisesRegex(RuntimeError, "changed the clock"):
            commit_hooks.transition_snapshot(
                bad_table, before, after, {("g", "src")}, set()
            )

    def test_mapping_views_lookup_parity_and_scan_fallback(self) -> None:
        """验证 PersistentMap 视图协议、非枚举 str 子类查找、元组 KeyError、回退扫描与桥接校验"""
        mod = _native.load_native()
        if mod is None:
            self.skipTest("Rust 扩展未构建，跳过原生视图与桥接回归检查")
        pm = mod.PersistentMap({"a": 1, "b": {"c": "hello"}})
        plain = {"a": 1, "b": {"c": "hello"}}
        self.assertIsInstance(pm.keys(), KeysView)
        self.assertIsInstance(pm.values(), ValuesView)
        self.assertIsInstance(pm.items(), ItemsView)
        self.assertEqual(pm.keys(), plain.keys())
        self.assertEqual(pm.keys() & {"a", "z"}, {"a"})
        self.assertEqual({"a", "z"} - pm.keys(), {"z"})

        iter_calls = 0

        class _OneShotIterable:
            """仅允许迭代一次的测试可迭代对象"""

            def __iter__(self) -> Any:
                nonlocal iter_calls
                iter_calls += 1
                if iter_calls > 1:
                    raise AssertionError("set view invoked __iter__ twice")
                return iter(("a", "z"))

        self.assertEqual(pm.keys() & _OneShotIterable(), {"a"})
        self.assertEqual(iter_calls, 1)

        class _BoomIterable:
            """迭代时抛出非 TypeError 异常的测试对象"""

            def __iter__(self) -> Any:
                raise RuntimeError("boom in __iter__")

        with self.assertRaisesRegex(RuntimeError, "boom in __iter__"):
            _ = pm.keys() & _BoomIterable()
        with self.assertRaises(TypeError):
            _ = pm.keys() & cast(Any, 123)
        iv = pm.items()
        self.assertEqual(list(iv), [("a", 1), ("b", pm["b"])])
        self.assertEqual(list(iv), [("a", 1), ("b", pm["b"])])
        self.assertIn(("a", 1), iv)
        self.assertNotIn(("a", 2), iv)
        self.assertEqual(iv, {("a", 1), ("b", pm["b"])})
        self.assertTrue(iv.isdisjoint({("z", 9)}))
        self.assertIn(1, pm.values())
        self.assertNotIn(99, pm.values())
        self.assertTrue(dirty_codec.same_json(pm, plain))

        sub_key = _PlainStrSub("a")
        self.assertIn(sub_key, pm)
        self.assertEqual(pm[sub_key], 1)
        self.assertEqual(pm.get(sub_key), 1)
        self.assertNotIn("a", pm.delete(sub_key))

        bad_tuple: Any = (1, 2)
        with self.assertRaises(KeyError) as ctx:
            _ = pm[bad_tuple]
        self.assertEqual(ctx.exception.args, ((1, 2),))

        before = core.with_data(
            game(5, {"0": 10}),
            {
                "txt": "unchanged_string",
                "flt": 3.25,
                "frac": Fraction(3, 7),
                "big": 10**40,
            },
        )
        after = core.with_value(before, None, "changed", 99)
        delta = commit_hooks.build_delta(
            before, after, set(), set(), scan_fallback=True
        )
        self.assertEqual(delta.global_keys, frozenset({"changed"}))

        with self.assertRaises(ValueError):
            mod.RustAction("0", "idle", None, (1 << 63) - 1, 1)
        with self.assertRaises(TypeError):
            mod.RustAction("0", "idle", None, _ValIntEnum.ONE, 5)
        none_flag: Any = None
        with self.assertRaises(TypeError):
            mod.RustAction("0", "idle", None, 0, 5, end_settled=none_flag)

        a1 = mod.RustAction("0", "idle", {"v": 1}, 0, 5)
        a2 = mod.RustAction("0", "idle", {"v": Fraction(1, 1)}, 0, 5)
        self.assertEqual(a1, a2)
        c1 = mod.RustCharacter(a1, {"hp": 10})
        c2 = mod.RustCharacter(a2, {"hp": 10.0})
        self.assertEqual(c1, c2)
        s1 = mod.RustGameState(0, {"0": c1}, {"g": 1})
        s2 = mod.RustGameState(0, {"0": c2}, {"g": Fraction(1, 1)})
        self.assertEqual(s1, s2)

    def test_rust_snapshot_carriers_run_context_and_engine_regressions(
        self,
    ) -> None:
        """验证 Rust 原生快照载体、RunContext 与 #1504/#1505/#1507 回归语义。"""
        from dataclasses import is_dataclass, replace
        import sys
        from types import ModuleType
        from Script.Kernel._native import load_native
        import plugins.character_location as character_location
        import plugins.walking_movement as walking_movement

        mod = load_native()
        if mod is None:
            self.skipTest("Rust native extension not built")

        act = core.Action("c0", core.idle.name, None, 0, 5)
        self.assertIs(type(act), mod.Action)
        self.assertTrue(is_dataclass(act))
        act2 = replace(act, duration=12)
        self.assertEqual(act2.duration, 12)
        self.assertEqual(act2.end_time, 12)

        ch = core.Character(act, core.frozen_data({"hp": 42}))
        self.assertIs(type(ch), mod.Character)
        self.assertTrue(is_dataclass(ch))
        gs = mod.GameState(
            10,
            kernel_state.EMPTY_CHARACTERS.set("c0", ch),
            core.frozen_data({"g": "v"}),
            core.frozen_data({"idx": {"sub": ("c0",)}}),
        )
        self.assertIs(type(gs), core.GameState)
        self.assertIs(gs.data, gs.data)
        self.assertEqual(gs.char_value("c0", "hp"), 42)
        self.assertIsNone(gs.char_value("c0", "missing"))
        self.assertIsNone(gs.char_value("missing_char", "hp"))
        self.assertEqual(gs.index_subvalue("idx", "sub"), ("c0",))
        self.assertIsNone(gs.index_subvalue("idx", "missing"))
        self.assertEqual(gs.index_subvalue("missing_idx", "sub", ()), ())

        cmut = gs.characters.mutate()
        self.assertIsNone(cmut.pop("missing", None))
        with self.assertRaises(KeyError):
            cmut.pop("missing")
        self.assertEqual(cmut.pop("c0"), ch)
        cmut.finish()
        with self.assertRaises(ValueError):
            cmut.pop("c0", None)

        gs_bad_idx = mod.GameState(
            10,
            kernel_state.EMPTY_CHARACTERS.set(
                "c0",
                core.Character(
                    act,
                    core.frozen_data({character_location.LOCATION_KEY: "hall"}),
                ),
            ),
            core.EMPTY_DATA,
            core.frozen_data({character_location.INDEX_KEY: "corrupt"}),
        )
        self.assertEqual(
            character_location.occupants(gs_bad_idx, "hall"), ("c0",)
        )

        rc = mod.RunContext(
            gs, gs, core._context.scheduler, core._context.triggers
        )
        self.assertIs(rc.state, gs)
        self.assertEqual(rc.phase, "idle")
        rc.phase = "pick"
        self.assertEqual(rc.phase, "pick")
        rc.phase = "settle"
        self.assertEqual(rc.phase, "settle")
        rc.sub = 7
        rc.unsettled = 3
        self.assertEqual(rc.sub, 7)
        self.assertEqual(rc.unsettled, 3)

        g0 = core.with_value(
            game(0, {"c0": 0}),
            "c0",
            character_location.LOCATION_KEY,
            "room_a",
        )
        resolved = core._resolve(
            character_location.relocate, g0, "c0", "room_b"
        )
        self.assertIsInstance(resolved, tuple)
        self.assertEqual(len(resolved), 1)
        self.assertIsInstance(resolved[0], core.StateChange)

        seen_types: list[type[object]] = []
        relocate_seen: list[tuple[str, str | None]] = []
        hook_mod_name = "test_rust_kernel_state_apply_hook_1505"
        hook_mod = ModuleType(hook_mod_name)
        sys.modules[hook_mod_name] = hook_mod
        prev_loaded = tuple(
            sys.modules[n]
            for n in core.loaded_plugins()
            if n != core.__name__ and n in sys.modules
        )
        prev_state = core.state()
        try:

            def _watch_apply(effects: core.Effects) -> tuple[core.Effects]:
                seen_types.append(type(effects))
                return (effects,)

            def _watch_relocate(
                state: core.GameState, who: str, to: str | None
            ) -> tuple[core.GameState, str, str | None]:
                relocate_seen.append((who, to))
                return (state, who, to)

            def _pick_walk(
                who: str,
            ) -> tuple[str] | core.Intercept[core.Action]:
                walk_act = walking_movement.continuation_action(
                    core.state(), who
                )
                if walk_act is not None:
                    return core.Intercept(walk_act)
                return (who,)

            _watch_apply.__module__ = hook_mod_name
            _watch_relocate.__module__ = hook_mod_name
            _pick_walk.__module__ = hook_mod_name
            core.input_hook(core.apply_effects)(_watch_apply)
            core.input_hook(character_location.relocate)(_watch_relocate)
            core.input_hook(core.pick_next_action)(_pick_walk)
            core.load((character_location, walking_movement, hook_mod))
            walking_movement.set_map_graph(
                {"room_a": {"room_b": 2}, "room_b": {"room_a": 2}}
            )
            g_dest = core.with_value(
                g0,
                "c0",
                walking_movement.DESTINATION_KEY,
                "room_b",
            )
            core.reset_state(g_dest)
            core.step()
            self.assertEqual(relocate_seen, [("c0", "room_b")])
            self.assertTrue(seen_types)
            self.assertTrue(
                all(
                    issubclass(t, tuple) and t is not mod.NativeEffectBatch
                    for t in seen_types
                )
            )
        finally:
            walking_movement.clear_map_graph()
            core.load(prev_loaded)
            core.reset_state(prev_state)
            sys.modules.pop(hook_mod_name, None)

        try:
            core.load((character_location, walking_movement))
            walking_movement.set_map_graph(
                {"room_a": {"room_b": 2}, "room_b": {"room_a": 2}}
            )
            mod.walking_movement_set_active_table(None, True)
            g_dest = core.with_value(
                g0,
                "c0",
                walking_movement.DESTINATION_KEY,
                "room_b",
            )
            core.reset_state(g_dest)
            core.step()
            self.assertIsNone(
                walking_movement.destination_of(core.state(), "c0")
            )
        finally:
            walking_movement.clear_map_graph()
            core.load(prev_loaded)
            core.reset_state(prev_state)
