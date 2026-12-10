# -*- coding: UTF-8 -*-
"""
内核实时 World 运行时评审跟进修复回归测试（#1578–#1581）
======================================================
覆盖 O(1) EventTable.has_world_triggers / needs_world_step、
逐行非索引表追踪避免 collect_feed_slots 笛卡尔积、
名册增删时默认/派生角色表全局 world_trigger 失效重算，
以及 @on_commit 维护器写回的变更流并入 @on_world_commit 监听。
"""

from __future__ import annotations

from typing import Any
from unittest import mock

from Script.Kernel import core, journal, schema
from Script.Kernel.plugins import EventTable
from Script.Kernel.triggers import EventSpec
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class _NoLookupSpecs(dict[str, EventSpec]):
    """拒绝任何键查找的字典，用于验证 O(1) 路径不扫描 event specs"""

    def __getitem__(self, key: str) -> EventSpec:
        raise AssertionError(f"unexpected O(E) spec lookup for {key!r}")

    def get(self, key: str, default: Any = None) -> Any:
        raise AssertionError(f"unexpected O(E) spec.get for {key!r}")


def _as_int(val: object) -> int:
    assert isinstance(val, int)
    return val


class KernelWorldRuntimeFixesTest(KernelTestCase):
    """覆盖 #1578、#1579、#1580、#1581 四项内核运行时修复"""

    def test_o1_needs_world_step_tracks_world_trigger_count(self) -> None:
        """#1578：EventTable 维护 O(1) world_trigger 计数，load/add/unload 同步且不遍历 specs"""
        table = EventTable()
        plain = EventSpec("ev.plain", "global")
        wt = EventSpec("ev.wt", "global", world_trigger=lambda _v: None)

        table.add("ev.plain", "mod_a", plain)
        table.add("ev.wt", "mod_b", wt)
        self.assertFalse(table.has_world_triggers)

        table.load(("mod_a",))
        self.assertFalse(table.has_world_triggers)

        table.load(("mod_a", "mod_b"))
        self.assertTrue(table.has_world_triggers)

        # 替换已载入事件规格移除 world_trigger -> O(1) 计数归零
        table.add("ev.wt", "mod_b", EventSpec("ev.wt", "global"))
        self.assertFalse(table.has_world_triggers)

        # 动态为已载入模块新增 world_trigger -> O(1) 计数递增
        table.add("ev.wt2", "mod_a", wt)
        self.assertTrue(table.has_world_triggers)

        # 替换 specs 为禁查字典，验证常规活跃表路径 O(1) 不查 specs
        saved_specs = table.specs
        table.specs = _NoLookupSpecs()
        try:
            self.assertTrue(
                core._world_rt.needs_world_step(table, table.active)
            )
            table._world_trigger_count = 0
            self.assertFalse(
                core._world_rt.needs_world_step(table, table.active)
            )
        finally:
            table.specs = saved_specs

        # 卸载后归零；patch 替换事件列表时回退扫描新列表
        table.load(())
        self.assertFalse(table.has_world_triggers)
        self.assertTrue(core._world_rt.needs_world_step(table, ["ev.wt2"]))
        self.assertFalse(core._world_rt.needs_world_step(table, []))

    def test_collect_feed_slots_per_row_unindexed_tables_no_cartesian(
        self,
    ) -> None:
        """#1579：角色 A 写非索引表 x 且角色 B 写非索引表 y 时，CommitDelta.char_keys 不得产生笛卡尔积"""
        toy = Toy()
        x_key, y_key = toy.name("unidx_x"), toy.name("unidx_y")
        seen_char_keys: list[dict[str, frozenset[str]]] = []

        @core.on_commit(char_keys=(x_key, y_key))
        @toy.own
        def _watch(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            seen_char_keys.append(dict(delta.char_keys))
            return after

        self.start(game(0, {"a": 5, "b": 5}), toy)
        w = core.world()
        w.set_table("a", x_key, 10)
        w.set_table("b", y_key, 20)
        _ = core.state()

        self.assertEqual(len(seen_char_keys), 1)
        self.assertEqual(seen_char_keys[0].get(x_key), frozenset({"a"}))
        self.assertEqual(seen_char_keys[0].get(y_key), frozenset({"b"}))
        self.assertNotIn("b", seen_char_keys[0].get(x_key, frozenset()))
        self.assertNotIn("a", seen_char_keys[0].get(y_key, frozenset()))

    def test_roster_change_invalidates_defaulted_and_derived_char_triggers(
        self,
    ) -> None:
        """#1580：角色增删时须使订阅默认表与 derived=True 角色表的全局 world_trigger 失效重算"""
        with mock.patch.object(core, "_engine", None):
            toy = Toy()
            def_k = toy.name("c_defaulted")
            drv_k = toy.name("c_derived")
            reg = schema.Schema()
            reg.declare_scalar(def_k, "character", schema.Int(5))
            reg.declare_scalar(drv_k, "character", schema.Int(3), derived=True)
            reg.declare_scalar("g_def_seen", "global", schema.Int(0))
            reg.declare_scalar("g_drv_seen", "global", schema.Int(0))

            fired: list[tuple[str, int]] = []

            @core.event(
                toy.name("WatchDefaulted"),
                lambda _g: None,
                priority=10,
                world_trigger=lambda v: (
                    total
                    if (
                        total := sum(
                            _as_int(v.get_table(who, def_k))
                            for who in v.character_keys()
                        )
                    )
                    != _as_int(v.get_table(None, "g_def_seen"))
                    else None
                ),
                read_tables=(def_k,),
            )
            @toy.own
            def _on_def(total: int) -> core.Effects:
                fired.append(("defaulted", total))
                cur = core.value(core.state(), None, "g_def_seen")
                return (core.StateChange(None, "g_def_seen", cur, total),)

            @core.event(
                toy.name("WatchDerived"),
                lambda _g: None,
                priority=5,
                world_trigger=lambda v: (
                    total
                    if (
                        total := sum(
                            _as_int(v.get_table(who, drv_k))
                            for who in v.character_keys()
                        )
                    )
                    != _as_int(v.get_table(None, "g_drv_seen"))
                    else None
                ),
                read_tables=(drv_k,),
            )
            @toy.own
            def _on_drv(total: int) -> core.Effects:
                fired.append(("derived", total))
                cur = core.value(core.state(), None, "g_drv_seen")
                return (core.StateChange(None, "g_drv_seen", cur, total),)

            with mock.patch.object(core._world_rt, "_schema", reg):
                s0 = core.with_value(
                    core.with_value(game(0, {"a": 5}), None, "g_def_seen", 5),
                    None,
                    "g_drv_seen",
                    3,
                )
                self.start(s0, toy)
                # 初始步：单角色 a，默认 5、派生 3，与已记录值一致 -> 不触发
                core.step()
                self.assertEqual(fired, [])

                # 新增角色 b（其 Character.data 不含 def_k / drv_k）-> 两个全局触发器均应重算触发
                core.world().add_character("b")
                _ = core.state()
                core.step()
                core.step()
                self.assertEqual(fired, [("defaulted", 10), ("derived", 6)])

                # 移除角色 b -> 两个全局触发器均应再次重算触发
                fired.clear()
                core.world().remove_character("b")
                _ = core.state()
                core.step()
                core.step()
                self.assertEqual(fired, [("defaulted", 5), ("derived", 3)])

    def test_on_commit_maintainer_writes_included_in_world_commit_feed(
        self,
    ) -> None:
        """#1581：@on_commit 维护器写回的表、行动与名册变更必须并入派发给 @on_world_commit 的 feed"""
        toy = Toy()
        src_k = toy.name("src")
        derived_k = toy.name("derived")
        reg = schema.Schema()
        reg.declare_scalar(src_k, "character", schema.Int(0))
        reg.declare_scalar(derived_k, "character", schema.Int(0))

        received: list[
            tuple[tuple[tuple[int, int, int], ...], frozenset[str], int, int]
        ] = []

        @core.on_commit(char_keys=(src_k,))
        @toy.own
        def _maintain(
            _before: core.GameState,
            after: core.GameState,
            delta: core.CommitDelta,
        ) -> core.GameState:
            if src_k not in delta.char_keys:
                return after
            nxt = core.with_value(after, "a", derived_k, 99)
            new_act = core.Action(
                "a",
                core.idle.name,
                None,
                after.clock,
                7,
                core.ActionStatus.IN_PROGRESS,
                None,
                False,
            )
            nxt = core.with_action(nxt, "a", new_act)
            if "spawned" not in nxt.characters:
                spawn_act = core.Action(
                    "spawned",
                    core.idle.name,
                    None,
                    after.clock,
                    5,
                    core.ActionStatus.IN_PROGRESS,
                    None,
                    False,
                )
                chars = nxt.characters.set(
                    "spawned", core.Character(spawn_act, core.EMPTY_DATA)
                )
                nxt = core.GameState(nxt.clock, chars, nxt.data, nxt.index)
            return nxt

        @core.on_world_commit(tables=(derived_k,), roster=True)
        @toy.own
        def _on_wc(
            w: core.World,
            feed: tuple[tuple[int, int, int], ...],
            roster: frozenset[str],
            _cause: core.CommitCause,
        ) -> None:
            r_a = w.row_of("a")
            r_s = w.row_of("spawned")
            received.append((feed, roster, r_a, r_s))

        with mock.patch.object(core._world_rt, "_schema", reg):
            self.start(game(0, {"a": 5}), toy)
            w = core.world()
            derived_slot = w.layout.character.column_index[(derived_k, None)]
            w.set_table("a", src_k, 1)
            _ = core.state()

            self.assertEqual(len(received), 1)
            feed, roster, r_a, r_s = received[0]
            self.assertEqual(roster, frozenset({"spawned"}))
            self.assertIn((journal.SCOPE_CHARACTER, r_a, derived_slot), feed)
            self.assertIn((journal.SCOPE_ACTION, r_a, 0), feed)
            self.assertIn((journal.SCOPE_ROSTER, r_s, 0), feed)
