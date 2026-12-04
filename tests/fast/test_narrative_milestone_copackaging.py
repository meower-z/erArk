"""
妊娠、卵生与外勤完成里程碑合包回归测试（F6/F7）
=============================================
- PregnancyEggMilestoneCopackTest（F6）：验证受精、妊娠、临盆、育儿、成长与带壳/无壳卵里程碑合包及陈旧必显隔离。
- CommissionFinishCopackTest（F7）：验证多项外勤完成按委托独立合包（含 1104 载具提示）且蚀刻章落后发出。
"""

import datetime
from unittest import mock

from Script.Design import game_time, handle_premise, second_behavior
from Script.Modules.domains import (
    abilities,
    activity,
    commission,
    player_collection,
    pregnancy,
    relations,
    roster,
)
from Script.Protocol import StoryPacket
from Script.System.Field_Commission_System import field_commission_function
from Script.System.Pregnancy_System import (
    egg_handle,
    pregnancy_constant,
    pregnancy_handle,
    soft_egg_handle,
)
from tests import chara_abilities as ca
from tests import talk_rows
from tests.fast.test_narrative_order_copackaging import (
    BridgeCase,
    NPC,
    NPC2,
    ops_text,
)

HARD_EGG_RACE = 6
""" 测试带壳卵生种族编号（6）。 """
SOFT_EGG_RACE = 11
""" 测试无壳卵生种族编号（11）。 """


class PregnancyEggMilestoneCopackTest(BridgeCase):
    """F6：妊娠、成长与带壳/无壳卵里程碑同包与陈旧必显隔离测试。"""

    def test_pregnancy_and_growth_milestones_copack_and_isolate_stale(
        self,
    ) -> None:
        """验证受精、妊娠、临盆、育儿、育儿完成、成长为学员与少女均先排陈旧必显再单包输出。"""
        rows = (
            talk_rows.row("born", "陈旧必显台词。"),
            talk_rows.row("fertilization", "受精口上。"),
            talk_rows.row("pregnancy", "妊娠口上。"),
            talk_rows.row("parturient", "临盆口上。"),
            talk_rows.row("rearing", "育儿口上。"),
            talk_rows.row("rearing_complete", "育儿完成口上。"),
            talk_rows.row("child_to_loli", "幼女成长口上。"),
            talk_rows.row("loli_to_girl", "少女成长口上。"),
        )
        self.world.chara(NPC2, "小女儿")
        relations.mother_id.set(NPC2, NPC)
        relations.father_id.set(NPC2, 0)
        relations.child_id_list.set(NPC, [NPC2])
        relations.child_id_list.set(0, [NPC2])

        with talk_rows.only(*rows):
            self.reset_events()
            second_behavior.character_get_second_behavior(NPC, "born")
            pregnancy.update(NPC, ovulation_flag=True, fertilization_rate=100.0)
            with mock.patch("random.randint", return_value=100):
                pregnancy_handle.check_fertilization(NPC)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 2)
            self.assertIn("陈旧必显台词。", ops_text(pkts[0].ops))
            self.assertLess(
                ops_text(pkts[1].ops).index("受精口上。"),
                ops_text(pkts[1].ops).index("获得了[受精]"),
            )

            self.reset_events()
            ca.talent(NPC)[123] = 1
            pregnancy.update(
                NPC,
                fertilization_time=game_time.now()
                - datetime.timedelta(days=pregnancy_constant.PREGNANCY_DAY),
            )
            pregnancy_handle.check_pregnancy(NPC)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("妊娠口上。"),
                ops_text(pkts[0].ops).index("从[受精]转变为[妊娠]"),
            )

            self.reset_events()
            pregnancy.update(
                NPC,
                fertilization_time=game_time.now()
                - datetime.timedelta(days=pregnancy_constant.PARTURIENT_DAY),
            )
            pregnancy_handle.check_near_born(NPC)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("临盆口上。"),
                ops_text(pkts[0].ops).index("从[妊娠]转变为[临盆]"),
            )

            self.reset_events()
            abilities.talent(NPC).merge({22: 0, 23: 1})
            abilities.talent(NPC2)[101] = 1
            pregnancy.update(
                NPC2,
                born_time=game_time.now()
                - datetime.timedelta(
                    days=pregnancy_constant.POSTPARTUM_REST_DAY
                ),
            )
            pregnancy_handle.check_rearing(NPC)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("育儿口上。"),
                ops_text(pkts[0].ops).index("从[产后]转变为[育儿]"),
            )

            self.reset_events()
            pregnancy.update(
                NPC2,
                born_time=game_time.now()
                - datetime.timedelta(
                    days=pregnancy_constant.REARING_COMPLETE_DAY
                ),
            )
            pregnancy_handle.check_rearing_complete(NPC)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("育儿完成口上。"),
                ops_text(pkts[0].ops).index("成长为了[幼女]"),
            )

            self.reset_events()
            pregnancy.update(
                NPC2,
                born_time=game_time.now()
                - datetime.timedelta(days=pregnancy_constant.GROW_TO_LOLI_DAY),
            )
            with mock.patch.object(
                handle_premise,
                "handle_self_is_player_daughter",
                return_value=1,
            ):
                pregnancy_handle.check_grow_to_loli(NPC2)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("幼女成长口上。"),
                ops_text(pkts[0].ops).index("成长为了[学员]"),
            )

            self.reset_events()
            pregnancy.update(
                NPC2,
                born_time=game_time.now()
                - datetime.timedelta(days=pregnancy_constant.GROW_TO_GIRL_DAY),
            )
            with mock.patch.object(
                handle_premise,
                "handle_self_is_player_daughter",
                return_value=1,
            ):
                pregnancy_handle.check_grow_to_girl(NPC2)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("少女成长口上。"),
                ops_text(pkts[0].ops).index("成长为了[少女]"),
            )

    def test_egg_and_soft_egg_milestones_copack(self) -> None:
        """验证带壳卵两处鉴定与无壳卵体外受精均将口上与横幅提示合为一包。"""
        self.world.chara(NPC2, "卵生干员", race=HARD_EGG_RACE)
        rows = (
            talk_rows.row("egg_fertilized", "带壳受精卵口上。"),
            talk_rows.row("soft_egg_fertilized", "无壳受精卵口上。"),
        )
        with talk_rows.only(*rows):
            egg1 = egg_handle.add_egg(NPC2, True)
            with pregnancy.editing(NPC2) as preg:
                preg.eggs[egg1]["lay_time"] -= datetime.timedelta(days=2)
            self.reset_events()
            egg_handle.npc_identify_eggs_settle(NPC2)
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("带壳受精卵口上。"),
                ops_text(pkts[0].ops).index("已经受精"),
            )

            egg2 = egg_handle.add_egg(NPC2, True)
            with pregnancy.editing(NPC2) as preg:
                preg.eggs[egg2]["held_by_player"] = True
            player_collection.add_held_egg(NPC2, egg2)
            self.reset_events()
            egg_handle.identify_held_eggs_settle()
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("带壳受精卵口上。"),
                ops_text(pkts[0].ops).index("已经受精"),
            )

            self.world.chara(3, "无壳干员", race=SOFT_EGG_RACE)
            player_collection.add_soft_egg(
                3,
                game_time.now() - datetime.timedelta(hours=2),
                list(activity.position(0)),
                2000.0,
            )
            self.reset_events()
            with mock.patch("random.randint", return_value=1):
                soft_egg_handle.check_soft_eggs_fertilization()
            pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
            self.assertEqual(len(pkts), 1)
            self.assertLess(
                ops_text(pkts[0].ops).index("无壳受精卵口上。"),
                ops_text(pkts[0].ops).index("已送往育儿室孵化"),
            )


