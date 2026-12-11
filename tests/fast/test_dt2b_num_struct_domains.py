"""
验证 DT-2b 的 10 个含 Num 结构体域在实时 World 上走列式单字段直读与无变更空写短路（零 get_struct_view），
并保持草稿暂存、离场角色、ReadOnlyWorldView 读槽追踪、快照隔离、规则越界写入报错与 GameState 读取完全一致。
"""

from unittest import mock

from Script.Core import num
from Script.Core.num import Num
from Script.Design import game_time
from Script.Design.handle_premise import handle_premise_base_value as base_prem
from Script.Kernel import _world_structs, core, read_track
from Script.Modules import load_order
from Script.Modules.domains import (
    country,
    dirty,
    fridge,
    h_meters,
    hypnosis,
    needs,
    player_ability,
    power,
    pregnancy,
    roster,
    wardrobe,
)
from plugins import working_buffer as working
from tests.fast.base import FastTestCase


class DT2BNumStructDomainsTest(FastTestCase):
    """验证 10 个含 Num 结构体域的单字段列读、空写短路与全路径语义一致"""

    def setUp(self) -> None:
        """载入内核模块并准备博士与一名干员"""
        super().setUp()
        core.load(load_order.LOAD_ORDER)
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")

    def _seed_live_world(self) -> None:
        """在核心状态里为 10 个含 Num 结构体域写入非默认值并同步至实时 World"""
        now = game_time.now()
        with working.based_on(core.state()) as buf:
            needs.set(
                1,
                tired=num.from_int(40),
                hunger=num.from_int(120),
                hit=num.from_int(500),
                hit_max=1000,
                mana=num.from_int(300),
                mana_max=600,
                sanity=num.from_int(80),
                sanity_max=100,
                sleep=num.from_int(25),
                desire=60,
                drunk=num.from_int(15),
            )
            h_meters.set(
                1,
                eja_max=1000,
                eja=num.from_int(250),
                semen_max=200,
                semen=num.from_int(150),
                extra_semen=30,
            )
            country.set_reputation(1, 55.5)
            country.set_infection_rate(2, 12.25)
            country.set_patient_ratio(2, 0.5)
            country.set_last_week_rate(42.5)
            dirty.set(
                1,
                a_clean=2,
                enema_capacity=15,
                absorbed_total_semen=Num(50_000),
            )
            with dirty.editing(1) as d:
                d.body_semen[1] = ["口", Num(20_000), 1, 5]
                d.cloth_semen[1] = ["上衣", 10, 1, 10]
                d.condom_decoration[(1, 0)] = [1]
                d.semen_flow = [
                    {
                        "source": {"part": 1},
                        "targets": [
                            {"part": 2, "remaining_volume": Num(10_000)}
                        ],
                    }
                ]
            dirty.clean_locker_semen(1)
            hypnosis.set(
                1,
                hypnosis_degree=60,
                increase_body_sensitivity=True,
                roleplay=[1, 2],
            )
            player_ability.set(
                1,
                follow_count=3,
                hormone=True,
                today_sanity_point_cost=Num(12_500),
                air_hypnosis_position=["中枢"],
            )
            power.set_plant(
                aux_reactors=4,
                clean=(1, 2, 3),
                batteries=(2, 1, 0),
                main_operators=(1, 0, 0, 0),
            )
            pregnancy.set_milk_max(1, 350)
            pregnancy.update(
                1,
                reproduction_period=2,
                lactation_flag=True,
                fetus_count=2,
                born_time=now,
                prenatal_point=7.5,
            )
            wardrobe.set(1, "equipment_condition", 85.0)
            wardrobe.set(1, "stolen_panties_in_unconscious", True)
            wardrobe.set_part(1, "cloth_wear", 1, [101])
            fridge.add(fridge.MILK, 1, 120)
            fridge.add(fridge.URINE, 1, 45)
            effects = buf.effects()
        core.reset_state(core.preview(core.state(), effects))

    def test_live_world_reads_and_noop_writes_skip_get_struct_view(
        self,
    ) -> None:
        """实时 World 上 10 域单字段读取与无变更写入全部走 get_struct_field 且零 get_struct_view"""
        self._seed_live_world()
        now = game_time.now()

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
            self.assertEqual(needs.get(1, "tired"), num.from_int(40))
            self.assertEqual(needs.get(1, "hit_max"), 1000)
            self.assertEqual(h_meters.get(1, "eja"), num.from_int(250))
            self.assertEqual(h_meters.get(1, "extra_semen"), 30)
            self.assertEqual(country.reputation(1), 55.5)
            self.assertEqual(country.infection_rate(2), 12.25)
            self.assertEqual(country.patient_ratio(2), 0.5)
            self.assertEqual(country.table(country.REPUTATION), {1: 55.5})
            self.assertEqual(country.last_week_rate(), 42.5)
            self.assertEqual(dirty.get(1, "a_clean"), 2)
            self.assertEqual(dirty.enema_capacity(1), 15)
            self.assertEqual(dirty.get(1, "absorbed_total_semen"), Num(50_000))
            self.assertTrue(dirty.has_semen_flow(1))
            self.assertEqual(dirty.body_semen_amount(1, 1), Num(20_000))
            self.assertEqual(dirty.body_semen_level(1, 1), 1)
            self.assertEqual(dirty.body_semen_total(1, 1), 5)
            self.assertEqual(dirty.cloth_semen_amount(1, 1), 10)
            self.assertTrue(dirty.has_condom_decoration(1))
            self.assertFalse(dirty.has_locker_semen(1))
            self.assertTrue(dirty.needs_reset(1))
            self.assertEqual(hypnosis.degree(1), 60)
            self.assertTrue(hypnosis.get(1, "increase_body_sensitivity"))
            self.assertEqual(hypnosis.roleplay(1), [1, 2])
            self.assertEqual(player_ability.get(1, "follow_count"), 3)
            self.assertEqual(
                player_ability.get(1, "today_sanity_point_cost"), Num(12_500)
            )
            self.assertEqual(
                player_ability.get(1, "air_hypnosis_position"), ["中枢"]
            )
            self.assertEqual(pregnancy.milk_max(1), 350)
            self.assertEqual(pregnancy.get(1, "reproduction_period"), 2)
            self.assertTrue(pregnancy.get(1, "lactation_flag"))
            self.assertEqual(pregnancy.get(1, "fetus_count"), 2)
            self.assertEqual(pregnancy.get(1, "born_time"), now)
            self.assertEqual(pregnancy.get(1, "prenatal_point"), 7.5)
            self.assertEqual(fridge.table(fridge.MILK), {1: 120})
            self.assertEqual(fridge.table(fridge.URINE), {1: 45})

            with mock.patch.object(core, "in_settlement", return_value=True):
                needs.add(1, "tired", num.from_int(10), max=num.from_int(40))
                needs.add(1, "hit", num.Num(0))
                needs.set(1, tired=num.from_int(40), hit_max=1000)
                h_meters.add(1, "eja", num.from_int(50), max=num.from_int(250))
                h_meters.set(1, eja=num.from_int(250), extra_semen=30)
                country.set_reputation(1, 55.5)
                country.set_last_week_rate(42.5)
                dirty.set(1, a_clean=2, absorbed_total_semen=Num(50_000))
                dirty.clean_locker_semen(1)
                hypnosis.set(1, hypnosis_degree=60, roleplay=[1, 2])
                player_ability.set(
                    1, follow_count=3, air_hypnosis_position=["中枢"]
                )
                power.set_plant(aux_reactors=4, clean=(1, 2, 3))
                pregnancy.set_milk_max(1, 350)
                pregnancy.update(
                    1,
                    reproduction_period=2,
                    lactation_flag=True,
                    born_time=now,
                    prenatal_point=7.5,
                )
                wardrobe.set(1, "equipment_condition", 85.0)
                wardrobe.set_fields(
                    1,
                    equipment_condition=85.0,
                    stolen_panties_in_unconscious=True,
                )
                wardrobe.set_part(1, "cloth_wear", 1, [101])
                fridge.add(fridge.MILK, 1, 0)
                fridge.drop({999})

            self.assertGreater(field_spy.call_count, 50)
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
            self.assertEqual(needs.get(1, "tired", view), num.from_int(40))
            self.assertEqual(h_meters.get(1, "eja", view), num.from_int(250))
            self.assertEqual(country.last_week_rate(view), 42.5)
            self.assertEqual(dirty.get(1, "a_clean", view), 2)
            self.assertEqual(hypnosis.degree(1, view), 60)
            self.assertEqual(player_ability.get(1, "follow_count", view), 3)
            self.assertEqual(pregnancy.milk_max(1, view), 350)
            self.assertEqual(pregnancy.get(1, "fetus_count", view), 2)
            self.assertEqual(fridge.table(fridge.MILK, view), {1: 120})
            self.assertEqual(view_spy.call_count, 0)

        for slot in (
            ("c", "1", needs.KEY),
            ("c", "1", h_meters.KEY),
            ("g", country.KEY),
            ("c", "1", dirty.KEY),
            ("c", "1", hypnosis.KEY),
            ("c", "1", player_ability.KEY),
            ("c", "1", pregnancy.KEY),
            ("g", fridge.KEY),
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
            self.assertEqual(needs.get(1, "hit"), num.from_int(500))
            self.assertEqual(h_meters.get(1, "semen"), num.from_int(150))
            self.assertEqual(country.reputation(1), 55.5)
            self.assertEqual(dirty.cloth_semen_amount(1, 1), 10)
            self.assertEqual(hypnosis.roleplay(1), [1, 2])
            self.assertEqual(power.storage_max(), power.storage_max())
            self.assertEqual(pregnancy.milk_max(1), 350)
            self.assertEqual(fridge.table(fridge.URINE), {1: 45})
            self.assertEqual(implicit_spy.call_count, 0)

        for slot in (
            ("c", "1", needs.KEY),
            ("c", "1", h_meters.KEY),
            ("g", country.KEY),
            ("c", "1", dirty.KEY),
            ("c", "1", hypnosis.KEY),
            ("g", power.PLANT),
            ("c", "1", pregnancy.KEY),
            ("g", fridge.KEY),
        ):
            self.assertIn(slot, implicit_reads)

    def test_staged_draft_offstage_snapshot_and_game_state_parity(
        self,
    ) -> None:
        """草稿暂存、离场角色、点时刻快照隔离与显式 GameState 读取保持完全一致"""
        self._seed_live_world()
        snap = core.state()
        needs_snap = needs.of(1)
        meters_snap = h_meters.of(1)
        hyp_snap = hypnosis.of(1)
        preg_snap = pregnancy.of(1)
        plant_snap = power.plant()

        pick_buf = working.open_pick()
        try:
            needs.add(1, "tired", num.from_int(10))
            h_meters.add(1, "eja", num.from_int(25))
            country.set_reputation(1, 99.0)
            dirty.set(1, a_clean=9)
            hypnosis.set(1, hypnosis_degree=90)
            player_ability.set(1, follow_count=8)
            power.set_plant(aux_reactors=6)
            pregnancy.set_milk_max(1, 500)
            wardrobe.set(1, "equipment_condition", 40.0)
            fridge.add(fridge.MILK, 1, 30)

            self.assertEqual(needs.get(1, "tired"), num.from_int(50))
            self.assertEqual(h_meters.get(1, "eja"), num.from_int(275))
            self.assertEqual(country.reputation(1), 99.0)
            self.assertEqual(dirty.get(1, "a_clean"), 9)
            self.assertEqual(hypnosis.degree(1), 90)
            self.assertEqual(player_ability.get(1, "follow_count"), 8)
            self.assertEqual(power.plant()["aux_reactors"], 6)
            self.assertEqual(pregnancy.milk_max(1), 500)
            self.assertEqual(wardrobe.of(1).equipment_condition, 40.0)
            self.assertEqual(fridge.table(fridge.MILK), {1: 150})

            self.assertEqual(needs_snap["tired"], num.from_int(40))
            self.assertEqual(meters_snap["eja"], num.from_int(250))
            self.assertEqual(hyp_snap["hypnosis_degree"], 60)
            self.assertEqual(preg_snap.reproduction_period, 2)
            self.assertEqual(plant_snap["aux_reactors"], 4)
            self.assertEqual(needs.get(1, "tired", snap), num.from_int(40))
            self.assertEqual(h_meters.get(1, "eja", snap), num.from_int(250))
            self.assertEqual(dirty.get(1, "a_clean", snap), 2)
            self.assertEqual(hypnosis.degree(1, snap), 60)
            self.assertEqual(pregnancy.milk_max(1, snap), 350)
            self.assertEqual(fridge.table(fridge.MILK, snap), {1: 120})
        finally:
            working.finish_pick(pick_buf)

        self.assertEqual(needs.get(1, "tired"), num.from_int(40))
        self.assertEqual(h_meters.get(1, "eja"), num.from_int(250))

        with working.based_on(core.state()) as buf:
            roster.remove(1)
            effects = buf.effects()
        core.reset_state(core.preview(core.state(), effects))
        self.assertFalse(core.world().has_character("1"))
        self.assertEqual(needs.get(1, "tired"), num.from_int(40))
        self.assertEqual(h_meters.get(1, "eja"), num.from_int(250))
        self.assertEqual(dirty.get(1, "a_clean"), 2)
        self.assertEqual(dirty.body_semen_amount(1, 1), Num(20_000))
        self.assertEqual(hypnosis.degree(1), 60)
        self.assertEqual(player_ability.get(1, "follow_count"), 3)
        self.assertEqual(pregnancy.milk_max(1), 350)
        self.assertEqual(pregnancy.get(1, "fetus_count"), 2)
        off_snap = core.state()
        self.assertEqual(needs.get(1, "tired", off_snap), needs.get(1, "tired"))
        self.assertEqual(
            h_meters.get(1, "eja", off_snap), h_meters.get(1, "eja")
        )

    def test_outside_settlement_rule_writes_still_raise(self) -> None:
        """在步/选择/重置之外调用规则写入（含无变更参数）仍抛出 RuntimeError"""
        self._seed_live_world()
        with self.assertRaises(RuntimeError):
            needs.add(1, "tired", num.Num(0))
        with self.assertRaises(RuntimeError):
            needs.set(1, tired=num.from_int(40))
        with self.assertRaises(RuntimeError):
            h_meters.add(1, "eja", num.Num(0))
        with self.assertRaises(RuntimeError):
            h_meters.set(1, eja=num.from_int(250))

    def test_needs_premises_skip_get_struct_view(self) -> None:
        """已迁移的高频生理需求前提函数在实时 World 上零 get_struct_view"""
        self._seed_live_world()
        with mock.patch.object(
            _world_structs,
            "get_struct_view",
            wraps=_world_structs.get_struct_view,
        ) as view_spy:
            self.assertEqual(base_prem.handle_hp_low(1), 0)
            self.assertEqual(base_prem.handle_hp_high(1), 0)
            self.assertEqual(base_prem.handle_hp_max(1), 0)
            self.assertEqual(base_prem.handle_mp_0(1), 0)
            self.assertEqual(base_prem.handle_mp_low(1), 0)
            self.assertEqual(base_prem.handle_tired_le_0(1), 0)
            self.assertEqual(base_prem.handle_sanity_point_0(1), 0)
            self.assertEqual(base_prem.handle_desire_point_ge_80(1), 0)
            self.assertEqual(view_spy.call_count, 0)
