"""
外勤委托服务无界面子进程测试
============================
在拦截界面与结算导入的子进程中运行外勤委托与选人两项服务，验证它们可独立运行且结果正确。
"""

from typing import Any, cast

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.fast.test_field_commission_services import FIXTURES
from tests.ui_free_subprocess import run_ui_free

UI_FREE_RUN = FIXTURES + """
import datetime
from Script.Config import map_config, normal_config
from Script.Design import attr_calculation, game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, activity, chara_profile, commission, facility
from Script.Modules.domains import flags
from Script.Modules.domains import identity, location, modes, relations, roster
from Script.Modules.domains import wardrobe, warehouse
from Script.Modules.gameplay_resolution import commission_roster_service as view
from Script.Modules.gameplay_resolution import field_commission_service as fc
from Script.Modules.gameplay_resolution import narrative_hooks
from plugins import working_buffer as working
from tests import chara_abilities, kernel_data
from tests.chara_activity import place
from tests.world import DEFAULT_SCENE, start_time
map_config.init_map_data(edges=False)
normal_config.system_setting = attr_calculation.get_system_setting_zero()
kernel_data.reset_clock(start_time(), {})
for cid in (0, 1, 2, 3):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", adv=cid))
    chara_abilities.zero_tables(cid)
    kernel_data.put(wardrobe.put, cid, attr_calculation.get_cloth_zero())
    place(cid, DEFAULT_SCENE)
    if cid:
        kernel_data.put(roster.add, cid)
LEADER = "start_field_commission_as_leader"
make(game_config.config_talk, config_def.Talk, "t1", behavior_id=LEADER,
     adv_id=0, premise="high_1", context="{Name}出发")
game_config.config_talk_data_by_chara_adv[LEADER] = {0: {1: ["t1"]}}
game_config.config_talk_premise_data["t1"] = {"high_1"}
rows = []
with working.based_on(core.state()):
    warehouse.start({})
    warehouse.set(RES, 9)
    location.set_move(9001, game_time.now())
    location.arrive()
    facility.set_level(14, 0)
    commission.add_vehicle(91, 2, 0)
    commission.add_vehicle(92, 1, 1)
    abilities.talent(1)[201] = 1
    abilities.talent(2)[211] = 1
    abilities.ability(1)[SKILL] = 3
    abilities.ability(2)[SKILL] = 2
    wardrobe.set(1, "equipment_condition", 2)
    wardrobe.set(2, "equipment_condition", -2)
    chara_profile.chara_setting.set(2, {2: 1})
    relations.father_id.set(2, 0)
    rows.append([fc.visible_commissions(False), fc.visible_commissions(True)])
    modes.set_debug(True)
    rows.append([fc.visible_commissions(False), fc.visible_commissions(True)])
    modes.set_debug(False)
    rows.append([fc.required_advs(9105), fc.required_advs(9101)])
    rows.append([fc.demand_parts(9105, [1]), fc.demand_parts(9102, [])])
    chosen = {}
    fc.add_vehicle(chosen, 91)
    fc.add_vehicle(chosen, 91)
    fc.add_vehicle(chosen, 91)
    fc.add_vehicle(chosen, 92)
    fc.remove_vehicle(chosen, 92)
    rows.append([sorted(chosen.items()), fc.available_vehicles()])
    rows.append([fc.fleet_speed(chosen), fc.fleet_speed({}), fc.fleet_effects(chosen)])
    team = []
    lead = fc.toggle_member(team, 0, 1, 9101)
    lead = fc.toggle_member(team, lead, 2, 9101)
    lead = fc.toggle_member(team, lead, 3, 9101)
    lead = fc.toggle_member(team, lead, 1, 9101)
    lead = fc.toggle_member(team, lead, 1, 9101)
    ready = fc.readiness(9101, team, chosen)
    rows.append([list(team), lead, ready.all, ready.capacity, fc.default_lead(0, team)])
    picked = []
    view.auto_pick(9105, picked)
    state = view.RosterView(skill=SKILL)
    for key in ("filter_fall", "filter_fall", "filter_fall", "sort_col", f"sort_{SKILL}"):
        view.press(state, key)
    listed = [view.candidates(view.RosterView(), [])]
    for fall in range(5):
        listed.append(view.candidates(view.RosterView(filter_fall=fall), []))
    listed.append(view.candidates(state, [2]))
    rows.append([picked, listed, view.page_of(list(range(45)), 9)[:2]])
    rows.append([view.skill_value(1, SKILL, True), view.equipment_label(2), view.skill_value(2, SKILL, True)])
    rows.append([view.skill_columns()[0][1] == SKILL, view.can_dispatch(1)])
    talks = []; narrative_hooks.on_story(talks.append)
    near = fc.dispatch(9101, team, chosen, 1)
    far = fc.dispatch(9202, [3], {}, 0)
    gone = [flags.get(c, "field_commission") for c in (1, 2, 3)]
    rows.append([near.days, far.days, warehouse.amount(RES), gone])
    rows.append([sorted(roster.active()), commission.vehicles()[91]])
    rows.append(list(commission.ongoing()[9101].team))
    rows.append([len(talks), activity.second_behavior(1, "start_field_commission_as_leader")])
payload["rows"] = rows
"""
""" 在无界面子进程中依次调用两项服务全部入口的测试脚本；子进程不载入口上，队长出发时说的是片段注入的一条合成口上。 """


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_behavior_effect_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_body_part,
    game_config.load_facility,
    game_config.load_resouce,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_system_setting,
    game_config.load_assistant_services,
    game_config.load_commission,
    game_config.load_vehicle,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖，口上除外，片段自带合成口上 """


class UiFreeRunTest(FastTestCase):
    """外勤委托与选人服务无界面子进程隔离运行测试类。"""

    def test_services_run_without_ui_or_settle(self) -> None:
        """验证两项服务不导入界面与结算模块并结果正确。"""
        run = run_ui_free(UI_FREE_RUN, boot=CHILD_TABLES)
        self.assertEqual((run.loaded, run.attempted), ([], []))
        rows = cast(list[Any], run.payload["rows"])
        self.assertEqual(rows[0], [[9202, 9105, 9101], [9102]])
        self.assertEqual(
            rows[1],
            [[9202, 9201, 9105, 9103, 9101, 9104], [9106, 9102]],
        )
        self.assertEqual(rows[2], [[3], []])
        self.assertEqual([met for _t, met in rows[3][0]], [False, True])
        self.assertEqual(rows[4], [[[91, 2]], [[91, 2]]])
        self.assertEqual(rows[5], [3, 1, ["加速"]])
        self.assertEqual(rows[6], [[2, 1], 2, True, 8, 2])
        fall = [[1, 2, 3], [3], [1, 2], [1], [2]]
        self.assertEqual(rows[7], [[3], [[1, 2, 3], *fall, [1]], [2, 3]])
        self.assertEqual(rows[8], [4, ["损坏", "red"], 1])
        self.assertEqual(rows[10], [2.2, 3, 4, [9101, 9101, 9202]])
        self.assertEqual(rows[11], [[], [2, 2]])
        self.assertEqual(rows[12], [1, 2])
        self.assertEqual(rows[13], [1, 0])
