"""
Slice S1b-2b 架构切换回归测试
=============================
验证三项核心架构切换的正确性与回滚安全：
1. _store 实时路径直接读写 core.world() / ReadOnlyWorldView，
   步中途抛错时由 Journal 原子回滚全部直写、名册进出与离场变更，草稿帧完全隔离。
2. 活跃玩法维护器（roster / scene_state / cloth_see）全部切换为 @core.on_world_commit，
   步内写后即读派生索引不提前耗尽变更流，步尾 cloth_see 仍按完整变更流正常触发。
3. 全部 11 个活跃玩法事件均走 world_trigger + ReadOnlyWorldView，不回退传统 TrackedGameState。
"""

import os
from collections.abc import Mapping
from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Design import (
    attr_calculation,
    character_behavior,
    handle_premise,
)
from Script.Kernel import core, schema as kschema
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    _store,
    activity,
    flags,
    roster,
    scene_state,
    wardrobe,
)
from Script.Modules.gameplay_resolution import (
    actions,
    cloth_see,
    events,
    time_hooks,
)
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game

ROOM_A = ("中枢", "走廊")
ROOM_A_PATH = os.sep.join(ROOM_A)
ROOM_B = ("中枢", "博士房间")
ROOM_B_PATH = os.sep.join(ROOM_B)

GAMEPLAY_EVENT_NAMES: tuple[str, ...] = (
    actions.target_left.name,
    events.become_tired.name,
    events.player_spent.name,
    events.h_end.name,
    events.group_exit.name,
    events.stop_following.name,
    events.h_left_behind.name,
    events.group_invite_end.name,
    time_hooks.new_day.name,
    time_hooks.arts_break.name,
    time_hooks.orphan_class.name,
)


def _pick_cloth(part: int) -> int:
    for cid, row in game_config.config_clothing_tem.items():
        if row.clothing_type == part and row.tag != 6:
            return cid
    raise AssertionError(f"missing cloth for part {part}")


class StoreLiveWorldRollbackTest(KernelTestCase):
    """验证 _store 实时直写 core.world() 与步异常 Journal 原子回滚"""

    def setUp(self) -> None:
        super().setUp()
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.counter = self.toy.name("counter")

    def test_live_direct_writes_and_journal_rollback_on_step_failure(
        self,
    ) -> None:
        """步中途抛错后，_store 直写与入离场均经 Journal 完整回滚，选择草稿完全隔离"""
        should_fail = [True]
        mid_observations: list[tuple[object, object, bool, bool]] = []

        @self.toy.action("MutateLive")
        def mutate(act: core.Action) -> core.Effects:
            w = core.world()
            _store.put(act.who, self.plain, "live_val")
            cur = _store.get(act.who, self.counter, default=0)
            assert isinstance(cur, int)
            _store.put(act.who, self.counter, cur + 7)
            _store.put(None, self.plain, "global_live")
            _store.unpark_character(w, "3")
            _store.park_character(w, "2", keep_data=True)
            _store.forget_offstage(w, "4")
            mid_observations.append(
                (
                    w.get_table(act.who, self.plain),
                    w.get_table(act.who, self.counter),
                    w.has_character("3"),
                    w.has_character("2"),
                )
            )
            if should_fail[0]:
                raise RuntimeError("boom after live store writes")
            return ()

        self.toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(mutate, who, 2))
        )

        @core.on_world_commit(tables=(self.plain,))
        @self.toy.own
        def _keep_world_step(
            _w: core.World,
            _f: tuple[tuple[int, int, int], ...],
            _r: frozenset[str],
            _c: core.CommitCause,
        ) -> None:
            return None

        start = core.with_value(
            game(
                0,
                {"1": 0, "2": 9},
                {
                    "1": {self.plain: "before", self.counter: 3},
                    "2": {self.plain: "two"},
                },
            ),
            None,
            _store.OFFSTAGE,
            {"3": {self.plain: "parked_3"}, "4": {self.plain: "parked_4"}},
        )
        core.load((self.toy.module,))
        core.reset_state(start)
        before = core.state()

        with self.assertRaisesRegex(RuntimeError, "boom after live"):
            core.step()

        self.assertEqual(mid_observations, [("live_val", 10, True, False)])
        self.assertEqual(core.state(), before)
        self.assertEqual(core.world().to_game_state(), before)
        self.assertEqual(_store.get("1", self.plain), "before")
        self.assertEqual(_store.get("1", self.counter), 3)
        self.assertTrue(_store.has_character("2"))
        self.assertFalse(_store.has_character("3"))
        self.assertEqual(_store.get("3", self.plain), "parked_3")
        self.assertEqual(_store.get("4", self.plain), "parked_4")

        draft = core.begin_pick_draft()
        _store.put("1", self.plain, "draft_only")
        self.assertEqual(_store.get("1", self.plain), "draft_only")
        core.end_pick_draft(draft)
        self.assertEqual(_store.get("1", self.plain), "before")

        should_fail[0] = False
        core.step()
        self.assertEqual(_store.get("1", self.plain), "live_val")
        self.assertEqual(_store.get("1", self.counter), 10)
        self.assertEqual(_store.get(None, self.plain), "global_live")
        self.assertTrue(_store.has_character("3"))
        self.assertEqual(_store.get("3", self.plain), "parked_3")
        self.assertFalse(_store.has_character("2"))
        self.assertEqual(_store.get("2", self.plain), "two")
        offstage = cast(
            Mapping[str, object],
            core.value(core.state(), None, _store.OFFSTAGE),
        )
        self.assertNotIn("4", offstage)
        self.assertEqual(core.world().to_game_state(), core.state())


