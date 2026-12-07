"""
内核一层持久化 Map 局部更新与三槽读追踪格测试
=============================================
验证 DELETE 哨兵、with_map_updates 与 StateBatch.update_map 的细粒度/粗粒度写槽、
_TrackedSubMap 存在性/子键/整表订阅升级与解包，以及 TriggerTracker 三槽格唤醒与退订清理。
"""

from collections.abc import Mapping
from unittest import mock

from immutables import Map

from Script.Kernel import core, read_track, state as kernel_state, triggers
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _map_of(mapping: Mapping[str, core.JSON]) -> core.StateData:
    return core.frozen_data(mapping)


class KernelSubMapTrackingTest(KernelTestCase):
    """一层持久化 Map 局部更新与三槽读追踪格的行为测试"""

    def test_fine_subkey_isolation_and_whole_map_escalation(self) -> None:
        """细子键更新只唤醒匹配子键与整表订阅者，绝不唤醒存在性或兄弟子键订阅者"""
        toy = Toy()
        evals: list[str] = []
        fired: list[str] = []
        key = toy.name("buckets")

        @toy.rule("buckets")
        def update_buckets(
            g: core.GameState, ch: core.Change
        ) -> core.GameState:
            if ch.op == "delete":
                assert isinstance(ch.operand, str)
                return core.with_map_updates(
                    g, None, key, {ch.operand: core.DELETE}
                )
            assert isinstance(ch.operand, Mapping)
            if ch.op == "batch":
                batch = core.StateBatch(g)
                batch.update_map(None, key, ch.operand)
                return batch.finish()
            return core.with_map_updates(g, None, key, ch.operand)

        def check_b1(g: core.GameState) -> int | None:
            evals.append("b1")
            m = g.data.get(key)
            if m is None:
                return None
            assert isinstance(m, Mapping)
            val = m.get("b1")
            return val if isinstance(val, int) and val >= 2 else None

        def check_b2(g: core.GameState) -> bool | None:
            evals.append("b2")
            m = g.data.get(key)
            if m is None:
                return None
            assert isinstance(m, Mapping)
            return True if "b2" in m and m["b2"] == 9 else None

        def check_presence(g: core.GameState) -> bool | None:
            evals.append("presence")
            return True if g.data.get(key) is None else None

        def check_contains_key(g: core.GameState) -> bool | None:
            evals.append("in_global")
            return True if key not in g.data else None

        def check_whole_len(g: core.GameState) -> int | None:
            evals.append("len")
            m = g.data.get(key)
            if m is None:
                return None
            assert isinstance(m, Mapping)
            n = len(m)
            return n if n == 3 else None

        def check_whole_bool(g: core.GameState) -> bool | None:
            evals.append("bool")
            m = g.data.get(key)
            return True if m is not None and not m else None

        def check_whole_iter(g: core.GameState) -> int | None:
            evals.append("iter")
            m = g.data.get(key)
            if m is None:
                return None
            assert isinstance(m, Mapping)
            total = len(list(m))
            return total if total == 99 else None

        @toy.event("OnB1", check_b1)
        def on_b1(_val: int) -> core.Effects:
            fired.append("b1")
            return (core.Change(None, key, "direct", {"b1": 0}),)

        @toy.event("OnB2", check_b2)
        def on_b2(_val: bool) -> core.Effects:
            fired.append("b2")
            return (core.Change(None, key, "delete", "b2"),)

        @toy.event("OnPresence", check_presence)
        def on_presence(_val: bool) -> core.Effects:
            fired.append("presence")
            return (core.Change(None, key, "direct", {"b1": 1}),)

        @toy.event("OnContains", check_contains_key)
        def on_contains(_val: bool) -> core.Effects:
            fired.append("in_global")
            return (core.Change(None, key, "direct", {"b1": 1}),)

        @toy.event("OnLen", check_whole_len)
        def on_len(_val: int) -> core.Effects:
            fired.append("len")
            return (core.Change(None, key, "delete", "b3"),)

        @toy.event("OnBool", check_whole_bool)
        def on_bool(_val: bool) -> core.Effects:
            fired.append("bool")
            return (core.Change(None, key, "direct", {"b1": 1}),)

        @toy.event("OnIter", check_whole_iter)
        def on_iter(_val: int) -> core.Effects:
            fired.append("iter")
            return ()

        step_no = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                return (core.Change(None, key, "direct", {"b1": 1}),)
            if step_no[0] == 2:
                return (core.Change(None, key, "batch", {"b2": 5}),)
            if step_no[0] == 3:
                return (core.Change(None, key, "batch", {"b1": 2}),)
            if step_no[0] == 4:
                return (core.Change(None, key, "delete", "b2"),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        init = core.with_value(game(0, {"a": 0}), None, key, _map_of({"b1": 0}))
        self.start(init, toy)

        rebuilds = 0
        orig_rebuild = triggers.TriggerTracker.rebuild

        def count_rebuild(
            inst: triggers.TriggerTracker,
            g: core.GameState,
            evs: list[str],
            specs: Mapping[str, triggers.EventSpec],
        ) -> None:
            nonlocal rebuilds
            rebuilds += 1
            orig_rebuild(inst, g, evs, specs)

        with mock.patch.object(
            triggers.TriggerTracker, "rebuild", count_rebuild
        ):
            core.step()
            evals.clear()
            core.step()
            self.assertEqual(set(evals), {"b1", "len", "bool", "iter"})
            self.assertNotIn("b2", evals)
            self.assertNotIn("presence", evals)
            self.assertNotIn("in_global", evals)

            evals.clear()
            core.step()
            self.assertEqual(evals, [])

            evals.clear()
            core.step()
            self.assertEqual(set(evals), {"b2", "len", "bool", "iter"})
            self.assertNotIn("b1", evals)
            self.assertNotIn("presence", evals)
            self.assertNotIn("in_global", evals)

            core.step()
            evals.clear()
            core.step()
            self.assertEqual(fired, ["b1"])
            self.assertNotIn("b2", evals)
            self.assertNotIn("presence", evals)
            self.assertNotIn("in_global", evals)

            core.step()
            core.step()
            evals.clear()
            core.step()
            self.assertEqual(set(evals), {"b2", "len", "bool", "iter"})
            self.assertNotIn("b1", evals)
            self.assertNotIn("presence", evals)
            self.assertNotIn("in_global", evals)
            self.assertEqual(
                core.value(core.state(), None, key), Map({"b1": 0})
            )

        self.assertEqual(rebuilds, 1)

    def test_creation_deletion_and_non_map_fallback_to_coarse(self) -> None:
        """创建、删除与非 Map 替换均退化为粗槽并唤醒存在性、子键与整表订阅者"""
        toy = Toy()
        evals: list[str] = []
        fired: list[str] = []
        key = toy.name("tbl")

        @toy.rule("tbl")
        def update_tbl(g: core.GameState, ch: core.Change) -> core.GameState:
            if ch.op == "set_raw":
                return core.with_value(g, None, key, ch.operand)
            assert isinstance(ch.operand, Mapping)
            return core.with_map_updates(g, None, key, ch.operand)

        def check_sub(g: core.GameState) -> int | None:
            evals.append("sub")
            m = g.data.get(key)
            if not isinstance(m, Mapping):
                return None
            val = m.get("x")
            return val if isinstance(val, int) and val == 7 else None

        def check_absent(g: core.GameState) -> bool | None:
            evals.append("absent")
            return (
                True if g.data.get(key) is None and g.data.get("arm") else None
            )

        @toy.event("OnSub", check_sub)
        def on_sub(_v: int) -> core.Effects:
            fired.append("sub")
            return (core.Change(None, key, "patch", {"x": 1}),)

        @toy.event("OnAbsent", check_absent)
        def on_absent(_v: bool) -> core.Effects:
            fired.append("absent")
            return (core.StateChange(None, "arm", True, False),)

        phase = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            phase[0] += 1
            if phase[0] == 1:
                return (core.Change(None, key, "patch", {"x": 7}),)
            if phase[0] == 2:
                return (core.Change(None, key, "set_raw", {"x": 2}),)
            if phase[0] == 3:
                return (core.Change(None, key, "patch", {"x": 7}),)
            if phase[0] == 4:
                return (
                    core.StateChange(None, "arm", False, True),
                    core.Change(None, key, "set_raw", None),
                )
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        init = core.with_data(game(0, {"a": 0}), {"arm": False})
        self.start(init, toy)

        core.step()
        self.assertEqual(fired, [])
        core.step()
        self.assertEqual(fired, ["sub"])

        core.step()
        core.step()
        self.assertTrue(
            kernel_state.is_persistent_map(core.value(core.state(), None, key))
        )

        core.step()
        core.step()
        evals.clear()
        core.step()
        self.assertEqual(fired, ["sub", "sub"])
        self.assertTrue(
            kernel_state.is_persistent_map(core.value(core.state(), None, key))
        )

        core.step()
        core.step()
        evals.clear()
        core.step()
        self.assertEqual(fired, ["sub", "sub", "absent"])
        self.assertIn("sub", evals)

    def test_character_scoped_and_noop_delete_map_updates(self) -> None:
        """角色域局部更新维持验证标记并唤醒角色键订阅，缺键 DELETE 为零变更空操作"""
        toy = Toy()
        fired: list[int] = []
        key = toy.name("bag")

        @toy.rule("bag")
        def update_bag(g: core.GameState, ch: core.Change) -> core.GameState:
            if ch.op == "delete":
                assert isinstance(ch.operand, str)
                return core.with_map_updates(
                    g, ch.who, key, {ch.operand: core.DELETE}
                )
            assert isinstance(ch.operand, Mapping)
            if ch.op == "batch":
                batch = core.StateBatch(g)
                batch.update_map(ch.who, key, ch.operand)
                return batch.finish()
            return core.with_map_updates(g, ch.who, key, ch.operand)

        def check_bag(g: core.GameState, who: str) -> int | None:
            bag = g.characters[who].data.get(key)
            if isinstance(bag, Mapping) and bag.get("n") == 3:
                return 3
            return None

        @core.event(toy.name("OnBag"), check_bag, scope="per-protagonist")
        @toy.own
        def on_bag(val: int) -> core.Effects:
            fired.append(val)
            return (core.Change("a", key, "delete", "n"),)

        @toy.action("Step")
        def step_act(act: core.Action) -> core.Effects:
            return (core.Change(act.who, key, "batch", {"n": 3}),)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(step_act, who, 5))

        init = game(0, {"a": 0}, {"a": {key: _map_of({"n": 1, "keep": 2})}})
        noop = core.with_map_updates(init, "a", key, {"missing": core.DELETE})
        self.assertIs(noop, init)

        empty_batch = core.StateBatch(init)
        empty_batch.update_map("a", key, {"missing": core.DELETE})
        self.assertFalse(empty_batch.dirty)
        self.assertIs(empty_batch.finish(), init)

        self.start(init, toy)
        core.step()
        core.step()
        self.assertEqual(fired, [3])
        bag = core.value(core.state(), "a", key)
        self.assertTrue(kernel_state.is_persistent_map(bag))
        self.assertTrue(kernel_state._is_verified_map(bag))
        self.assertEqual(bag, Map({"keep": 2}))

    def test_submap_unwraps_and_eq_hash_repr_escalate_to_coarse(self) -> None:
        """返回 _TrackedSubMap 或嵌套容器均解包为原 Map，相等/哈希/repr 升级订阅粗槽"""
        raw = _map_of({"k": 1})
        g = core.with_value(game(0, {"a": 10}), None, "m", raw)
        for op_name, op in (
            ("eq_map", lambda s: s == raw),
            ("eq_rev", lambda s: raw == s),
            ("eq_dict", lambda s: s == {"k": 1}),
            ("hash", lambda s: hash(s)),
            ("repr", lambda s: repr(s)),
        ):
            with self.subTest(op=op_name):
                reads: set[read_track.Slot] = set()
                tracked = read_track.TrackedGameState(g, reads)
                sub = tracked.data["m"]
                self.assertIsInstance(sub, read_track._TrackedSubMap)
                self.assertEqual(reads, {("gp", "m")})
                res = op(sub)
                if op_name in ("eq_map", "eq_rev"):
                    self.assertTrue(res)
                elif op_name == "eq_dict":
                    self.assertFalse(res)
                elif op_name == "hash":
                    self.assertEqual(res, hash(raw))
                elif op_name == "repr":
                    self.assertEqual(res, repr(raw))
                self.assertIn(("g", "m"), reads)

        toy = Toy()
        seen: list[tuple[object, ...]] = []

        def check(st: core.GameState) -> tuple[object, ...] | None:
            sub = st.data.get("m")
            return (sub, {"nested": [sub]}) if sub is not None else None

        @toy.event("Unwrap", check)
        def on_unwrap(payload: tuple[object, ...]) -> core.Effects:
            seen.append(payload)
            return ()

        self.start(g, toy)
        with self.assertRaises(core.EventStillTrue):
            core.step()
        self.assertEqual(len(seen), 1)
        first, box = seen[0]
        self.assertTrue(kernel_state.is_persistent_map(first))
        self.assertEqual(first, raw)
        assert isinstance(box, dict)
        self.assertTrue(kernel_state.is_persistent_map(box["nested"][0]))

    def test_unsubscribe_and_character_removal_clean_empty_subslot_buckets(
        self,
    ) -> None:
        """切换子键读取或移除角色后，_subs 与 _sub_slots 均不残留空集合"""
        toy = Toy()
        key = toy.name("idx")

        def watch_sub(g: core.GameState, who: str) -> str | None:
            slot_name = g.characters[who].data.get("watch")
            if not isinstance(slot_name, str):
                return None
            m = g.data.get(key)
            if not isinstance(m, Mapping):
                return None
            return who if m.get(slot_name) == 1 else None

        @core.event(toy.name("Watch"), watch_sub, scope="per-protagonist")
        @toy.own
        def on_watch(who: str) -> core.Effects:
            return (core.StateChange(who, "watch", "r1", "r2"),)

        phase = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            phase[0] += 1
            if phase[0] == 1:
                return (core.StateChange("b", "watch", "r3", None),)
            if phase[0] == 2:
                return (core.RemoveCharacter("a"),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        init = core.with_value(
            game(
                0,
                {"a": 5, "b": 0},
                {"a": {"watch": "r1"}, "b": {"watch": "r3"}},
            ),
            None,
            key,
            _map_of({"r1": 1, "r2": 0, "r3": 0}),
        )
        self.start(init, toy)
        tracker = core._context.triggers

        core.step()
        self.assertEqual(core.value(core.state(), "a", "watch"), "r2")
        self.assertEqual(tracker._sub_slots.get(key), {("gs", key, "r2")})
        self.assertNotIn(("gs", key, "r1"), tracker._subs)

        core.step()
        self.assertEqual(
            tracker._sub_slots.get(key),
            {("gs", key, "r2"), ("gs", key, "r3")},
        )

        core.step()
        self.assertEqual(tracker._sub_slots.get(key), {("gs", key, "r2")})
        self.assertNotIn(("gs", key, "r3"), tracker._subs)

        core.step()
        core.step()
        self.assertNotIn(key, tracker._sub_slots)
        self.assertNotIn(("gs", key, "r2"), tracker._subs)
