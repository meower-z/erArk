"""
主角上下文插件（plugins.player_context）内核集成与双后端一致性测试
================================================================
覆盖主角标识规则设置/清空/离场自动清理、非持久化同房增量索引跨迁移与名册变更同步、
无 character_location 回退与双载入序兼容、CanSee 与 RequestPlayerAction 洋葱钩子扩展、
细粒度触发器唤醒、Rust 与纯 Python 等价性及零领域依赖契约。
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import core
from Script.Kernel.state import same_map
from Script.Modules.plugins import (
    PythonComponent,
    RustComponent,
    discover_plugins,
)
from plugins import (
    character_location,
    player_context as pc,
    working_buffer as working,
)
from plugins.player_context import _index as index_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game

LOC_KEY = pc.LOCATION_KEY
PROTAG_KEY = pc.PROTAGONIST_KEY
IDX_KEY = pc.SAME_ROOM_INDEX_KEY


def _game_with_protag(
    clock: int,
    ends: Mapping[str, int],
    data: Mapping[str, Mapping[str, core.JSON]] | None = None,
    protag: str | None = None,
) -> core.GameState:
    """构造带可选初始主角键的玩具 GameState 快照。"""
    st = game(clock, ends, data)
    if protag is None:
        return st
    return core.with_value(st, None, PROTAG_KEY, protag)


def _assert_index_truth(case: KernelTestCase, state: core.GameState) -> None:
    """校验 GameState.index 同房索引与快照中主角和角色地点真值完全一致。"""
    case.assertNotIn(IDX_KEY, state.data)
    raw = state.index.get(IDX_KEY)
    case.assertIsInstance(raw, Mapping)
    assert isinstance(raw, Mapping)
    protag = pc.protagonist(state)
    case.assertEqual(raw.get("protagonist"), protag)
    if protag is None:
        case.assertEqual(pc.same_room_characters(state), ())
        case.assertEqual(
            pc.same_room_characters(state, include_protagonist=True), ()
        )
        case.assertIsNone(pc.default_room_target(state))
        for who in state.characters:
            case.assertFalse(pc.in_same_room(state, who))
        return
    p_loc = state.characters[protag].data.get(LOC_KEY)
    norm_loc = p_loc if isinstance(p_loc, str) and p_loc else None
    case.assertEqual(raw.get("location"), norm_loc)
    others = tuple(
        sorted(
            who
            for who, ch in state.characters.items()
            if who != protag
            and (norm_loc is None or ch.data.get(LOC_KEY) == norm_loc)
        )
    )
    everyone = tuple(sorted((*others, protag)))
    case.assertEqual(pc.same_room_characters(state), others)
    case.assertEqual(
        pc.same_room_characters(state, include_protagonist=True), everyone
    )
    case.assertEqual(
        pc.default_room_target(state), others[0] if others else None
    )
    for who in state.characters:
        case.assertEqual(pc.in_same_room(state, who), who in everyone)
    case.assertFalse(pc.in_same_room(state, "ghost"))


class PlayerContextPluginTest(KernelTestCase):
    """验证 plugins.player_context 的主角规则、同房索引、可见性与输入路由。"""

    def _run_located_lifecycle(self, load_pair: tuple[Any, Any]) -> None:
        toy = Toy()
        step_no = [0]

        @toy.action("Driver")
        def driver(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            st = core.state()
            if step_no[0] == 1:
                return (pc.set_protagonist("alice"),)
            if step_no[0] == 2:
                return character_location.relocate(st, "bob", "bridge")
            if step_no[0] == 3:
                return character_location.relocate(st, "carol", "lab")
            if step_no[0] == 4:
                return (
                    core.AddCharacter("amy", {LOC_KEY: "bridge"}),
                    core.AddCharacter("drifter"),
                )
            if step_no[0] == 5:
                return character_location.relocate(st, "alice", "lab")
            if step_no[0] == 6:
                return (core.RemoveCharacter("alice"),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(driver, who, 1))

        base = game(
            0,
            {"alice": 0, "bob": 10, "carol": 10},
            {
                "alice": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "dorm"},
                "carol": {LOC_KEY: "medbay"},
            },
        )
        core.load((*load_pair, toy.module))
        core.reset_state(core.with_index(base, IDX_KEY, {"stale": True}))

        s0 = core.state()
        _assert_index_truth(self, s0)
        self.assertFalse(pc.can_see(s0, "alice"))

        prev = core.preview(
            s0,
            (
                pc.set_protagonist("alice"),
                *character_location.relocate(s0, "bob", "bridge"),
            ),
        )
        _assert_index_truth(self, prev)
        self.assertEqual(pc.same_room_characters(prev), ("bob",))
        self.assertIsNone(pc.protagonist(s0))

        core.step()
        s1 = core.state()
        _assert_index_truth(self, s1)
        self.assertTrue(pc.is_protagonist(s1, "alice"))
        self.assertTrue(pc.can_see(s1, "alice"))
        self.assertFalse(pc.can_see(s1, "bob"))

        core.step()
        core.step()
        s2 = core.state()
        _assert_index_truth(self, s2)
        self.assertEqual(pc.default_room_target(s2), "bob")
        self.assertTrue(pc.can_see(s2, "bob"))

        idx_before = s2.index.get(IDX_KEY)
        core.step()
        core.step()
        s3 = core.state()
        _assert_index_truth(self, s3)
        self.assertTrue(same_map(s3.index.get(IDX_KEY), idx_before))

        core.step()
        core.step()
        s4 = core.state()
        _assert_index_truth(self, s4)
        self.assertEqual(pc.same_room_characters(s4), ("amy", "bob"))
        self.assertEqual(pc.default_room_target(s4), "amy")
        self.assertFalse(pc.can_see(s4, "drifter"))

        core.step()
        s5 = core.state()
        _assert_index_truth(self, s5)
        self.assertEqual(pc.same_room_characters(s5), ("carol",))
        self.assertTrue(pc.can_see(s5, "carol"))

        core.step()
        s6 = core.state()
        _assert_index_truth(self, s6)
        self.assertIsNone(s6.data.get(PROTAG_KEY))
        self.assertFalse(pc.can_see(s6, "carol"))

    def test_incremental_index_parity_across_backends_and_load_orders(
        self,
    ) -> None:
        """验证双后端（Rust/Python）与双载入序下同房增量索引与真值完全一致。"""
        orders = ((character_location, pc), (pc, character_location))
        for use_rust in (True, False):
            for order in orders:
                ctx = (
                    nullcontext()
                    if use_rust
                    else mock.patch.object(index_mod, "_rust", None)
                )
                with self.subTest(use_rust=use_rust, order=order), ctx:
                    self._run_located_lifecycle(order)

    def test_unlocated_mode_without_character_location_loaded(self) -> None:
        """验证不载入 character_location 时同房与可见性回退至全体活跃角色并支持增量维护。"""
        toy = Toy()
        step_no = [0]

        @toy.action("Step")
        def do_step(_act: core.Action) -> core.Effects:
            step_no[0] += 1
            if step_no[0] == 1:
                return (core.AddCharacter("dave"),)
            if step_no[0] == 2:
                return (core.RemoveCharacter("bob"),)
            if step_no[0] == 3:
                return (pc.set_protagonist(None),)
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(do_step, who, 1))

        unindexed = _game_with_protag(
            0, {"alice": 0, "charlie": 10, "bob": 10}, protag="alice"
        )
        self.assertEqual(pc.same_room_characters(unindexed), ("bob", "charlie"))
        self.assertEqual(
            pc.same_room_characters(unindexed, include_protagonist=True),
            ("alice", "bob", "charlie"),
        )
        self.assertTrue(pc.can_see(unindexed, "bob"))
        self.assertFalse(pc.can_see(unindexed, "ghost"))

        core.load((pc, toy.module))
        core.reset_state(unindexed)
        self.assertEqual(core.state(), unindexed)
        _assert_index_truth(self, core.state())

        core.step()
        _assert_index_truth(self, core.state())
        self.assertEqual(
            pc.same_room_characters(core.state()), ("bob", "charlie", "dave")
        )
        core.step()
        _assert_index_truth(self, core.state())
        self.assertEqual(pc.default_room_target(core.state()), "charlie")
        core.step()
        core.step()
        _assert_index_truth(self, core.state())
        self.assertIsNone(pc.protagonist(core.state()))
        self.assertFalse(pc.can_see(core.state(), "charlie"))

    def test_can_see_hooks_request_player_action_routing_and_unload(
        self,
    ) -> None:
        """验证 CanSee 修饰钩子、RequestPlayerAction 输入路由与卸载后内核无主角语义。"""
        blindfold, ui_panel, npc_ai = Toy(), Toy(), Toy()
        blind, god_mode = [False], [False]
        player_picks: list[str] = []
        npc_picks: list[str] = []

        @blindfold.input_hook(pc.can_see)
        def mod_visibility(
            st: core.GameState, who: str
        ) -> tuple[core.GameState, str] | core.Intercept[bool]:
            if god_mode[0]:
                return core.Intercept(who in st.characters)
            if blind[0]:
                return core.Intercept(pc.is_protagonist(st, who))
            return (st, who)

        @ui_panel.action("PlayerMove")
        def player_move(_act: core.Action) -> core.Effects:
            return ()

        @npc_ai.action("NpcPatrol")
        def npc_patrol(_act: core.Action) -> core.Effects:
            return ()

        @ui_panel.input_hook(pc.request_player_action)
        def on_player_input(who: str) -> core.Intercept[core.Action]:
            player_picks.append(who)
            return core.Intercept(core.new_action(player_move, who, 3))

        @npc_ai.input_hook(core.pick_next_action)
        def on_npc_pick(who: str) -> core.Intercept[core.Action]:
            npc_picks.append(who)
            return core.Intercept(core.new_action(npc_patrol, who, 2))

        init = _game_with_protag(
            0,
            {"alice": 0, "bob": 0, "carol": 10},
            {
                "alice": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "bridge"},
                "carol": {LOC_KEY: "dorm"},
            },
            protag="alice",
        )
        core.load((npc_ai.module, pc, blindfold.module, ui_panel.module))
        core.reset_state(init)
        st = core.state()

        self.assertTrue(pc.can_see(st, "bob"))
        self.assertFalse(pc.can_see(st, "carol"))
        blind[0] = True
        self.assertTrue(pc.can_see(st, "alice"))
        self.assertFalse(pc.can_see(st, "bob"))
        god_mode[0] = True
        self.assertTrue(pc.can_see(st, "carol"))
        self.assertFalse(pc.can_see(st, "ghost"))

        core.step()
        self.assertEqual(player_picks, ["alice"])
        self.assertEqual(
            core.state().characters["alice"].action.action_id, player_move.name
        )
        core.step()
        self.assertEqual(npc_picks, ["bob"])
        self.assertEqual(
            core.state().characters["bob"].action.action_id, npc_patrol.name
        )

        for plugins in ((pc,), ()):
            core.load(plugins)
            core.reset_state(_game_with_protag(0, {"alice": 0}, protag="alice"))
            core.step()
            self.assertEqual(
                core.state().characters["alice"].action.action_id,
                core.idle.name,
            )

    def test_working_buffer_triggers_validation_and_zero_deps(self) -> None:
        """验证 working_buffer 暂态快照、细粒度触发器、参数校验与零领域硬依赖。"""
        base = _game_with_protag(
            0,
            {"alice": 10, "bob": 0, "charlie": 10},
            {
                "alice": {LOC_KEY: "bridge"},
                "bob": {LOC_KEY: "dorm"},
                "charlie": {LOC_KEY: "dorm"},
            },
            protag="alice",
        )
        core.load((character_location, pc))
        core.reset_state(base)
        committed = core.state()

        self.enterContext(mock.patch.dict(working._keys))
        if LOC_KEY not in working._keys:
            working.register(LOC_KEY, None)
        with working.based_on(committed):
            working.put("bob", LOC_KEY, "bridge")
            draft = working.snapshot()
            _assert_index_truth(self, draft)
            self.assertEqual(pc.default_room_target(draft), "bob")
            self.assertIsNone(pc.default_room_target(committed))

        watcher = Toy()
        evals: list[str | None] = []
        fired: list[str] = []

        def watch_target(st: core.GameState) -> str | None:
            tgt = pc.default_room_target(st)
            evals.append(tgt)
            return tgt if tgt == "amy" and not st.data.get("saw_amy") else None

        @watcher.event("SawAmy", watch_target)
        def on_saw_amy(tgt: str) -> core.Effects:
            fired.append(tgt)
            return (core.StateChange(None, "saw_amy", None, True),)

        turn = [0]

        @watcher.action("MoveNpc")
        def move_npc(_act: core.Action) -> core.Effects:
            turn[0] += 1
            st = core.state()
            if turn[0] == 1:
                return character_location.relocate(st, "bob", "bridge")
            if turn[0] == 2:
                return character_location.relocate(st, "charlie", "bridge")
            if turn[0] == 3:
                return (core.AddCharacter("amy", {LOC_KEY: "bridge"}),)
            return ()

        @watcher.input_hook(core.pick_next_action)
        def pick_mover(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(move_npc, who, 1))

        core.load((character_location, pc, watcher.module))
        core.reset_state(base)
        for expected in ([None], [None, "bob"], [None, "bob"], [None, "bob"]):
            core.step()
            self.assertEqual(evals, expected)
        core.step()
        self.assertEqual(fired, [])
        core.step()
        self.assertEqual(fired, ["amy"])

        dangling = _game_with_protag(0, {"bob": 10}, protag="removed_hero")
        self.assertIsNone(pc.protagonist(dangling))
        core.reset_state(dangling)
        self.assertIsNone(core.state().data.get(PROTAG_KEY))

        bad_arg: Any = 42
        with self.assertRaises(ValueError):
            pc.set_protagonist("")
        with self.assertRaises(TypeError):
            pc.set_protagonist(bad_arg)
        with self.assertRaises(KeyError):
            core.preview(core.state(), (pc.set_protagonist("ghost"),))
        with self.assertRaises(RuntimeError):
            core.preview(
                core.state(), (core.StateChange(None, PROTAG_KEY, None, "bob"),)
            )
        with self.assertRaises(ValueError):
            pc.request_player_action("")
        with self.assertRaises(TypeError):
            pc.request_player_action(bad_arg)

        py_idx = pc.PlayerContextIndex.build(
            "alice", "bridge", [("charlie", "bridge"), ("bob", "dorm")]
        )
        snap_idx = pc.same_room_index(
            pc.rebuild_index(
                _game_with_protag(
                    0,
                    {"alice": 1, "charlie": 1, "bob": 1},
                    {
                        "alice": {LOC_KEY: "bridge"},
                        "charlie": {LOC_KEY: "bridge"},
                        "bob": {LOC_KEY: "dorm"},
                    },
                    protag="alice",
                )
            )
        )
        self.assertEqual(
            snap_idx.same_room_characters(True),
            py_idx.same_room_characters(True),
        )
        self.assertEqual(
            snap_idx.apply_delta([("bob", True)]).default_room_target(),
            py_idx.apply_delta([("bob", True)]).default_room_target(),
        )

        plugin_dir = Path(pc.__file__).resolve().parent
        cargo_text = (plugin_dir / "Cargo.toml").read_text(encoding="utf-8")
        forbidden = (
            "character_location",
            "working_buffer",
            "pure_expr",
            "expr_symbols",
            "graph",
        )
        for bad in forbidden:
            self.assertNotIn(bad, cargo_text)
        for py_file in sorted(plugin_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else (
                        [node.module or ""]
                        if isinstance(node, ast.ImportFrom)
                        else []
                    )
                )
                for mod in names:
                    for bad in forbidden:
                        self.assertNotIn(bad, mod)

        manifest = {m.id: m for m in discover_plugins()}["player_context"]
        self.assertEqual(manifest.dependencies, ())
        self.assertEqual(manifest.rust, RustComponent(crate="player_context"))
        self.assertEqual(
            manifest.python,
            PythonComponent(package="plugins.player_context", optional=None),
        )