class GameplayWorldCutoverTest(FastTestCase):
    """验证活跃玩法提交维护器与全部 11 个事件均已完成 World 切换"""

    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "博士", position=list(ROOM_A))
        self.world.chara(1, "干员甲", position=list(ROOM_A))
        self.world.chara(2, "干员乙", position=list(ROOM_B))

    def test_backend_load_order_uses_only_on_world_commit_maintainers(
        self,
    ) -> None:
        """BACKEND_LOAD_ORDER 下零活跃 @on_commit 维护器，三大维护器均在 on_world_commit"""
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        self.assertFalse(core._commit_hooks.has_loaded())
        self.assertTrue(core._world_commit_hooks.has_loaded())
        for mod in (roster, scene_state, cloth_see):
            self.assertIn(mod.__name__, core._world_commit_hooks._by_module)
            self.assertNotIn(mod.__name__, core._commit_hooks._by_module)

    def test_all_eleven_gameplay_events_run_world_trigger_only(self) -> None:
        """全部 11 个活跃玩法事件均声明 world_trigger 与非空静态读表，步进时不回退 eval_check"""
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        for name in GAMEPLAY_EVENT_NAMES:
            spec = core._event_specs[name]
            self.assertIsNotNone(
                spec.world_trigger, f"{name} missing world_trigger"
            )
            self.assertTrue(
                spec.read_tables, f"{name} missing static read_tables"
            )

        with mock.patch.object(
            core,
            "_eval_check",
            side_effect=AssertionError("legacy eval_check must not run"),
        ):
            core.step()

    def test_mid_step_derived_sync_preserves_feed_for_cloth_see_commit(
        self,
    ) -> None:
        """步内直写位置并读 scene_state 不耗尽变更流，步尾 cloth_see 仍按完整变更流更新"""
        cloth = attr_calculation.get_cloth_zero()
        for part in (5, 6, 8, 9):
            cloth.cloth_wear[part] = [_pick_cloth(part)]
        cloth.cloth_see = {6: False, 9: False}
        kernel_data.put(wardrobe.put, 1, cloth)
        kernel_data.put(activity.set_target, 0, 1)
        kernel_data.put(flags.set, 0, is_h=True)
        kernel_data.put(flags.set, 1, is_h=True)

        toy = Toy()
        mid_occ: list[tuple[int, ...]] = []

        @toy.action("MoveAndStrip")
        def move_and_strip(_act: core.Action) -> core.Effects:
            wardrobe.set_part(1, "cloth_wear", 5, [])
            activity.set_position(2, ROOM_A)
            mid_occ.append(scene_state.occupants(ROOM_A_PATH))
            return ()

        toy.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(move_and_strip, who, 1))
        )
        with kernel_data.scratch() as w:
            roster.add_character("0")
            base = w.snapshot_with_index()
        ready = core.with_action(
            base,
            "0",
            core.Action(
                "0",
                core.idle.name,
                None,
                base.clock,
                0,
                core.ActionStatus.FINISHED,
                None,
                True,
            ),
        )
        core.load((*backend_load_order.BACKEND_LOAD_ORDER, toy.module))
        core.reset_state(ready)
        core.step()

        self.assertEqual(mid_occ, [(0, 1, 2)])
        self.assertEqual(scene_state.occupants(ROOM_A_PATH), (0, 1, 2))
        self.assertEqual(dict(wardrobe.of(1).cloth_see), {6: True, 9: False})
        self.assertEqual(core.world().to_game_state(), core.state())

    def test_trigger_read_tables_and_single_source_monkeypatch(self) -> None:
        """TargetLeft 声明 SETTLED_DAY+OFFSTAGE，单源触发器自然支持 monkeypatch（I13/A.3/A.4）"""
        t_spec = core._event_specs[actions.target_left.name]
        self.assertIn(time_hooks.SETTLED_DAY, t_spec.read_tables)
        self.assertNotIn(actions.TICKED, t_spec.read_tables)
        for ev in (
            actions.target_left,
            time_hooks.arts_break,
            time_hooks.orphan_class,
            events.player_spent,
            events.h_end,
            events.group_exit,
            events.h_left_behind,
        ):
            self.assertIn(
                _store.OFFSTAGE, core._event_specs[ev.name].read_tables
            )

        w = core.World(kschema.default_schema())
        w.add_character("0")
        w.add_character("1", core.Action("1", actions.behave.name, None, 0, 10))
        w.add_character("2")
        w.set_table("1", activity.TARGET, 2)
        w.set_table(None, time_hooks.SETTLED_DAY, 1)
        with (
            mock.patch.object(scene_state, "same_room", return_value=False),
            mock.patch.object(
                character_behavior,
                "target_left",
                wraps=character_behavior.target_left,
            ) as spy,
        ):
            self.assertEqual(
                actions._target_left_for(w.read_only_view(), "1"), "1"
            )
            self.assertEqual(spy.call_count, 1)
        with mock.patch.object(
            handle_premise, "handle_not_in_player_scene", return_value=1
        ) as prem_spy:
            w.set_struct_field("1", flags.KEY, "is_h", True)
            self.assertTrue(events._left_behind(1, w.read_only_view()))
            self.assertEqual(prem_spy.call_count, 1)


