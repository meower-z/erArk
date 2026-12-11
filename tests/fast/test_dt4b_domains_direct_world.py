"""DT-4b 49 个非规则领域模块直连 World / domains._store 回归与对拍测试。"""

import datetime
import pathlib
from unittest import mock

from Script.Core import constant
from Script.Core.num import Num
from Script.Design import game_time
from Script.Kernel import core, schema
from Script.Modules.domains import (
    _store,
    achievement,
    action_info,
    activity,
    body_manage,
    country,
    dirty,
    first_record,
    flags,
    h_state,
    history,
    hypnosis,
    identity,
    library,
    location,
    maintenance,
    modes,
    npc_constraints,
    player_ability,
    player_collection,
    player_pending,
    playthrough,
    power,
    pregnancy,
    relations,
    roster,
    scene_state,
    visitor,
    wardrobe,
)
from Script.Modules.npc_action_choice import goals
from tests.fast.base import FastTestCase

DT4A_FILES = frozenset(
    {
        "abilities.py",
        "counts.py",
        "economy.py",
        "fridge.py",
        "h_meters.py",
        "inventory.py",
        "needs.py",
        "status.py",
        "tallies.py",
        "warehouse.py",
    }
)

DT4B_FILES = frozenset(
    {
        "achievement.py",
        "action_info.py",
        "activity.py",
        "body_manage.py",
        "bookmarks.py",
        "chara_key.py",
        "commission.py",
        "country.py",
        "diplomacy.py",
        "dirty.py",
        "dormitory.py",
        "education.py",
        "entertainment.py",
        "facility.py",
        "first_record.py",
        "flags.py",
        "growth.py",
        "history.py",
        "h_state_group.py",
        "h_state.py",
        "hypnosis.py",
        "identity.py",
        "kitchen.py",
        "library.py",
        "location.py",
        "maintenance.py",
        "medical_patient.py",
        "medical.py",
        "modes.py",
        "npc_constraints.py",
        "npc_template.py",
        "official.py",
        "physical_exam.py",
        "plan.py",
        "player_ability.py",
        "player_collection.py",
        "player_pending.py",
        "playthrough.py",
        "power.py",
        "pregnancy.py",
        "prison.py",
        "production.py",
        "recruit.py",
        "relations.py",
        "roster.py",
        "scene_state.py",
        "visitor.py",
        "wardrobe.py",
        "work.py",
    }
)


