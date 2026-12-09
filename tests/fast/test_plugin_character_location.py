"""
角色所在地点插件（plugins.character_location）内核集成与双后端一致性测试
========================================================================
覆盖反向在场索引在 relocate、AddCharacter、RemoveCharacter、reset_state、preview
与 working_buffer 暂态快照下的增量一致性、relocate 洋葱钩子扩展、细粒度触发器唤醒、
Rust 与纯 Python 回退等价性，以及零 graph 依赖与清单自动发现契约。
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import core
from Script.Modules.plugins import (
    PythonComponent,
    RustComponent,
    discover_plugins,
)
from plugins import character_location
from plugins import working_buffer as working
from plugins.character_location import _index as index_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game

LOC_KEY = character_location.LOCATION_KEY
IDX_KEY = character_location.INDEX_KEY


def _assert_index_matches_truth(
    case: KernelTestCase, state: core.GameState
) -> None:
    """校验 GameState.index 反向在场索引与 characters 正向地点映射完全一致。"""
    case.assertNotIn(IDX_KEY, state.data)
    raw = state.index.get(IDX_KEY)
    case.assertIsInstance(raw, Mapping)
    assert isinstance(raw, Mapping)
    expected: dict[str, list[str]] = {}
    for who, char in state.characters.items():
        loc = char.data.get(LOC_KEY)
        if isinstance(loc, str) and loc:
            expected.setdefault(loc, []).append(who)
    expected_tuples = {
        loc: tuple(sorted(whos)) for loc, whos in expected.items()
    }
    case.assertEqual(dict(raw), expected_tuples)
    for loc, whos in expected_tuples.items():
        case.assertEqual(character_location.occupants(state, loc), whos)
        case.assertEqual(character_location.headcount(state, loc), len(whos))


class CharacterLocationPluginTest(KernelTestCase):
    """验证 plugins.character_location 的纯函数契约、索引同步与洋葱钩子扩展。"""

    def _run_lifecycle_scenario(self) -> None:
        toy = Toy()
        step_no = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            st = core.state()
            if step_no[0] == 1:
                return character_location.relocate(st, "bob", "bridge")
            if step_no[0] == 2:
                return (
                    core.AddCharacter("carol", {LOC_KEY: "medbay"}),
                    core.AddCharacter("drifter"),
                )
            if step_no[0] == 3:
                return (core.RemoveCharacter("alice"),)
            if step_no[0] == 4:
                return character_location.relocate(st, "bob", None)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        base = game(
            0,
            {"alice": 10, "bob": 0},
            {
                "alice": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "dorm"},
            },
        )
        dirty = core.with_index(base, IDX_KEY, {"stale_room": ("ghost",)})
        core.load((character_location, toy.module))
        core.reset_state(dirty)

        s0 = core.state()
        _assert_index_matches_truth(self, s0)
        self.assertEqual(character_location.occupants(s0, "stale_room"), ())
        self.assertEqual(character_location.location_of(s0, "alice"), "bridge")
        self.assertFalse(character_location.same_location(s0, "alice", "bob"))

        preview_effects = (
            *character_location.relocate(s0, "bob", "bridge"),
            core.AddCharacter("eve", {LOC_KEY: "bridge"}),
        )
        previewed = core.preview(s0, preview_effects)
        _assert_index_matches_truth(self, previewed)
        self.assertEqual(
            character_location.occupants(previewed, "bridge"),
            ("alice", "bob", "eve"),
        )
        self.assertEqual(character_location.headcount(previewed, "dorm"), 0)
        self.assertEqual(character_location.occupants(s0, "bridge"), ("alice",))
        self.assertEqual(character_location.occupants(s0, "dorm"), ("bob",))

        core.step()
        s1 = core.state()
        _assert_index_matches_truth(self, s1)
        self.assertTrue(character_location.same_location(s1, "alice", "bob"))
        self.assertEqual(character_location.headcount(s1, "dorm"), 0)
        self.assertEqual(character_location.relocate(s1, "bob", "bridge"), ())

        core.step()
        core.step()
        s2 = core.state()
        _assert_index_matches_truth(self, s2)
        self.assertEqual(character_location.occupants(s2, "medbay"), ("carol",))
        self.assertIsNone(character_location.location_of(s2, "drifter"))
        self.assertFalse(
            character_location.same_location(s2, "drifter", "drifter")
        )

        core.step()
        s3 = core.state()
        _assert_index_matches_truth(self, s3)
        self.assertIsNone(character_location.location_of(s3, "alice"))
        self.assertEqual(character_location.occupants(s3, "bridge"), ("bob",))

        core.step()
        s4 = core.state()
        _assert_index_matches_truth(self, s4)
        self.assertIsNone(character_location.location_of(s4, "bob"))
        self.assertEqual(character_location.headcount(s4, "bridge"), 0)

    def test_reverse_index_consistent_across_relocate_roster_reset_and_preview(
        self,
    ) -> None:
        """验证 relocate、增删角色、reset_state 与 preview 下双后端反向索引一致。"""
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(index_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                self._run_lifecycle_scenario()

    def test_relocate_onion_hooks_observe_redirect_veto_and_attach_effects(
        self,
    ) -> None:
        """验证外部插件可通过标准内核洋葱钩子拦截、观察并附加伴随效果到 relocate。"""
        lock_plugin = Toy()
        observed: list[tuple[str, str | None, str | None, int]] = []
        veto_target = {"blocked_room"}

        @lock_plugin.input_hook(character_location.relocate)
        def guard_entry(
            state: core.GameState,
            who: str,
            target_location: str | None,
        ) -> (
            tuple[core.GameState, str, str | None]
            | core.Intercept[core.Effects]
        ):
            old_loc = character_location.location_of(state, who)
            old_count = (
                character_location.headcount(state, old_loc)
                if old_loc is not None
                else 0
            )
            observed.append((who, old_loc, target_location, old_count))
            if target_location in veto_target:
                return core.Intercept(())
            target = (
                "canonical_room"
                if target_location == "alias_room"
                else target_location
            )
            return (state, who, target)

        @lock_plugin.output_hook(character_location.relocate)
        def unlock_when_empty(effects: core.Effects) -> core.Effects:
            extra = [
                core.StateChange(None, f"unlocked.{eff.old}", None, True)
                for eff in effects
                if isinstance(eff, core.StateChange)
                and eff.key == LOC_KEY
                and isinstance(eff.old, str)
            ]
            return (*effects, *extra) if extra else effects

        driver_plugin = Toy()

        @driver_plugin.action("Walk")
        def walk(_act: core.Action) -> core.Effects:
            return character_location.relocate(
                core.state(), "alice", "alias_room"
            )

        @driver_plugin.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(walk, who, 1))

        init = game(0, {"alice": 0}, {"alice": {LOC_KEY: "room_a"}})
        core.load(
            (character_location, lock_plugin.module, driver_plugin.module)
        )
        core.reset_state(init)

        self.assertEqual(
            character_location.relocate(core.state(), "alice", "blocked_room"),
            (),
        )
        self.assertEqual(observed[-1], ("alice", "room_a", "blocked_room", 1))

        core.step()
        after = core.state()
        _assert_index_matches_truth(self, after)
        self.assertEqual(
            character_location.location_of(after, "alice"), "canonical_room"
        )
        self.assertTrue(core.value(after, None, "unlocked.room_a"))
        self.assertEqual(observed[-1], ("alice", "room_a", "alias_room", 1))

    def test_queries_on_unindexed_snapshot_working_buffer_and_fine_triggers(
        self,
    ) -> None:
        """验证显式未建索引快照、working_buffer 暂态快照与细粒度触发器精准唤醒。"""
        unindexed = game(
            0,
            {"charlie": 10, "alice": 10, "bob": 10},
            {
                "charlie": {LOC_KEY: "bridge"},
                "alice": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "dorm"},
            },
        )
        self.assertNotIn(IDX_KEY, unindexed.index)
        self.assertEqual(
            character_location.occupants(unindexed, "bridge"),
            ("alice", "charlie"),
        )
        self.assertEqual(character_location.headcount(unindexed, "bridge"), 2)
        self.assertTrue(
            character_location.same_location(unindexed, "alice", "charlie")
        )
        self.assertFalse(
            character_location.same_location(unindexed, "alice", "bob")
        )

        core.load((character_location,))
        core.reset_state(unindexed)
        committed = core.state()
        self.assertEqual(committed, unindexed)
        _assert_index_matches_truth(self, committed)

        self.enterContext(mock.patch.dict(working._keys))
        if LOC_KEY not in working._keys:
            working.register(LOC_KEY, None)
        with working.based_on(committed):
            working.put("bob", LOC_KEY, "bridge")
            working.remove_character("charlie")
            draft = working.snapshot()
            _assert_index_matches_truth(self, draft)
            self.assertEqual(
                character_location.occupants(draft, "bridge"),
                ("alice", "bob"),
            )
            self.assertEqual(character_location.headcount(draft, "dorm"), 0)
            self.assertTrue(
                character_location.same_location(draft, "alice", "bob")
            )
            self.assertEqual(
                character_location.occupants(committed, "bridge"),
                ("alice", "charlie"),
            )

        watcher = Toy()
        bridge_evals: list[int] = []
        fired: list[int] = []

        def watch_bridge(st: core.GameState) -> int | None:
            cnt = character_location.headcount(st, "bridge")
            bridge_evals.append(cnt)
            if cnt == 3 and not st.data.get("bridge_full_seen"):
                return cnt
            return None

        @watcher.event("BridgeThree", watch_bridge)
        def on_bridge_three(cnt: int) -> core.Effects:
            fired.append(cnt)
            return (core.StateChange(None, "bridge_full_seen", None, True),)

        turn = [0]

        @watcher.action("Mover")
        def mover(_act: core.Action) -> core.Effects:
            turn[0] += 1
            st = core.state()
            if turn[0] == 1:
                return character_location.relocate(st, "bob", "lab")
            if turn[0] == 2:
                return character_location.relocate(st, "bob", "bridge")
            return ()

        @watcher.input_hook(core.pick_next_action)
        def pick_mover(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(mover, who, 1))

        trigger_init = game(
            0,
            {"alice": 10, "charlie": 10, "bob": 0},
            {
                "alice": {LOC_KEY: "bridge"},
                "charlie": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "dorm"},
            },
        )
        core.load((character_location, watcher.module))
        core.reset_state(trigger_init)

        core.step()
        self.assertEqual(
            character_location.location_of(core.state(), "bob"), "lab"
        )
        self.assertEqual(bridge_evals, [2])
        self.assertEqual(fired, [])

        core.step()
        self.assertEqual(bridge_evals, [2])
        self.assertEqual(fired, [])

        core.step()
        self.assertEqual(
            character_location.location_of(core.state(), "bob"), "bridge"
        )
        self.assertEqual(bridge_evals, [2])
        self.assertEqual(fired, [])

        core.step()
        self.assertEqual(fired, [3])
        self.assertEqual(bridge_evals, [2, 3, 3])

    def test_validation_zero_graph_dependency_and_manifest_discovery(
        self,
    ) -> None:
        """验证 relocate 参数边界校验、插件零 graph 依赖与 plugin.toml 自动发现。"""
        base = character_location.rebuild_index(
            game(0, {"alice": 10}, {"alice": {LOC_KEY: "bridge"}})
        )
        with self.assertRaises(KeyError):
            character_location.relocate(base, "ghost", "dorm")
        with self.assertRaises(ValueError):
            character_location.relocate(base, "alice", "")
        bad_target: Any = 123
        with self.assertRaises(TypeError):
            character_location.relocate(base, "alice", bad_target)
        corrupted = core.with_value(base, "alice", LOC_KEY, 999)
        with self.assertRaises(ValueError):
            character_location.relocate(corrupted, "alice", "dorm")

        plugin_dir = Path(character_location.__file__).resolve().parent
        cargo_text = (plugin_dir / "Cargo.toml").read_text(encoding="utf-8")
        self.assertNotIn("graph", cargo_text)
        for py_file in sorted(plugin_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("graph", alias.name)
                        self.assertNotIn("working_buffer", alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertNotIn("graph", mod)
                    self.assertNotIn("working_buffer", mod)

        discovered = {m.id: m for m in discover_plugins()}
        self.assertIn("character_location", discovered)
        manifest = discovered["character_location"]
        self.assertEqual(manifest.dependencies, ())
        self.assertEqual(
            manifest.rust, RustComponent(crate="character_location")
        )
        self.assertEqual(
            manifest.python,
            PythonComponent(
                package="plugins.character_location", optional=None
            ),
        )
