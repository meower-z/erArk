"""
验证 DT-2a 的 13 个非 Num 结构体域在实时 World 上走列式单字段直读（零 get_struct_view），
并保持草稿暂存、离场角色、ReadOnlyWorldView 读槽追踪与 GameState 读取完全一致。
"""

from unittest import mock

from Script.Design import game_time
from Script.Kernel import _world_structs, core, read_track
from Script.Modules import load_order
from Script.Modules.domains import (
    achievement,
    action_info,
    commission,
    first_record,
    flags,
    h_state,
    history,
    location,
    medical,
    player_collection,
    playthrough,
    production,
    roster,
    visitor,
)
from plugins import working_buffer as working
from tests.fast.base import FastTestCase


class DT2AStructFieldReadsTest(FastTestCase):
    """验证 13 个非 Num 结构体域的单字段列读、空写短路与全路径语义一致"""

    def setUp(self) -> None:
        """载入内核模块并准备博士与一名干员"""
        super().setUp()
        core.load(load_order.LOAD_ORDER)
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")

    def _seed_live_world(self) -> None:
        """在核心状态里为 13 个结构体域写入非默认值并同步至实时 World"""
        now = game_time.now()
        later = game_time.at(game_time.minutes(now) + 60)
        with working.based_on(core.state()) as buf:
            flags.set(1, is_h=True, masturebate=2)
            action_info.update(1, talk_count=5, talk_time=now)
            h_state.set(1, bondage=3, condom_count=(2, 10))
            h_state.set_body_item(1, 8, True, later)
            with h_state.editing(1) as hs:
                hs.orgasm_level[4] = 2
                hs.orgasm_count[4] = [1, 3]
            achievement.put("gift_count", 7)
            achievement.set_entry("achievement_dict", 9, True)
            commission.start(10, [1], later, [1])
            commission.mark(11, 1)
            commission.mark(12, -1)
            first_record.set(1, first_meet=0, first_kiss_id=0)
            with first_record.editing(1) as fr:
                fr.first_part_sex_dict[6] = {
                    "id": 0,
                    "time": now,
                    "place": ["中枢"],
                    "posture": "p",
                    "item": -1,
                }
                fr.first_special_record_dict[3] = [now]
                fr.first_shoot_body_dict[2] = [now]
            history.note_instruction("log-line", "b1")
            location.set_move(18, later)
            with medical.editing() as med:
                med.income_today = 42
            player_collection.set_bonus(1, True, 0)
            player_collection.set_bonus(2, True, 1)
            player_collection.set_token(1, True, 1)
            player_collection.add_soft_egg(1, now, ["中枢"], 5.0, 1)
            playthrough.set_setting(playthrough.DIFFICULTY, 1, 2)
            production.set_line("assembly", 0, product=3, main=1, hour=8)
            visitor.arrive(1, later)
            visitor.set_last_arrival(now)
            visitor.set_invite(1, 50)
            visitor.set_moved(True)
            effects = buf.effects()
        core.reset_state(core.preview(core.state(), effects))

    def test_live_world_reads_and_noop_writes_skip_get_struct_view(
        self,
    ) -> None:
        """实时 World 上 13 域单字段读取与无变更写入全部走 get_struct_field 且零 get_struct_view"""
        self._seed_live_world()
        now = game_time.now()
        later = game_time.at(game_time.minutes(now) + 60)

        with (
            mock.patch.object(
                _world_structs,
                "get_struct_view",
                wraps=_world_structs.get_struct_view,
            ) as view_spy,
            mock.patch.object(
                _world_structs,
                "get_struct_field",
                wraps=_world_structs.get_struct_field,
            ) as field_spy,
        ):
            self.assertTrue(flags.get(1, "is_h"))
            self.assertEqual(flags.get(1, "masturebate"), 2)
            self.assertFalse(flags.get(1, "sleep"))
            self.assertEqual(action_info.get(1, "talk_count"), 5)
            self.assertEqual(action_info.get(1, "talk_time"), now)
            self.assertEqual(h_state.get(1, "bondage"), 3)
            self.assertEqual(h_state.get(1, "condom_count"), [2, 10])
            self.assertTrue(h_state.body_item_on(1, 8))
            self.assertEqual(h_state.body_item_end(1, 8), later)
            self.assertEqual(h_state.active_body_items(1, (8,)), [(8, later)])
            self.assertEqual(h_state.orgasm_level(1, 4), 2)
            self.assertEqual(h_state.orgasm_level_map(1), {4: 2})
            self.assertEqual(h_state.orgasm_count_totals(1), (1, 3))
            self.assertEqual(achievement.get("gift_count"), 7)
            self.assertTrue(achievement.done(9))
            self.assertIn(10, commission.ongoing())
            self.assertEqual(
                commission.next_end_after(game_time.minutes(now)),
                game_time.minutes(later),
            )
            self.assertEqual(commission.finished(), frozenset({11}))
            self.assertEqual(commission.shut_down(), frozenset({12}))
            self.assertEqual(first_record.get(1, "first_meet"), 0)
            self.assertEqual(first_record.get(1, "first_kiss_id"), 0)
            self.assertIsNotNone(first_record.part_sex(1, 6))
            self.assertTrue(first_record.has_part_sex(1, 6))
            self.assertTrue(first_record.has_special(1, 3))
            self.assertTrue(first_record.has_shoot_body(1, 2))
            self.assertEqual(history.recent(), ["b1"])
            self.assertEqual(history.daily(), "log-line")
            self.assertEqual(location.country(), location.START)
            self.assertEqual(location.move(), (18, later))
            self.assertEqual(medical.state().income_today, 42)
            self.assertTrue(player_collection.bonus(2, 1))
            self.assertTrue(player_collection.has_soft_eggs(1))
            self.assertFalse(player_collection.ensure_npc(1, 1))
            self.assertEqual(player_collection.get("next_soft_egg_id", 1), 1)
            self.assertTrue(player_collection.bonus(1, 0))
            self.assertEqual(playthrough.setting(playthrough.DIFFICULTY, 1), 2)
            self.assertEqual(playthrough.settings(playthrough.DIFFICULTY)[1], 2)
            self.assertEqual(production.lines("assembly")[0]["product"], 3)
            self.assertTrue(visitor.is_visitor(1))
            self.assertEqual(visitor.visitors(), {1: later})
            self.assertEqual(visitor.last_arrival(), now)
            self.assertEqual(visitor.invite(), (1, 50))
            self.assertTrue(visitor.moved())

            flags.set(1, is_h=True, sleep=False)
            action_info.update(1, talk_count=5, talk_time=now)
            h_state.set(1, bondage=3, condom_count=(2, 10))
            h_state.set_body_item(1, 8, True, later)
            achievement.put("gift_count", 7)
            first_record.set(1, first_meet=0)
            history.set_recent(["b1"])
            location.set_move(18, later)
            player_collection.update(1, next_soft_egg_id=1)
            playthrough.set_settings(
                playthrough.DIFFICULTY,
                playthrough.settings(playthrough.DIFFICULTY),
            )
            production.set_line("assembly", 0, product=3, main=1, hour=8)
            visitor.set_moved(True)

            self.assertGreater(field_spy.call_count, 40)
            self.assertEqual(view_spy.call_count, 0)

    def test_read_only_world_view_tracks_exact_slots_without_struct_view(
        self,
    ) -> None:
        """ReadOnlyWorldView 显式与隐式读取记录精确读槽且不触发 get_struct_view"""
        self._seed_live_world()
        reads: set[read_track.Slot] = set()
        view = core.world().read_only_view(reads=reads)

        with mock.patch.object(
            _world_structs,
            "get_struct_view",
            wraps=_world_structs.get_struct_view,
        ) as view_spy:
            self.assertTrue(flags.get(1, "is_h", view))
            self.assertEqual(action_info.get(1, "talk_count", view), 5)
            self.assertEqual(h_state.get(1, "bondage", view), 3)
            self.assertEqual(achievement.get("gift_count", view), 7)
            self.assertEqual(commission.finished(view), frozenset({11}))
            self.assertEqual(first_record.get(1, "first_meet", view), 0)
            self.assertEqual(location.country(view), location.START)
            self.assertEqual(medical.of(view).income_today, 42)
            self.assertEqual(
                player_collection.get("next_soft_egg_id", 1, view), 1
            )
            self.assertEqual(
                playthrough.settings(playthrough.DIFFICULTY, view)[1], 2
            )
            self.assertEqual(
                production.lines("assembly", view)[0]["product"], 3
            )
            self.assertTrue(visitor.moved(view))
            self.assertEqual(view_spy.call_count, 0)

        for slot in (
            ("c", "1", flags.KEY),
            ("c", "1", action_info.KEY),
            ("c", "1", h_state.KEY),
            ("c", "1", first_record.KEY),
            ("c", "1", player_collection.KEY),
            ("g", achievement.KEY),
            ("g", commission.KEY),
            ("g", location.KEY),
            ("g", medical.KEY),
            ("g", playthrough.SETTINGS),
            ("g", production.KEY),
            ("g", visitor.KEY),
        ):
            self.assertIn(slot, reads)

        implicit_reads: set[read_track.Slot] = set()
        implicit_view = core.world().read_only_view(reads=implicit_reads)
        with (
            mock.patch.object(
                core, "world_read_view", return_value=implicit_view
            ),
            mock.patch.object(
                _world_structs,
                "get_struct_view",
                wraps=_world_structs.get_struct_view,
            ) as implicit_spy,
        ):
            self.assertTrue(flags.get(1, "is_h"))
            self.assertEqual(action_info.get(1, "talk_count"), 5)
            self.assertEqual(h_state.get(1, "bondage"), 3)
            self.assertEqual(history.recent(), ["b1"])
            self.assertEqual(medical.state().income_today, 42)
            self.assertEqual(implicit_spy.call_count, 0)
        for slot in (
            ("c", "1", flags.KEY),
            ("c", "1", action_info.KEY),
            ("c", "1", h_state.KEY),
            ("g", history.LOG),
            ("g", medical.KEY),
        ):
            self.assertIn(slot, implicit_reads)

    def test_staged_draft_offstage_and_game_state_parity(self) -> None:
        """草稿暂存、离场角色与显式 GameState 读取保持完全一致"""
        self._seed_live_world()
        snap = core.state()
        self.assertTrue(flags.get(1, "is_h", snap))
        self.assertEqual(action_info.get(1, "talk_count", snap), 5)
        self.assertEqual(h_state.get(1, "bondage", snap), 3)
        self.assertEqual(achievement.get("gift_count", snap), 7)
        self.assertEqual(medical.of(snap).income_today, 42)
        self.assertEqual(location.country(snap), location.START)

        pick_buf = working.open_pick()
        try:
            flags.set(1, is_h=False, sleep=True)
            action_info.set(1, "talk_count", 99)
            h_state.set(1, bondage=9)
            first_record.set(1, first_kiss_id=42)
            location.arrive()
            visitor.set_moved(False)
            self.assertFalse(flags.get(1, "is_h"))
            self.assertTrue(flags.get(1, "sleep"))
            self.assertEqual(action_info.get(1, "talk_count"), 99)
            self.assertEqual(h_state.get(1, "bondage"), 9)
            self.assertEqual(first_record.get(1, "first_kiss_id"), 42)
            self.assertEqual(location.country(), 18)
            self.assertFalse(visitor.moved())
            self.assertTrue(flags.get(1, "is_h", snap))
            self.assertEqual(action_info.get(1, "talk_count", snap), 5)
        finally:
            working.finish_pick(pick_buf)

        self.assertTrue(flags.get(1, "is_h"))
        self.assertEqual(action_info.get(1, "talk_count"), 5)

        with working.based_on(core.state()) as buf:
            roster.remove(1)
            effects = buf.effects()
        core.reset_state(core.preview(core.state(), effects))
        self.assertFalse(core.world().has_character("1"))
        self.assertTrue(flags.get(1, "is_h"))
        self.assertFalse(flags.get(1, "sleep"))
        self.assertEqual(action_info.get(1, "talk_count"), 5)
        self.assertEqual(h_state.get(1, "bondage"), 3)
        self.assertTrue(h_state.body_item_on(1, 8))
        self.assertEqual(first_record.get(1, "first_meet"), 0)
        self.assertTrue(first_record.has_part_sex(1, 6))
        self.assertTrue(player_collection.bonus(2, 1))
        off_snap = core.state()
        self.assertEqual(flags.get(1, "is_h", off_snap), flags.get(1, "is_h"))
        self.assertEqual(
            action_info.get(1, "talk_count", off_snap),
            action_info.get(1, "talk_count"),
        )