class Dt4bDomainsDirectWorldTest(FastTestCase):
    """验证 49 个非规则领域模块直连列式 World 与 domains._store"""

    def _fresh_world(self, clock: int = 600) -> core.World:
        w = core.World(schema.default_schema(), clock=clock)
        w.add_character(
            "0",
            core.Action(
                "0",
                core.idle.name,
                None,
                clock,
                10,
                core.ActionStatus.IN_PROGRESS,
                None,
                False,
            ),
        )
        w.add_character(
            "1",
            core.Action(
                "1",
                core.idle.name,
                None,
                clock,
                10,
                core.ActionStatus.IN_PROGRESS,
                None,
                False,
            ),
        )
        core.reset_world(w)
        return w

    def test_all_49_dt4b_domain_files_exist(self) -> None:
        """49 个 DT-4b 领域文件均存在"""
        domains_dir = pathlib.Path("Script/Modules/domains")
        self.assertEqual(len(DT4B_FILES), 49)
        for name in sorted(DT4B_FILES):
            path = domains_dir / name
            self.assertTrue(path.exists(), f"missing {path}")

    def test_sparse_struct_domains_direct_field_reads_writes_and_views(
        self,
    ) -> None:
        """稀疏结构体领域按列直读写、默认值清理、原子校验与三态视图读对拍"""
        now = game_time.GameTime(1097, 6, 1, 12, 0)
        clock = game_time.minutes(now)
        w = self._fresh_world(clock=clock)

        with w.transaction():
            flags.set(1, is_h=True, masturebate=2)
            with self.assertRaises(KeyError):
                flags.set(1, sleep=True, nonexistent_flag=1)
            self.assertFalse(flags.get(1, "sleep"))
            flags.set(1, is_h=False)

            action_info.update(1, talk_count=5, talk_time=now)
            h_state.set(1, endure_not_shot_count=3)
            h_state.set_body_item(1, 10, True, now)
            dirty.set(1, a_clean=4, absorbed_total_semen=Num(25_000))
            hypnosis.set(1, hypnosis_degree=50, blockhead=True, roleplay=[2, 3])
            player_ability.set(0, follow_count=3, hormone=True)
            player_ability.add_sanity_cost(0, Num(15_000))
            player_collection.set_token(1, True)
            pregnancy.set_milk_max(1, 350)
            first_record.set(1, first_kiss_id=0, first_kiss_time=now)

        ro = w.read_only_view()
        snap = w.snapshot_with_index()
        for view in (None, w, ro, snap):
            self.assertFalse(flags.get(1, "is_h", view))
            self.assertEqual(flags.get(1, "masturebate", view), 2)
            self.assertEqual(action_info.get(1, "talk_count", view), 5)
            self.assertEqual(action_info.get(1, "talk_time", view), now)
            self.assertEqual(h_state.get(1, "endure_not_shot_count", view), 3)
            self.assertTrue(h_state.body_item_on(1, 10, view))
            self.assertEqual(h_state.body_item_end(1, 10, view), now)
            self.assertEqual(dirty.get(1, "a_clean", view), 4)
            self.assertEqual(
                dirty.get(1, "absorbed_total_semen", view), Num(25_000)
            )
            self.assertEqual(hypnosis.degree(1, view), 50)
            self.assertTrue(hypnosis.get(1, "blockhead", view))
            self.assertEqual(hypnosis.roleplay(1, view), [2, 3])
            self.assertEqual(player_ability.get(0, "follow_count", view), 3)
            self.assertTrue(player_ability.get(0, "hormone", view))
            self.assertEqual(
                player_ability.get(0, "today_sanity_point_cost", view),
                Num(15_000),
            )
            self.assertTrue(player_collection.get("token_list", 0, view)[1])
            self.assertEqual(pregnancy.milk_max(1, view), 350)
            self.assertEqual(first_record.get(1, "first_kiss_id", view), 0)
            self.assertEqual(first_record.get(1, "first_kiss_time", view), now)

        self.assertNotIn("is_h", flags.of(1))

    def test_non_sparse_struct_family_scalar_and_interrupt_domains(
        self,
    ) -> None:
        """非稀疏结构体、族表、标量与打断领域在 World / ReadOnlyWorldView / GameState 上一致"""
        start_dt = game_time.GameTime(1097, 6, 1, 13, 0)
        arrive_dt = game_time.GameTime(1097, 6, 1, 14, 40)
        w = self._fresh_world(clock=game_time.minutes(start_dt))

        with w.transaction():
            country.set_reputation(2, 75.0)
            country.set_last_week_rate(12.5)
            power.set_strategy(3, 1)
            power.set_plant(aux_reactors=5)
            location.set_move(4, arrive_dt)
            visitor.arrive(1, arrive_dt)
            achievement.set_entry("achievement_dict", 7, True)
            playthrough.set_game_round(3)
            modes.set_debug(True)
            history.trigger("ev_alpha")
            library.set_holder(11, 1)
            maintenance.set_damage("base/lab", 2)
            scene_state.set_close_flag("base/room", 1)
            activity.set_position(0, ["base", "room"])
            activity.set_position(1, ["base", "room"])
            relations.set_favor(1, 0, 88)
            body_manage.set(1, 5, 2)
            wardrobe.set(1, "stolen_panties_in_unconscious", True)
            npc_constraints.request_h_exit(1, interrupt=True)
            player_pending.request_wake_by_noise(1, interrupt=True)

        self.assertEqual(w.action("1").status, core.ActionStatus.INTERRUPTED)
        self.assertEqual(w.action("0").status, core.ActionStatus.INTERRUPTED)

        ro = w.read_only_view()
        snap = w.snapshot_with_index()
        self.assertEqual(country.reputation(2), 75.0)
        self.assertEqual(country.last_week_rate(), 12.5)
        self.assertTrue(history.triggered("ev_alpha"))
        for view in (None, w, ro, snap):
            self.assertEqual(power.strategy_of(3, view), 1)
            self.assertEqual(power.plant(view)["aux_reactors"], 5)
            self.assertEqual(location.move(view), (4, arrive_dt))
            self.assertTrue(visitor.is_visitor(1, view))
            self.assertTrue(achievement.done(7, view))
            self.assertEqual(playthrough.game_round(view), 3)
            self.assertTrue(modes.debug(view))
            self.assertEqual(library.holder(11, view), 1)
            self.assertEqual(maintenance.damage_of("base/lab", view), 2)
            self.assertEqual(scene_state.close_flag("base/room", view), 1)
            self.assertEqual(relations.favor(1, 0, view), 88)
            self.assertEqual(body_manage.of(1, view)[5], 2)
            self.assertTrue(
                wardrobe.clone_mutable_snapshot(
                    1, view
                ).stolen_panties_in_unconscious
            )
            self.assertTrue(npc_constraints.is_h_exit_pending(1, view))
            self.assertIsNotNone(
                player_pending.slot_record(player_pending.WAKE_BY_NOISE, view)
            )
        self.assertTrue(scene_state.same_room(0, 1, ro))
        self.assertEqual(
            scene_state.occupants(scene_state.room_of(0, ro) or "", ro), (0, 1)
        )

    def test_roster_world_lifecycle_offstage_reconcile_and_guards(
        self,
    ) -> None:
        """roster 在 World 上完成入编、离编停放、遗忘、对账与只读/空闲写守卫"""
        w = self._fresh_world(clock=500)
        with (
            mock.patch.object(
                roster, "require_eligible", side_effect=lambda c, *_: c
            ),
            w.transaction(),
        ):
            identity.put(
                identity.Identity(
                    cid=1, name="阿米娅", birthday=datetime.date(2000, 12, 23)
                )
            )
            identity.put(
                identity.Identity(
                    cid=2, name="凯尔希", birthday=datetime.date(2000, 1, 1)
                )
            )
            flags.set(1, is_h=True)
            relations.set_favor(1, 0, 42)
            roster.remove(1)
            self.assertFalse(roster.has(1))
            self.assertTrue(flags.get(1, "is_h"))
            self.assertEqual(relations.favor(1, 0), 42)

            flags.set(1, masturebate=1)
            self.assertEqual(flags.get(1, "masturebate"), 1)

            roster.add(1)
            self.assertTrue(roster.has(1))
            self.assertTrue(flags.get(1, "is_h"))
            self.assertEqual(flags.get(1, "masturebate"), 1)
            self.assertEqual(relations.favor(1, 0), 42)

            flags.set(99, is_h=True)
            self.assertTrue(flags.get(99, "is_h"))
            roster.reconcile(w)
            self.assertFalse(flags.get(99, "is_h"))

            flags.set(2, is_h=True)
            roster.forget(2)
            self.assertFalse(flags.get(2, "is_h"))

            w.set_table(
                None,
                _store.OFFSTAGE,
                core.frozen_data({"1": {flags.KEY: {"is_h": True}}}),
            )
            with self.assertRaisesRegex(RuntimeError, "in two places"):
                roster.reconcile(w)
            w.set_table(None, _store.OFFSTAGE, core.EMPTY_DATA)

        idle_writes = (
            lambda: roster.add_character("2"),
            lambda: roster.remove_character("1"),
            lambda: roster.forget(2),
            lambda: roster.forbid(9),
            lambda: roster.set_names(("idle_leak",)),
            lambda: identity.put(identity.Identity(cid=9, name="越界")),
            lambda: flags.set(1, sleep=True),
            lambda: location.set_move(9, datetime.datetime(2026, 9, 7, 9, 0)),
            lambda: modes.set_debug(True),
            lambda: country.set_reputation(1, 5.0),
            lambda: relations.set_favor(1, 0, 99),
            lambda: goals.set_wait(1, 5, interrupt=False),
            lambda: _store.put(None, modes.DEBUG, True),
            lambda: _store.delete_table("1", flags.KEY),
            lambda: _store.set_field("1", flags.KEY, "sleep", True),
            lambda: _store.delete_field("1", flags.KEY, "sleep"),
            lambda: _store.set_family_entry(
                "1", relations.favorability.key, "0", 99
            ),
            lambda: _store.delete_family_entry(
                "1", relations.favorability.key, "0"
            ),
        )
        for write in idle_writes:
            with self.assertRaisesRegex(RuntimeError, "outside a step"):
                write()
        self.assertNotIn(9, roster.forbidden())
        self.assertNotIn("idle_leak", roster.names())
        self.assertIsNone(identity.get(9))
        self.assertFalse(flags.get(1, "sleep"))
        self.assertFalse(modes.debug())
        self.assertIsNone(goals.get(1))

        with w.read_only_guard():
            with self.assertRaises(core.ReadOnlyViolationError):
                roster.add_character("2")
            with self.assertRaises(core.ReadOnlyViolationError):
                flags.set(1, sleep=True)
            with self.assertRaises(core.ReadOnlyViolationError):
                modes.set_debug(True)
            with self.assertRaises(core.ReadOnlyViolationError):
                country.set_reputation(1, 5.0)
            with self.assertRaises(core.ReadOnlyViolationError):
                relations.set_favor(1, 0, 99)

    def test_pick_draft_speculation_and_replay_parity(self) -> None:
        """pick-draft 期间 DT-4b 领域写入可见、结束时完整回滚、重放后精确落盘"""
        w = self._fresh_world(clock=640)
        with (
            mock.patch.object(
                roster, "require_eligible", side_effect=lambda c, *_: c
            ),
            w.transaction(),
        ):
            identity.put(identity.Identity(cid=1, name="阿米娅"))
            identity.put(identity.Identity(cid=2, name="凯尔希"))

        with mock.patch.object(
            roster, "require_eligible", side_effect=lambda c, *_: c
        ):
            draft = core.begin_pick_draft()
            self.assertTrue(core.in_pick_draft())
            flags.set(1, is_h=True)
            modes.set_group_sex(True)
            scene_state.set_close_flag("base/dorm", 2)
            power.set_strategy(4, 2)
            roster.add(2)
            npc_constraints.request_discovery_reaction(
                1, constant.Behavior.SEE_H_BUT_IGNORE, 5, interrupt=True
            )
            self.assertTrue(flags.get(1, "is_h"))
            self.assertTrue(modes.group_sex())
            self.assertTrue(roster.has(2))
            carried, interrupts = core.end_pick_draft(draft)

        self.assertFalse(core.in_pick_draft())
        self.assertFalse(flags.get(1, "is_h"))
        self.assertFalse(modes.group_sex())
        self.assertEqual(scene_state.close_flag("base/dorm"), 0)
        self.assertEqual(power.strategy_of(4), 0)
        self.assertFalse(roster.has(2))
        self.assertIsNone(npc_constraints.get(1))
        self.assertEqual(interrupts, ("1",))

        with w.transaction():
            core.replay_pick_draft(carried, interrupts)

        self.assertTrue(flags.get(1, "is_h"))
        self.assertTrue(modes.group_sex())
        self.assertEqual(scene_state.close_flag("base/dorm"), 2)
        self.assertEqual(power.strategy_of(4), 2)
        self.assertTrue(roster.has(2))
        self.assertEqual(
            npc_constraints.kind_of(1), npc_constraints.DISCOVERY_REACTION
        )
        self.assertEqual(w.action("1").status, core.ActionStatus.INTERRUPTED)
