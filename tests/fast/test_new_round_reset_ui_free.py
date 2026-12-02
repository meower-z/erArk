"""
新周目无界面重置与送别对话测试
==============================
- NewRoundResetUiFreeTest：在禁用界面与结算模块的子进程中验证新周目重置及状态结果。
- FarewellTest：验证送别对话通过 ui_hooks 输出文本并清理必显标记。
"""

from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Modules.domains import activity
from Script.Modules.gameplay_resolution import new_round_service as svc
from Script.Modules.gameplay_resolution import ui_hooks
from tests import kernel_data, npc_templates, talk_rows
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

CHILD_RUN = """
from Script.Config import character_config, game_config, map_config
from tests import npc_templates
tem = npc_templates.template()
character_config.character_tem_list[tem.AdvNpc] = tem
map_config.init_map_data(edges=False)
from Script.Core import get_text
from Script.Kernel import core
from Script.Modules.domains import identity, npc_template, playthrough
from Script.Modules.domains import relations, roster
from Script.Modules.gameplay_resolution import new_round_inherit_service as inh
from Script.Modules.gameplay_resolution import new_round_service as svc
from Script.Modules.gameplay_resolution import actions, starts, working
from Script.Modules.save_load import kernel_state, reset
from tests import chara_abilities, kernel_data
from tests.chara_activity import place
from tests.world import DEFAULT_SCENE, start_time
fallen = [cid for cid in npc_template.ids() if cid][0]
kernel_data.reset_clock(start_time(), {})
for cid in (0, fallen):
    kernel_data.put(identity.put, identity.Identity(cid, name=str(cid), sex=cid % 2))
    kernel_data.put(relations.favorability.set, cid, {0: 0})
    chara_abilities.zero_tables(cid)
    place(cid, DEFAULT_SCENE)
kernel_data.put(roster.add, fallen)
with kernel_data.writing():
    playthrough.set_game_round(1)
    for cid in game_config.config_first_bonus:
        playthrough.set_setting(playthrough.FIRST_BONUS, cid, True)
world = {cid: 0 for cid in game_config.config_world_setting}
picked = min(world)
world[picked] = 1
choices = svc.choices([0] * 7, [fallen], world)
reset.frontend("panel")(lambda new, why: new)
core.load((working, actions, starts, reset))
kernel_state.new_round(choices)
woke = inh.awakening()
done = get_text._("继承数据覆盖完毕\\n")
payload["round"] = playthrough.game_round()
payload["report_done"] = woke.report.endswith(done)
payload["report_lines"] = woke.report.count("\\n")
payload["achieved"] = list(woke.achieved)
payload["first_bonus"] = sorted(set(playthrough.settings(playthrough.FIRST_BONUS).values()))
payload["world"] = playthrough.setting(playthrough.WORLD, picked)
payload["roster"] = sorted(roster.active())
payload["fallen"] = fallen
"""
""" 在无界面子进程中构造旧周目状态并执行 kernel_state.new_round 的脚本源码。 """


TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_tem,
    game_config.load_clothing_type,
    game_config.load_entertainment,
    game_config.load_collection_bonus_data,
    game_config.load_facility,
    game_config.load_facility_effect,
    game_config.load_facility_open,
    game_config.load_resouce,
    game_config.load_experience,
    game_config.load_medical_body_system,
    game_config.load_medical_severity,
    game_config.load_medical_complication,
    game_config.load_medical_hospital_level,
    game_config.load_item,
    game_config.load_juel,
    game_config.load_race,
    game_config.load_birthplace,
    game_config.load_nation,
    game_config.load_restaurant,
    game_config.load_recipes,
    game_config.load_talent_type_data,
    game_config.load_first_bonus,
    game_config.load_chara_setting,
    game_config.load_system_setting,
    game_config.load_physical_exam_setting,
    game_config.load_assistant_services,
    game_config.load_confinement_training_setting,
    game_config.load_body_manage_requirement,
    game_config.load_world_setting,
    game_config.load_new_round_inherit,
    game_config.load_vehicle,
    game_config.load_achievement,
}
""" 子进程载入的配置表：子进程读到的表及载入这些表所依赖的表。 """


class NewRoundResetUiFreeTest(FastTestCase):
    """新周目重置在无界面子进程中独立运行的隔离测试。"""

    def test_new_round_reset_runs_without_ui(self) -> None:
        """验证无界面子进程执行新周目重置时不加载禁用模块，且周目、报告、成就、设定与名册均正确。"""
        child = run_ui_free(CHILD_RUN, boot=TABLES)
        self.assertEqual((child.loaded, child.attempted), ([], []))
        payload = child.payload
        self.assertEqual(payload["round"], 2)
        self.assertTrue(payload["report_done"])
        self.assertGreater(cast(int, payload["report_lines"]), 5)
        self.assertEqual(payload["achieved"], [1, 2])
        self.assertEqual(payload["first_bonus"], [False])
        self.assertEqual(payload["world"], 1)
        self.assertIn(payload["fallen"], cast(list[int], payload["roster"]))


class FarewellTest(FastTestCase):
    """新周目送别对话服务（farewell）的单元测试。"""

    def test_farewell_shows_talk_and_clears_flag(self) -> None:
        """
        验证 farewell 通过 ui_hooks 输出一条送别口上，并清空送别标记与必显列表；
        模板表换成一个合成模板，口上表换成一句合成送别口上。
        """
        cid = npc_templates.STAND_IN
        self.enterContext(npc_templates.only(npc_templates.template(cid)))
        self.enterContext(
            talk_rows.only(talk_rows.row("new_round_farewell", "{Name}道别"))
        )
        self.world.chara(0, "博士")
        self.world.chara(cid, f"干员{cid}")
        talks: list[str] = []
        with (
            mock.patch.object(
                ui_hooks, "_rich_talks", [lambda text, **kw: talks.append(text)]
            ),
            kernel_data.writing(),
        ):
            svc.farewell(cid)
        self.assertEqual(len(talks), 1)
        self.assertIn(f"干员{cid}道别", talks[0])
        flag = activity.second_behavior(cid, "new_round_farewell")
        self.assertEqual(flag, 0)
        self.assertNotIn("new_round_farewell", activity.must_show(cid))
