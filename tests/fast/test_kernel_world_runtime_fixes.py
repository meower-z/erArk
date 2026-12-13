# -*- coding: UTF-8 -*-
"""
内核实时 World 运行时评审跟进修复回归测试
======================================
覆盖逐行非索引表追踪避免 collect_feed_slots 笛卡尔积、名册增删时默认/派生角色表
全局触发器失效重算、脱离 World 句柄防护、end_action 自删角色与回滚不变量。
"""

from __future__ import annotations

from unittest import mock

from Script.Kernel import core, schema
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _as_int(val: object) -> int:
    assert isinstance(val, int)
    return val


class KernelWorldRuntimeFixesTest(KernelTestCase):
    """覆盖内核实时 World 运行时修复回归用例"""

    def test_collect_feed_slots_per_row_unindexed_tables_no_cartesian(
        self,
    ) -> None:
        """#1579：角色 A 写非索引表 x 且角色 B 写非索引表 y 时，collect_feed_slots 不得产生笛卡尔积"""
        from Script.Kernel._world_commit import collect_feed_slots

        toy = Toy()
        x_key, y_key = toy.name("unidx_x"), toy.name("unidx_y")
        self.start(game(0, {"a": 5, "b": 5}), toy)
        w = core.world()
        w.set_table("a", x_key, 10)
        w.set_table("b", y_key, 20)
        feed = w.journal.drain_feed()
        char_unidx = {
            row: frozenset(tbls)
            for row, tbls in w._char_store.dirty_unindexed_by_row.items()
        }
        changed_slots, _ = collect_feed_slots(
            w, feed, char_unidx, frozenset(), set()
        )
        self.assertIn(("c", "a", x_key), changed_slots)
        self.assertIn(("c", "b", y_key), changed_slots)
        self.assertNotIn(("c", "b", x_key), changed_slots)
        self.assertNotIn(("c", "a", y_key), changed_slots)

    def test_roster_change_invalidates_defaulted_and_derived_char_triggers(
        self,
    ) -> None:
        """#1580：角色增删时须使订阅默认表与 derived=True 角色表的全局触发器失效重算"""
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
            lambda v: (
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
            priority=10,
            read_tables=(def_k,),
        )
        @toy.own
        def _on_def(total: int) -> core.Effects:
            fired.append(("defaulted", total))
            cur = core.value(core.state(), None, "g_def_seen")
            return (core.StateChange(None, "g_def_seen", cur, total),)

        @core.event(
            toy.name("WatchDerived"),
            lambda v: (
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
            priority=5,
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
            core.step()
            self.assertEqual(fired, [])

            core.world().add_character("b")
            _ = core.state()
            core.step()
            core.step()
            self.assertEqual(fired, [("defaulted", 10), ("derived", 6)])

            fired.clear()
            core.world().remove_character("b")
            _ = core.state()
            core.step()
            core.step()
            self.assertEqual(fired, [("defaulted", 5), ("derived", 3)])

    def test_detached_world_handle_raises_stale_view_error(self) -> None:
        """I01：reset_state 或惰性释放脱离后的旧 World 句柄禁止写入并抛 StaleViewError"""
        toy = Toy()
        self.start(game(0, {"a": 5}), toy)
        old_w = core.world()
        core.reset_state(game(0, {"a": 5}))
        with self.assertRaises(core.StaleViewError):
            old_w.set_table("a", "lost", 1)
        self.assertNotIn("lost", core.state().characters["a"].data)

        temp_w = core.world()
        core._world_rt.commit_reset(core.state(), None, lazy=True)
        with self.assertRaises(core.StaleViewError):
            temp_w.set_clock(99)
        self.assertEqual(core.clock(), 0)

    def test_end_action_removing_self_via_world_does_not_raise_key_error(
        self,
    ) -> None:
        """I02：end_action 经 core.world().remove_character 移除自身时不抛 KeyError"""
        toy = Toy()

        @toy.action("Vanish")
        def vanish(_act: core.Action) -> core.Effects:
            return ()

        @core.action_end(vanish)
        @toy.own
        def vanish_end(act: core.Action) -> core.Effects:
            core.world().remove_character(act.who)
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(vanish, who, 0))
        )
        self.start(game(0, {"a": 0, "b": 10}), toy)
        core.step()
        core.step()
        self.assertNotIn("a", core.state().characters)
        self.assertFalse(core.world().has_character("a"))
        self.assertIn("b", core.state().characters)

    def test_trigger_bypassing_view_via_world_is_marked_untracked(self) -> None:
        """I03：触发器绕过 view 读取 core.read_only_world()/world() 时标记 untracked 并在表变时重算"""
        toy = Toy()
        g_k, c_k = toy.name("untracked_g"), toy.name("untracked_c")
        fired: list[str] = []

        def _global_trig(v: core.ReadOnlyWorldView) -> str | None:
            _ = v.clock
            return "g" if core.read_only_world().get_table(None, g_k) else None

        def _per_char_trig(v: core.ReadOnlyWorldView, who: str) -> str | None:
            _ = v.clock
            return who if core.world().get_table(who, c_k) else None

        @core.event(toy.name("UntrackedGlobal"), _global_trig)
        @toy.own
        def _on_g(_d: str) -> core.Effects:
            fired.append("global")
            return (core.StateChange(None, g_k, True, False),)

        @core.event(
            toy.name("UntrackedChar"), _per_char_trig, scope="per-protagonist"
        )
        @toy.own
        def _on_c(who: str) -> core.Effects:
            fired.append(f"char:{who}")
            return (core.StateChange(who, c_k, True, False),)

        self.start(game(0, {"a": 5}), toy)
        core.step()
        self.assertEqual(fired, [])
        core.world().set_table(None, g_k, True)
        core.world().set_table("a", c_k, True)
        core.step()
        core.step()
        self.assertEqual(set(fired), {"global", "char:a"})

    def test_ensure_world_preserves_pending_writes_and_sub_on_schema_change(
        self,
    ) -> None:
        """I04：Schema 新增表触发重建时保留未回流直接写入，且 set_action 与重建保留 sub"""
        toy = Toy()
        reg = schema.Schema()
        reg.declare_scalar("c.keep", "character", schema.Int(0))
        with mock.patch.object(core._world_rt, "_schema", reg):
            self.start(game(0, {"a": 5}), toy)
            w0 = core.world()
            w0.set_table("a", "c.keep", 42)
            reg.declare_scalar("c.added", "character", schema.Int(1))
            w1 = core.world()
            self.assertIsNot(w1, w0)
            self.assertEqual(w1.get_table("a", "c.keep"), 42)
            self.assertEqual(core.state().characters["a"].data["c.keep"], 42)
            with self.assertRaises(core.StaleViewError):
                w0.set_table("a", "c.keep", 1)

            core._context.sub = 4
            reg.declare_scalar("c.added2", "character", schema.Int(2))
            act = core.Action("a", core.idle.name, None, 0, 3)
            core._world_rt.set_action(core._context, "a", act, core._ends)
            self.assertEqual(core.world().sub, 4)
            self.assertEqual(core.world().action("a"), act)

    def test_clear_feed_inside_rolled_back_speculate_and_transaction(
        self,
    ) -> None:
        """I06：speculate/transaction 内调用 apply_effects/clear_feed 回滚后 state 与 world 同步"""
        toy = Toy()
        k = toy.name("spec_k")
        self.start(game(0, {"a": 5}, {"a": {k: 1}}), toy)
        w = core.world()
        with w.speculate():
            core._apply_effects((core.StateChange("a", k, 1, 2),), "direct")
            self.assertEqual(core.live_state().characters["a"].data[k], 2)
            self.assertEqual(w.get_table("a", k), 2)
        self.assertEqual(w.get_table("a", k), 1)
        self.assertEqual(core.state().characters["a"].data[k], 1)
        self.assertEqual(core.live_state(), w.to_game_state())

        with self.assertRaisesRegex(RuntimeError, "abort_tx"):
            with w.transaction():
                w.set_table("a", k, 3)
                w.journal.clear_feed()
                core._apply_effects((core.StateChange("a", k, 1, 4),), "direct")
                self.assertEqual(core.live_state().characters["a"].data[k], 4)
                raise RuntimeError("abort_tx")
        self.assertEqual(w.get_table("a", k), 1)
        self.assertEqual(core.state().characters["a"].data[k], 1)
        self.assertEqual(core.live_state(), w.to_game_state())

    def test_mid_block_epoch_bump_and_snapshot_preserves_rollback_dirty(
        self,
    ) -> None:
        """I08：speculate/transaction 内 bump_epoch+incremental_snapshot 后回滚仍准确物化"""
        reg = schema.Schema()
        reg.declare_scalar("c.hp", "character", schema.Int(10))
        reg.declare_scalar("g.v", "global", schema.Int(0))
        w = core.World(reg, clock=1)
        r_a = w.add_character("a")
        hp = w.layout.character.column_index[("c.hp", None)]
        w.set_col(r_a, hp, 10)
        w.set_table(None, "g.v", 1)
        e0 = w.bump_epoch()
        s0 = w.to_game_state()

        with w.speculate():
            w.set_col(r_a, hp, 99)
            w.set_table(None, "g.v", 7)
            e_mid = w.bump_epoch()
            s_mid = w.incremental_snapshot(s0, e0)
            self.assertEqual(s_mid.characters["a"].data["c.hp"], 99)
        s_after = w.incremental_snapshot(s_mid, e_mid)
        self.assertEqual(s_after, w.to_game_state())
        self.assertEqual(s_after, s0)

        with self.assertRaisesRegex(RuntimeError, "tx_mid"):
            with w.transaction():
                w.set_col(r_a, hp, 55)
                w.add_character("b")
                e_mid2 = w.bump_epoch()
                s_mid2 = w.incremental_snapshot(s_after, e_mid)
                self.assertIn("b", s_mid2.characters)
                raise RuntimeError("tx_mid")
        s_final = w.incremental_snapshot(s_mid2, e_mid2)
        self.assertEqual(s_final, w.to_game_state())
        self.assertEqual(s_final, s0)