class CommissionFinishCopackTest(BridgeCase):
    """F7：多外勤完成逐委托合包与蚀刻章延后测试。"""

    def test_two_commissions_emit_one_packet_each_with_achievements_after(
        self,
    ) -> None:
        """验证两项到期外勤先排队长陈旧必显，再各发一包含队长口上与奖励提示（含 1104 载具），蚀刻章在其后。"""
        self.world.chara(NPC2, "凯尔希")
        roster.add(NPC)
        roster.add(NPC2)
        due = game_time.now() - datetime.timedelta(minutes=1)
        commission.start(1104, [NPC], due, [])
        commission.start(2, [NPC2], due, [])
        second_behavior.character_get_second_behavior(NPC, "born")
        rows = (
            talk_rows.row("born", "陈旧队长必显。"),
            talk_rows.row(
                "end_field_commission_as_leader", "{Name}汇报外勤完成。"
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.object(
                field_commission_function,
                "settle_recruit_new_chara",
                return_value="",
            ),
        ):
            field_commission_function.judge_field_commission_finish()
        pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertGreaterEqual(len(pkts), 4)
        self.assertIn("陈旧队长必显。", ops_text(pkts[0].ops))
        c1 = ops_text(pkts[1].ops)
        self.assertIn("获得了一辆新的载具", c1)
        self.assertIn("阿米娅汇报外勤完成。", c1)
        self.assertIn("完成了委托：", c1)
        self.assertLess(
            c1.index("阿米娅汇报外勤完成。"), c1.index("完成了委托：")
        )
        self.assertIn("获得蚀刻章", ops_text(pkts[2].ops))
        c2 = ops_text(pkts[3].ops)
        self.assertIn("凯尔希汇报外勤完成。", c2)
        self.assertIn("完成了委托：", c2)
        self.assertLess(
            c2.index("凯尔希汇报外勤完成。"), c2.index("完成了委托：")
        )

    def test_check_fertilization_soft_egg_early_return_keeps_pending_must_show(
        self,
    ) -> None:
        """验证无壳卵生早退路径不会提前消费待播必显行为。"""
        with pregnancy.editing(NPC) as preg:
            preg.ovulation_flag = True
        second_behavior.character_get_second_behavior(NPC, "lay_soft_egg")
        with mock.patch.object(egg_handle, "is_egg_soft", return_value=True):
            result = pregnancy_handle.check_fertilization(NPC)
        self.assertEqual(result, 0)
        self.assertIn("lay_soft_egg", activity.must_show(NPC))
        self.assertEqual(self.packets(), [])
