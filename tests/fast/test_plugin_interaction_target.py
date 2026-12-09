"""
交互对象插件核心能力（plugins.interaction_target）快速测试
========================================================
覆盖全体角色交互对象读写与反向索引、同地与休眠校验、IsCoLocationExempt 豁免钩子、
TargetLeft 自动解绑打断与零 _always 读追踪、Rust/Python 双后端等价性与依赖隔离契约。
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
from plugins import (
    character_activation_status as cas,
    character_location,
    interaction_target,
)
from plugins.interaction_target import _ops as ops_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game

LOC_KEY = character_location.LOCATION_KEY
TARGET_KEY = interaction_target.TARGET_KEY
HELD_BY_KEY = interaction_target.HELD_BY_KEY


def assert_indices_match_truth(
    case: KernelTestCase, state: core.GameState
) -> None:
    """校验 targeted_by 与 holding 非持久化索引与角色正向数据完全一致。"""
    case.assertNotIn(interaction_target.TARGETED_BY_INDEX_KEY, state.data)
    case.assertNotIn(interaction_target.HOLDING_INDEX_KEY, state.data)
    raw_t = state.index.get(interaction_target.TARGETED_BY_INDEX_KEY)
    raw_h = state.index.get(interaction_target.HOLDING_INDEX_KEY)
    case.assertIsInstance(raw_t, Mapping)
    case.assertIsInstance(raw_h, Mapping)
    assert isinstance(raw_t, Mapping)
    assert isinstance(raw_h, Mapping)
    exp_t: dict[str, list[str]] = {}
    exp_h: dict[str, list[str]] = {}
    for who, char in state.characters.items():
        tgt = char.data.get(TARGET_KEY)
        if isinstance(tgt, str) and tgt:
            exp_t.setdefault(tgt, []).append(who)
        holders = char.data.get(HELD_BY_KEY)
        if isinstance(holders, tuple):
            for h in holders:
                if isinstance(h, str) and h:
                    exp_h.setdefault(h, []).append(who)
    case.assertEqual(
        dict(raw_t), {k: tuple(sorted(v)) for k, v in exp_t.items()}
    )
    case.assertEqual(
        dict(raw_h), {k: tuple(sorted(v)) for k, v in exp_h.items()}
    )


class InteractionTargetCoreTest(KernelTestCase):
    """验证 plugins.interaction_target 核心目标跟踪、同地守卫与双后端一致性。"""

    def test_target_set_clear_reverse_index_and_dual_backend_parity(
        self,
    ) -> None:
        """验证全体角色目标设置、清空、反向查询与 Rust/Python 双后端一致性。"""
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(ops_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                unindexed = game(
                    0,
                    {"npc_b": 10, "npc_a": 10, "player": 10},
                    {
                        "npc_b": {LOC_KEY: "hall", TARGET_KEY: "player"},
                        "npc_a": {LOC_KEY: "hall", TARGET_KEY: "player"},
                        "player": {LOC_KEY: "hall"},
                    },
                )
                self.assertEqual(
                    interaction_target.targeted_by(unindexed, "player"),
                    ("npc_a", "npc_b"),
                )
                self.assertEqual(
                    interaction_target.target_of(unindexed, "npc_a"), "player"
                )
                self.assertIsNone(
                    interaction_target.target_of(unindexed, "player")
                )

                core.load((character_location, interaction_target))
                core.reset_state(unindexed)
                s0 = core.state()
                assert_indices_match_truth(self, s0)

                s1 = core.preview(
                    s0,
                    (
                        interaction_target.set_target("player", "npc_a"),
                        interaction_target.clear_target("npc_b"),
                        core.AddCharacter(
                            "npc_c", {LOC_KEY: "hall", TARGET_KEY: "player"}
                        ),
                    ),
                )
                assert_indices_match_truth(self, s1)
                self.assertEqual(
                    interaction_target.target_of(s1, "player"), "npc_a"
                )
                self.assertIsNone(interaction_target.target_of(s1, "npc_b"))
                self.assertEqual(
                    interaction_target.targeted_by(s1, "player"),
                    ("npc_a", "npc_c"),
                )
                self.assertEqual(
                    interaction_target.targeted_by(s1, "npc_a"), ("player",)
                )
                s2 = core.preview(s1, (core.RemoveCharacter("npc_c"),))
                assert_indices_match_truth(self, s2)
                self.assertEqual(
                    interaction_target.targeted_by(s2, "player"), ("npc_a",)
                )

    def test_validate_target_colocation_hibernation_and_exempt_hook(
        self,
    ) -> None:
        """验证同地、自身、休眠态与 IsCoLocationExempt 洋葱钩子语义及事件抑制。"""
        bag_plugin = Toy()
        turn = [0]

        @bag_plugin.input_hook(interaction_target.is_colocation_exempt)
        def check_carried(
            st: core.GameState, who: str, target: str
        ) -> tuple[core.GameState, str, str] | core.Intercept[bool]:
            if st.characters[who].data.get("carrying") == target:
                return core.Intercept(True)
            return (st, who, target)

        @bag_plugin.action("DropCarry")
        def drop_carry(_act: core.Action) -> core.Effects:
            turn[0] += 1
            if turn[0] == 1:
                return (core.StateChange("alice", "carrying", "carol", None),)
            return ()

        @bag_plugin.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if who == "driver":
                return core.Intercept(core.new_action(drop_carry, who, 1))
            return core.Intercept(core.new_action(core.idle, who, 10))

        base = game(
            0,
            {"alice": 10, "bob": 10, "carol": 10, "drifter": 10, "driver": 0},
            {
                "alice": {
                    LOC_KEY: "bridge",
                    "carrying": "carol",
                    TARGET_KEY: "carol",
                },
                "bob": {LOC_KEY: "bridge"},
                "carol": {LOC_KEY: "dorm"},
                "drifter": {},
                "driver": {LOC_KEY: "bridge"},
            },
        )
        core.load(
            (character_location, cas, interaction_target, bag_plugin.module)
        )
        core.reset_state(base)
        s0 = core.state()

        self.assertTrue(interaction_target.validate_target(s0, "alice", "bob"))
        self.assertTrue(
            interaction_target.validate_target(s0, "alice", "alice")
        )
        self.assertTrue(
            interaction_target.validate_target(s0, "drifter", "drifter")
        )
        self.assertTrue(
            interaction_target.validate_target(s0, "alice", "carol")
        )
        self.assertFalse(interaction_target.validate_target(s0, "bob", "carol"))
        self.assertFalse(
            interaction_target.validate_target(s0, "alice", "drifter")
        )
        self.assertFalse(interaction_target.validate_target(s0, "alice", None))
        self.assertFalse(
            interaction_target.validate_target(s0, "alice", "ghost")
        )

        hibernated = core.preview(s0, cas.hibernate(s0, "carol"))
        self.assertFalse(
            interaction_target.validate_target(hibernated, "alice", "carol")
        )

        core.step()
        self.assertEqual(
            interaction_target.target_of(core.state(), "alice"), "carol"
        )
        self.assertEqual(core._context.triggers._always, set())

        core.step()
        s_after = core.state()
        self.assertIsNone(interaction_target.target_of(s_after, "alice"))
        self.assertIs(
            s_after.characters["alice"].action.status,
            core.ActionStatus.INTERRUPTED,
        )
        self.assertEqual(core._context.triggers._always, set())

    def test_target_left_auto_unbinds_interrupts_and_zero_always_tracking(
        self,
    ) -> None:
        """验证对象离场或移除时触发 TargetLeft 清目标并打断，且触发器零 _always 回退。"""
        toy = Toy()
        target_left_seen: list[tuple[str, str]] = []
        step_tag = [0]

        @toy.input_hook(interaction_target.on_target_left)
        def record_left(
            payload: tuple[str, str],
        ) -> tuple[tuple[str, str]]:
            target_left_seen.append(payload)
            return (payload,)

        @toy.action("Chat")
        def chat(_act: core.Action) -> core.Effects:
            return ()

        @toy.action("MoveOrRemove")
        def mover(_act: core.Action) -> core.Effects:
            step_tag[0] += 1
            st = core.state()
            if step_tag[0] == 1:
                return character_location.relocate(st, "bob", "dorm")
            if step_tag[0] == 2:
                return (core.RemoveCharacter("carol"),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            if who == "driver":
                return core.Intercept(core.new_action(mover, who, 1))
            return core.Intercept(core.new_action(chat, who, 20))

        init = game(
            0,
            {"alice": 20, "bob": 20, "carol": 20, "dave": 20, "driver": 0},
            {
                "alice": {LOC_KEY: "bridge", TARGET_KEY: "bob"},
                "bob": {LOC_KEY: "bridge"},
                "carol": {LOC_KEY: "bridge"},
                "dave": {LOC_KEY: "bridge", TARGET_KEY: "carol"},
                "driver": {LOC_KEY: "bridge"},
            },
        )
        core.load((character_location, interaction_target, toy.module))
        core.reset_state(init)

        core.step()
        self.assertEqual(core._context.triggers._always, set())
        self.assertEqual(
            character_location.location_of(core.state(), "bob"), "dorm"
        )

        core.step()
        self.assertEqual(target_left_seen, [("alice", "bob")])
        st1 = core.state()
        self.assertIsNone(interaction_target.target_of(st1, "alice"))
        self.assertIs(
            st1.characters["alice"].action.status, core.ActionStatus.INTERRUPTED
        )
        self.assertIs(
            st1.characters["dave"].action.status, core.ActionStatus.IN_PROGRESS
        )
        self.assertEqual(core._context.triggers._always, set())

        for _ in range(4):
            core.step()
        self.assertIn(("dave", "carol"), target_left_seen)
        st2 = core.state()
        self.assertIsNone(interaction_target.target_of(st2, "dave"))
        self.assertIs(
            st2.characters["dave"].action.status, core.ActionStatus.INTERRUPTED
        )
        self.assertEqual(core._context.triggers._always, set())

    def test_ops_rust_python_direct_parity(self) -> None:
        """直接对比 _ops 全部纯函数在 Rust 后端与纯 Python 回退下的输出等价性。"""
        target_pairs = [("zoe", "bob"), ("amy", "bob"), ("kai", "eve")]
        target_deltas = [
            ("zoe", "bob", "eve"),
            ("amy", "bob", None),
            ("new", None, "eve"),
        ]
        hold_pairs = [("b", ("a2", "a1")), ("c", ("a1",))]
        hold_deltas = [
            ("b", ("a1", "a2"), ("a2",)),
            ("c", ("a1",), ()),
            ("d", (), ("a3",)),
        ]

        results: list[tuple[Any, ...]] = []
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(ops_mod, "_rust", None)
            )
            with ctx:
                tb = ops_mod.build_targeted_by(target_pairs)
                tb_upd = ops_mod.apply_targeted_by_delta(tb, target_deltas)
                hd = ops_mod.build_holding(hold_pairs)
                hd_upd = ops_mod.apply_holding_delta(hd, hold_deltas)
                added = ops_mod.holders_add(("b",), "a")
                removed = ops_mod.holders_remove(added, "a")
                rem_many = ops_mod.holders_remove_many(
                    ("a", "b", "c"), ("c", "a")
                )
                dur = (
                    ops_mod.compute_hold_duration(10, ()),
                    ops_mod.compute_hold_duration(10, (5, 10)),
                    ops_mod.compute_hold_duration(10, (12, 25, 18)),
                )
                results.append(
                    (
                        dict(tb),
                        tb_upd,
                        dict(hd),
                        hd_upd,
                        added,
                        removed,
                        rem_many,
                        dur,
                    )
                )
        self.assertEqual(results[0], results[1])

    def test_validation_isolation_and_manifest_contract(self) -> None:
        """验证参数校验、零违禁依赖与 plugin.toml 清单契约。"""
        with self.assertRaises(ValueError):
            interaction_target.set_target("", "b")
        with self.assertRaises(ValueError):
            interaction_target.set_target("a", "")
        bad_id: Any = 123
        with self.assertRaises(TypeError):
            interaction_target.set_target(bad_id, "b")
        with self.assertRaises(ValueError):
            interaction_target.engage_hold("a", "a")

        plugin_dir = Path(interaction_target.__file__).resolve().parent
        forbidden = (
            "working_buffer",
            "player_context",
            "pure_expr",
            "expr_symbols",
            "Script.Modules",
        )
        for py_file in sorted(plugin_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in forbidden:
                            self.assertNotIn(bad, alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in forbidden:
                        self.assertNotIn(bad, mod)

        discovered = {m.id: m for m in discover_plugins()}
        manifest = discovered["interaction_target"]
        self.assertEqual(manifest.dependencies, ("character_location",))
        self.assertEqual(
            manifest.rust, RustComponent(crate="interaction_target")
        )
        self.assertEqual(
            manifest.python,
            PythonComponent(
                package="plugins.interaction_target", optional=None
            ),
        )
