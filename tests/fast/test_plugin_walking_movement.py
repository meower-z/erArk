"""
步行移动外环插件（plugins.walking_movement）内核集成与双后端一致性测试
====================================================================
覆盖全点对路由表缓存与字典序平局打破、Rust/Python 双后端等价性、无队列最终目的地状态、
经 core.step() 逐跳完成多跳步行与起跳即刻迁址、抵达/非步行行动/传送自动清零目的地、
CheckPassability 拦截与替代行动、ShouldHandToDecider 交接决策器、不可达处理与零遗留依赖守卫。
"""

from __future__ import annotations

import ast
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import core
from plugins import character_location, walking_movement
from plugins.walking_movement import _routing as routing_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game

LOC_KEY = character_location.LOCATION_KEY
DEST_KEY = walking_movement.DESTINATION_KEY


def _make_gatekeeper() -> Toy:
    """构造测试用 PickNextAction 守门人，仅在 continuation 阶段调用 continuation_action。"""
    gate = Toy()

    @gate.input_hook(core.pick_next_action)
    def pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
        act = walking_movement.continuation_action(core.state(), who)
        if act is not None:
            return core.Intercept(act)
        return (who,)

    return gate


class WalkingMovementPluginTest(KernelTestCase):
    """验证 plugins.walking_movement 的路由表、目的地不变量、钩子点与内核集成。"""

    def tearDown(self) -> None:
        walking_movement.clear_map_graph()
        super().tearDown()

    def test_routing_table_cache_tie_breaking_and_rust_python_parity(
        self,
    ) -> None:
        """验证全点对路由表字典序平局打破、版本化缓存复用与双后端完全等价。"""
        graph_a: dict[str, dict[str, int]] = {
            "A": {"C": 1, "B": 2},
            "B": {"D": 2, "E": 1},
            "C": {"D": 3},
            "D": {"F": 1},
            "E": {"F": 2},
            "F": {},
            "ISLAND": {},
        }
        graph_reordered: dict[str, dict[str, int]] = {
            "ISLAND": {},
            "F": {},
            "E": {"F": 2},
            "D": {"F": 1},
            "C": {"D": 3},
            "B": {"E": 1, "D": 2},
            "A": {"B": 2, "C": 1},
        }
        rust_table = walking_movement.build_routing_table(graph_a, version=5)
        with mock.patch.object(routing_mod, "_rust", None):
            py_table = walking_movement.build_routing_table(graph_a, version=5)

        for tbl in (rust_table, py_table):
            self.assertEqual(tbl.version, 5)
            self.assertEqual(tbl.node_count, 7)
            self.assertEqual(tbl.edge_count, 7)
            self.assertEqual(
                tbl.locations(), ("A", "B", "C", "D", "E", "F", "ISLAND")
            )
            self.assertEqual(tbl.total_distance("A", "A"), 0)
            self.assertIsNone(tbl.next_hop("A", "A"))
            self.assertEqual(tbl.route("A", "A"), ())
            self.assertEqual(tbl.total_distance("A", "D"), 4)
            self.assertEqual(tbl.next_hop("A", "D"), "B")
            self.assertEqual(tbl.route("A", "D"), ("B", "D"))
            self.assertEqual(tbl.total_distance("A", "F"), 5)
            self.assertEqual(tbl.next_hop("B", "F"), "D")
            self.assertEqual(tbl.route("A", "F"), ("B", "D", "F"))
            self.assertEqual(tbl.hop_duration("A", "B"), 2)
            self.assertEqual(tbl.hop_duration("B", "D"), 2)
            self.assertIsNone(tbl.total_distance("A", "ISLAND"))
            self.assertIsNone(tbl.next_hop("A", "ISLAND"))
            self.assertIsNone(tbl.route("A", "ISLAND"))
            self.assertIsNone(tbl.total_distance("GHOST", "GHOST"))
            with self.assertRaises(KeyError):
                tbl.hop_duration("A", "D")

        unweighted = walking_movement.build_routing_table(
            {"A": ("B",), "B": ("C",), "C": ()}
        )
        self.assertEqual(unweighted.hop_duration("A", "B"), 1)
        self.assertEqual(unweighted.total_distance("A", "C"), 2)
        self.assertEqual(unweighted.route("A", "C"), ("B", "C"))

        t1 = walking_movement.set_map_graph(graph_a)
        t2 = walking_movement.set_map_graph(graph_reordered)
        self.assertIs(t1, t2)
        self.assertEqual(t1.version, t2.version)

        graph_changed = dict(graph_a)
        graph_changed["A"] = {"C": 1, "B": 4}
        t3 = walking_movement.set_map_graph(graph_changed)
        self.assertIsNot(t1, t3)
        self.assertEqual(t3.version, t1.version + 1)
        self.assertEqual(t3.next_hop("A", "D"), "C")

        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(routing_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                with self.assertRaises(ValueError):
                    walking_movement.build_routing_table(
                        {"A": {"B": 0}, "B": {}}
                    )
                with self.assertRaises(ValueError):
                    walking_movement.build_routing_table(
                        {"A": {"B": -2}, "B": {}}
                    )
                with self.assertRaises(KeyError):
                    walking_movement.build_routing_table({"A": {"NOPE": 1}})
                bad_bool: Any = {"A": {"B": True}, "B": {}}
                with self.assertRaises(TypeError):
                    walking_movement.build_routing_table(bad_bool)

    def test_multi_hop_walk_completes_hop_by_hop_with_immediate_relocation(
        self,
    ) -> None:
        """验证多跳步行在双后端下经 core.step() 逐跳起跳即刻迁址并在抵达时清零目的地。"""
        map_graph = {
            "hall": {"corridor": 2},
            "corridor": {"lab": 3, "hall": 2},
            "lab": {"corridor": 3},
        }
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(routing_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                walking_movement.clear_map_graph()
                walking_movement.set_map_graph(map_graph)
                gate = _make_gatekeeper()
                core.load((character_location, walking_movement, gate.module))
                initial = game(
                    0,
                    {"alice": 0},
                    {"alice": {LOC_KEY: "hall", DEST_KEY: "lab"}},
                )
                core.reset_state(initial)

                core.step()
                s1 = core.state()
                self.assertEqual(s1.clock, 0)
                self.assertEqual(
                    character_location.location_of(s1, "alice"), "corridor"
                )
                self.assertEqual(
                    character_location.occupants(s1, "corridor"), ("alice",)
                )
                self.assertEqual(
                    walking_movement.destination_of(s1, "alice"), "lab"
                )
                act1 = s1.characters["alice"].action
                self.assertEqual(
                    act1.action_id, walking_movement.WALK_ACTION_ID
                )
                self.assertEqual(act1.duration, 2)
                self.assertEqual(
                    act1.action_data,
                    core.frozen_data({"to": "corridor", "destination": "lab"}),
                )

                core.step()
                self.assertEqual(core.state().clock, 2)

                core.step()
                s3 = core.state()
                self.assertEqual(s3.clock, 2)
                self.assertEqual(
                    character_location.location_of(s3, "alice"), "lab"
                )
                self.assertIsNone(walking_movement.destination_of(s3, "alice"))
                self.assertEqual(s3.characters["alice"].action.duration, 3)

                core.step()
                self.assertEqual(core.state().clock, 5)

                core.step()
                s5 = core.state()
                self.assertEqual(
                    s5.characters["alice"].action.action_id, "kernel.Idle"
                )
                self.assertIsNone(walking_movement.destination_of(s5, "alice"))

    def test_destination_rule_non_walk_clear_and_teleport_arrival_clear(
        self,
    ) -> None:
        """验证目的地规则直写拦截、非步行行动自动清零、重设保留与传送抵达清零不变量。"""
        walking_movement.set_map_graph({"A": {"B": 1}, "B": {"C": 1}, "C": {}})
        driver = Toy()
        stage = [0]

        @driver.action("Chat")
        def chat(_act: core.Action) -> core.Effects:
            return ()

        @driver.action("Reassign")
        def reassign(_act: core.Action) -> core.Effects:
            return (walking_movement.set_destination("alice", "C"),)

        @driver.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            stage[0] += 1
            if stage[0] == 1:
                return core.Intercept(core.new_action(chat, who, 1))
            if stage[0] == 2:
                return core.Intercept(core.new_action(reassign, who, 1))
            cont = walking_movement.continuation_action(core.state(), who)
            return core.Intercept(
                cont if cont is not None else core.new_action(core.idle, who, 1)
            )

        core.load((character_location, walking_movement, driver.module))
        initial = game(
            0, {"alice": 0}, {"alice": {LOC_KEY: "A", DEST_KEY: "C"}}
        )
        core.reset_state(initial)

        with self.assertRaises(RuntimeError):
            core.preview(
                core.state(),
                (core.StateChange("alice", DEST_KEY, "C", "B"),),
            )

        arrived_by_set = core.preview(
            core.state(), (walking_movement.set_destination("alice", "A"),)
        )
        self.assertIsNone(
            walking_movement.destination_of(arrived_by_set, "alice")
        )

        teleported = core.preview(
            core.state(),
            character_location.relocate(core.state(), "alice", "C"),
        )
        self.assertIsNone(walking_movement.destination_of(teleported, "alice"))

        core.step()
        self.assertIsNone(
            walking_movement.destination_of(core.state(), "alice")
        )

        core.step()
        core.step()
        self.assertEqual(
            walking_movement.destination_of(core.state(), "alice"), "C"
        )

        core.step()
        core.step()
        self.assertEqual(
            character_location.location_of(core.state(), "alice"), "B"
        )
        self.assertEqual(
            walking_movement.destination_of(core.state(), "alice"), "C"
        )

    def test_check_passability_blocks_and_substitutes_via_continuation_and_direct_walk(
        self,
    ) -> None:
        """验证 CheckPassability 拦截与返回替代行动在续行助手及直接起步步行中均生效。"""
        walking_movement.set_map_graph(
            {"A": {"locked": 1, "full": 1}, "locked": {}, "full": {}}
        )
        door = Toy()
        knock_count = [0]

        @door.action("KnockDoor")
        def knock(_act: core.Action) -> core.Effects:
            knock_count[0] += 1
            return ()

        @door.input_hook(walking_movement.check_passability)
        def guard(
            state: core.GameState, who: str, from_loc: str, to_loc: str
        ) -> (
            tuple[core.GameState, str, str, str]
            | core.Intercept[tuple[bool, core.Action | None]]
        ):
            if to_loc == "locked":
                sub = core.Action(
                    who, knock.name, {"door": to_loc}, state.clock, 2
                )
                return core.Intercept((False, sub))
            if to_loc == "full":
                return core.Intercept((False, None))
            return (state, who, from_loc, to_loc)

        gate = _make_gatekeeper()
        core.load(
            (character_location, walking_movement, door.module, gate.module)
        )
        core.reset_state(
            game(
                0,
                {"alice": 0, "bob": 0},
                {
                    "alice": {LOC_KEY: "A", DEST_KEY: "locked"},
                    "bob": {LOC_KEY: "A", DEST_KEY: "full"},
                },
            )
        )

        cont_alice = walking_movement.continuation_action(core.state(), "alice")
        self.assertIsNotNone(cont_alice)
        assert cont_alice is not None
        self.assertEqual(cont_alice.action_id, knock.name)
        self.assertIsNone(
            walking_movement.continuation_action(core.state(), "bob")
        )

        core.step()
        s1 = core.state()
        self.assertEqual(s1.characters["alice"].action.action_id, knock.name)
        self.assertEqual(knock_count[0], 1)
        self.assertEqual(character_location.location_of(s1, "alice"), "A")
        self.assertIsNone(walking_movement.destination_of(s1, "alice"))

        core.step()
        s2 = core.state()
        self.assertEqual(s2.characters["bob"].action.action_id, "kernel.Idle")
        self.assertEqual(character_location.location_of(s2, "bob"), "A")
        self.assertIsNone(walking_movement.destination_of(s2, "bob"))

        direct = Toy()

        @direct.input_hook(core.pick_next_action)
        def force_direct_walk(who: str) -> core.Intercept[core.Action]:
            target = "locked" if who == "alice" else "full"
            return core.Intercept(
                walking_movement.make_walk_action(
                    core.state(), who, target, destination=target
                )
            )

        core.load(
            (character_location, walking_movement, door.module, direct.module)
        )
        core.reset_state(
            game(
                0,
                {"alice": 0, "bob": 0},
                {
                    "alice": {LOC_KEY: "A", DEST_KEY: "locked"},
                    "bob": {LOC_KEY: "A", DEST_KEY: "full"},
                },
            )
        )
        core.step()
        s_direct_a = core.state()
        self.assertEqual(
            s_direct_a.characters["alice"].action.action_id, knock.name
        )
        self.assertEqual(
            character_location.location_of(s_direct_a, "alice"), "A"
        )
        self.assertIsNone(walking_movement.destination_of(s_direct_a, "alice"))

        core.step()
        s_direct_b = core.state()
        self.assertEqual(
            s_direct_b.characters["bob"].action.action_id, "kernel.Idle"
        )
        self.assertEqual(character_location.location_of(s_direct_b, "bob"), "A")
        self.assertIsNone(walking_movement.destination_of(s_direct_b, "bob"))

    def test_should_hand_to_decider_and_unreachable_destination(self) -> None:
        """验证 ShouldHandToDecider 钩子将 NPC 交回决策器，同时玩家自动续行且不可达目标安全清理。"""
        walking_movement.set_map_graph(
            {"A": {"B": 1}, "B": {"C": 1}, "C": {}, "ISLAND": {}}
        )
        ai_hook = Toy()
        decider_calls: list[str] = []

        @ai_hook.input_hook(walking_movement.should_hand_to_decider)
        def hand_npcs(
            state: core.GameState, who: str
        ) -> tuple[core.GameState, str] | core.Intercept[bool]:
            if who != "player":
                return core.Intercept(True)
            return (state, who)

        @ai_hook.input_hook(core.pick_next_action)
        def gatekeeper(who: str) -> tuple[str] | core.Intercept[core.Action]:
            cont = walking_movement.continuation_action(core.state(), who)
            if cont is not None:
                return core.Intercept(cont)
            decider_calls.append(who)
            return (who,)

        core.load((character_location, walking_movement, ai_hook.module))
        core.reset_state(
            game(
                0,
                {"npc": 0, "player": 0, "lost": 0},
                {
                    "npc": {LOC_KEY: "A", DEST_KEY: "C"},
                    "player": {LOC_KEY: "A", DEST_KEY: "C"},
                    "lost": {LOC_KEY: "A", DEST_KEY: "ISLAND"},
                },
            )
        )

        self.assertIsNone(
            walking_movement.continuation_action(core.state(), "npc")
        )
        self.assertIsNone(
            walking_movement.continuation_action(core.state(), "lost")
        )
        player_cont = walking_movement.continuation_action(
            core.state(), "player"
        )
        self.assertIsNotNone(player_cont)
        assert player_cont is not None
        self.assertEqual(player_cont.action_id, walking_movement.WALK_ACTION_ID)

        for _ in range(3):
            core.step()
        st = core.state()
        self.assertEqual(decider_calls, ["lost", "npc"])
        self.assertEqual(character_location.location_of(st, "player"), "B")
        self.assertEqual(character_location.location_of(st, "npc"), "A")
        self.assertIsNone(walking_movement.destination_of(st, "lost"))
        self.assertIsNone(walking_movement.destination_of(st, "npc"))
        self.assertEqual(walking_movement.destination_of(st, "player"), "C")

    def test_does_not_hook_pick_next_action_and_has_clean_imports(self) -> None:
        """验证 walking_movement 不直接挂接 pick_next_action 且零依赖禁区模块。"""
        walking_movement.set_map_graph({"A": {"B": 1}, "B": {}})
        core.load((character_location, walking_movement))
        core.reset_state(
            game(0, {"alice": 0}, {"alice": {LOC_KEY: "A", DEST_KEY: "B"}})
        )
        core.step()
        st = core.state()
        self.assertEqual(st.characters["alice"].action.action_id, "kernel.Idle")
        self.assertEqual(character_location.location_of(st, "alice"), "A")

        plugin_dir = (
            Path(__file__).resolve().parents[2] / "plugins" / "walking_movement"
        )
        forbidden = (
            "working_buffer",
            "Script.Modules",
            "pure_expr",
            "expr_symbols",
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