class WorldColdSharingAndStructCacheTest(KernelTestCase):
    """验证冷区统一持久化共享、结构体增量更新/回滚与按槽增量快照一致性"""

    def test_verified_map_shared_zero_copy_and_struct_incremental_rollback(
        self,
    ) -> None:
        """已校验持久化 Map 写入冷槽 O(1) 零拷贝共享，结构体增量更新与回滚后视图一致"""
        from Script.Kernel import schema as kschema, state as kstate

        reg = kschema.Schema()
        reg.declare_struct(
            "c.st",
            "character",
            {"a": kschema.Int(0), "b": kschema.Int(0)},
            default={},
        )
        reg.declare_bag("g.bag", "global", default={})
        reg.declare_family("c.fam", "character", kschema.Int(0), default={})

        w = core.World(reg)
        w.add_character("0")
        big_bag = kstate.frozen_data({f"k{i}": {"v": i} for i in range(64)})
        w.set_bag(None, "g.bag", big_bag)
        self.assertIs(w.get_bag(None, "g.bag"), big_bag)
        self.assertIs(w.get_table(None, "g.bag"), big_bag)

        w.set_family_entry("0", "c.fam", "x", 1)
        w.set_family_entry("0", "c.fam", "y", 2)
        w.delete_family_entry("0", "c.fam", "x")
        self.assertEqual(
            w.get_family("0", "c.fam"), kstate.frozen_data({"y": 2})
        )

        st1 = kstate.frozen_data({"a": 1, "b": 2, "ext": 3})
        w.set_table("0", "c.st", st1)
        self.assertEqual(w.get_table("0", "c.st"), st1)
        w.journal.clear()

        with w.speculate():
            st2 = kstate.map_set(st1, "a", 10)
            w.set_table("0", "c.st", st2)
            self.assertEqual(len(w.journal.drain_feed()), 1)
            self.assertEqual(w.get_table("0", "c.st"), st2)
            self.assertEqual(w.get_struct_field("0", "c.st", "a"), 10)
            self.assertEqual(w.get_struct_field("0", "c.st", "b"), 2)

        self.assertEqual(w.get_table("0", "c.st"), st1)
        self.assertEqual(w.get_struct_field("0", "c.st", "a"), 1)
        self.assertEqual(w.to_game_state().characters["0"].data["c.st"], st1)

    def test_set_struct_table_atomic_on_later_field_encode_error(self) -> None:
        """结构体写入后期字段编码抛错时保持原子性，无任何列或扩展字段部分写入"""
        from Script.Kernel import (
            _world_encoding,
            _world_structs,
            schema as kschema,
            state as kstate,
        )

        reg = kschema.Schema()
        reg.declare_struct(
            "c.st",
            "character",
            {"a": kschema.Int(0), "b": kschema.Int(0)},
            default={},
        )
        w = core.World(reg)
        w.add_character("0")
        st1 = kstate.frozen_data({"a": 1, "b": 2, "ext": 3})
        w.set_table("0", "c.st", st1)
        self.assertEqual(w.get_table("0", "c.st"), st1)
        w.journal.clear()

        real_encode = _world_structs._encode_cell
        calls = 0

        def flaky_encode(
            kind: kschema.ColumnKind,
            value: object,
            interner: _world_encoding.EnumInterner,
        ) -> object:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("encode boom")
            return real_encode(kind, value, interner)

        with (
            mock.patch.object(
                _world_structs, "_encode_cell", side_effect=flaky_encode
            ),
            self.assertRaisesRegex(RuntimeError, "encode boom"),
        ):
            w.set_table(
                "0", "c.st", kstate.frozen_data({"a": 10, "b": 20, "ext": 99})
            )

        self.assertEqual(w.get_struct_field("0", "c.st", "a"), 1)
        self.assertEqual(w.get_struct_field("0", "c.st", "b"), 2)
        self.assertEqual(w.get_struct_field("0", "c.st", "ext"), 3)
        self.assertEqual(w.get_table("0", "c.st"), st1)
        self.assertEqual(w.journal.drain_feed(), ())
        self.assertEqual(w.to_game_state().characters["0"].data["c.st"], st1)
