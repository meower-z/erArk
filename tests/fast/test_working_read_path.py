# -*- coding: UTF-8 -*-
"""
工作集扁平读路径与 TrackedGameState 读槽等价性测试
==================================================
- 验证 working.get 在空/非空 pending、在编/离场角色、全局键、显式 game 参数与默认值同步下的行为。
- 验证 working.get 经 TrackedGameState（显式传入与隐式 read_state）求值时记录与内核完全等价的读槽，
  并确保 TriggerTracker 仅在订阅槽变动时重评触发器。
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Kernel import core, read_track
from Script.Modules.gameplay_resolution import working
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _add(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    assert op == "add" and isinstance(old, int) and isinstance(operand, int)
    return old + operand


class WorkingReadPathTest(KernelTestCase):
    """working.get 扁平读路径与触发器读追踪等价性测试"""

    def setUp(self) -> None:
        """登记 plain 与 count 两个测试键并挂载规则"""
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.count = self.toy.name("count")
        working.register(self.plain, None)
        working.register(self.count, 0, _add)
        count = self.count

        @self.toy.rule("count")
        def apply_count(
            st: core.GameState, change: core.Change
        ) -> core.GameState:
            old = core.value(st, change.who, count)
            ops = cast(tuple[core.JSON, ...], change.operand)
            return core.with_value(
                st, change.who, count, working.fold_all(count, old, ops)
            )

    def test_get_fast_path_covers_pending_active_offstage_global_and_explicit_game(
        self,
    ) -> None:
        """working.get 扁平读路径覆盖空/非空 pending、在编/离场、全局键、显式 game 与默认值同步"""
        off_empty = core.with_value(
            game(0, {"1": 9}, {"1": {self.plain: "active"}}),
            None,
            working.OFFSTAGE,
            core.EMPTY_DATA,
        )
        off_populated = core.with_value(
            off_empty,
            None,
            working.OFFSTAGE,
            Map({"2": Map({self.plain: "parked"})}),
        )
        base = core.with_value(off_populated, None, self.plain, "global_val")

        with working.based_on(base):
            self.assertEqual(working.get("1", self.plain), "active")
            self.assertEqual(working.get("1", self.count), 0)
            self.assertEqual(working.get("2", self.plain), "parked")
            self.assertEqual(working.get("3", self.count), 0)
            self.assertEqual(working.get(None, self.plain), "global_val")
            self.assertEqual(working.get(None, self.count), 0)

            working.put("1", self.plain, "buffered")
            working.put("2", self.plain, None)
            self.assertEqual(working.get("1", self.plain), "buffered")
            self.assertEqual(working.get("1", self.plain, base), "active")
            self.assertIsNone(working.get("2", self.plain))
            self.assertEqual(working.get("2", self.plain, base), "parked")
            self.assertEqual(working.get(None, self.plain), "global_val")

        self.assertEqual(working.get("2", self.count, off_empty), 0)
        self.assertEqual(working.get("2", self.count, game(0, {"1": 9})), 0)

        temp_key = self.toy.name("temp_default")
        extra_key = self.toy.name("extra_default")
        with mock.patch.dict(working._keys):
            working.register(temp_key, 42)
            self.assertEqual(working.get("1", temp_key, base), 42)
            working._keys[temp_key] = replace(
                working._keys[temp_key], default=99
            )
            self.assertEqual(working.get("1", temp_key, base), 99)
            working._keys.setdefault(
                extra_key, replace(working._keys[temp_key], default=77)
            )
            self.assertEqual(working.get("1", extra_key, base), 77)
            working._keys |= {
                extra_key: replace(working._keys[temp_key], default=88)
            }
            self.assertEqual(working.get("1", extra_key, base), 88)
            popped_key, _ = working._keys.popitem()
            self.assertEqual(popped_key, extra_key)
            with self.assertRaises(KeyError):
                working.get("1", extra_key, base)
        with self.assertRaises(KeyError):
            working.get("1", temp_key, base)

    def test_get_preserves_tracked_game_state_read_slots(self) -> None:
        """working.get 经 TrackedGameState 求值时，在编、全局（含子表）与离场读槽追踪完全等价"""
        map_key = self.toy.name("global_map")
        working.register(map_key, core.EMPTY_DATA)
        absent_offstage = game(0, {"1": 9}, {"1": {self.plain: "a"}})
        absent_offstage = core.with_value(
            absent_offstage, None, map_key, Map({"sub": 7})
        )
        empty_offstage = core.with_value(
            absent_offstage, None, working.OFFSTAGE, core.EMPTY_DATA
        )
        full_offstage = core.with_value(
            absent_offstage,
            None,
            working.OFFSTAGE,
            Map({"2": Map({self.plain: "p"})}),
        )

        for implicit in (False, True):
            with self.subTest(implicit=implicit):
                reads: set[read_track.Slot] = set()
                tracked_view = read_track.TrackedGameState(full_offstage, reads)
                tracked = cast(core.GameState, tracked_view)
                prev = core._swap_read_view(tracked_view) if implicit else None
                try:
                    val = (
                        working.get("1", self.plain)
                        if implicit
                        else working.get("1", self.plain, tracked)
                    )
                finally:
                    if implicit:
                        core._swap_read_view(prev)
                self.assertEqual(val, "a")
                self.assertEqual(reads, {("e", "1"), ("c", "1", self.plain)})

        reads_g: set[read_track.Slot] = set()
        tracked_g = cast(
            core.GameState,
            read_track.TrackedGameState(full_offstage, reads_g),
        )
        self.assertEqual(working.get(None, self.count, tracked_g), 0)
        sub_map = working.get(None, map_key, tracked_g)
        self.assertIsInstance(sub_map, read_track._TrackedSubMap)
        self.assertEqual(cast(Mapping[str, Any], sub_map).get("sub"), 7)
        self.assertEqual(
            reads_g,
            {("g", self.count), ("gp", map_key), ("gs", map_key, "sub")},
        )

        for label, st, expected_val, expected_slots in (
            (
                "absent",
                absent_offstage,
                None,
                {("e", "2"), ("g", working.OFFSTAGE)},
            ),
            (
                "empty",
                empty_offstage,
                None,
                {
                    ("e", "2"),
                    ("gp", working.OFFSTAGE),
                    ("g", working.OFFSTAGE),
                },
            ),
            (
                "populated",
                full_offstage,
                "p",
                {
                    ("e", "2"),
                    ("gp", working.OFFSTAGE),
                    ("g", working.OFFSTAGE),
                    ("gs", working.OFFSTAGE, "2"),
                },
            ),
        ):
            with self.subTest(offstage=label):
                reads_o: set[read_track.Slot] = set()
                tracked_o = cast(
                    core.GameState,
                    read_track.TrackedGameState(st, reads_o),
                )
                self.assertEqual(
                    working.get("2", self.plain, tracked_o), expected_val
                )
                self.assertEqual(reads_o, expected_slots)

        evals: list[str] = []
        fired: list[str] = []

        def watch_one(st: core.GameState) -> str | None:
            evals.append("watch")
            val = working.get("1", self.count, st)
            return "1" if isinstance(val, int) and val >= 1 else None

        @self.toy.event("WatchOne", watch_one)
        def on_watch(who: str) -> core.Effects:
            fired.append(who)
            working.change(who, self.count, "add", -1)
            return ()

        step_no = [0]

        @self.toy.action("Poke")
        def poke(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                working.put("2", self.plain, "noise")
            elif step_no[0] == 2:
                working.change("1", self.count, "add", 1)
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(poke, who, 1))

        core.load((working, self.toy.module))
        core.reset_state(game(0, {"1": 0, "2": 9}))
        core.step()
        self.assertEqual(evals, ["watch"])
        evals.clear()
        core.step()
        core.step()
        self.assertEqual(evals, [])
        self.assertEqual(fired, [])
        core.step()
        self.assertEqual(fired, ["1"])
