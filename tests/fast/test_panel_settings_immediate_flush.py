# -*- coding: UTF-8 -*-
"""
玩法与功能面板全局偏好即时写盘测试
==================================
验证在游戏内各面板修改全局偏好时，无需存档或读档即刻写入 settings.json，
在模拟重启后保留；只读或失败路径及临时筛选不触发写盘。
"""

import json
import os
import subprocess
import sys
import tempfile
from typing import Any
from unittest import mock

from Script.Config import character_config, game_config, normal_config
from Script.Core import constant, flow_handle, game_type
from Script.Design import handle_premise
from Script.Kernel import core
from Script.Modules.domains import abilities, identity
from Script.Modules.gameplay_resolution import (
    medical_diagnose_service,
    prts_service,
)
from plugins import working_buffer as working
from Script.Modules.save_load import settings
from Script.Modules.tk_ui import player_pick
from Script.System.Medical_System import medical_constant
from Script.UI.Moudle import draw, view
from Script.UI.Panel import (
    instruct_filter_panel,
    make_food_confirm_panel,
    make_food_panel,
    pregnancy_panel,
    see_instruct_panel,
)
from tests import chara_abilities as ca, npc_templates
from tests.fast.base import FastTestCase
from tests.world import ROOT

IN_SCENE_FLUSH_CHILD = """
import json
import sys
from types import ModuleType

sys.modules["Script.Core.image_catalog"] = ModuleType(
    "Script.Core.image_catalog"
)

from Script.Config import normal_config
from Script.Core import game_type
from Script.Modules.save_load import settings

normal_config.init_normal_config()
from Script.UI.Panel import in_scene_panel

settings.path = sys.argv[1]
normal_config.system_setting = game_type.System_Setting()
normal_config.system_setting.draw_setting = {10: 0}
settings.install()

panel = in_scene_panel.InScenePanel(100)
panel.show_and_hide_panel(0)
with open(settings.path, encoding="utf-8") as setting_file:
    after_zero = json.load(setting_file)["scene_panel_show"][0]

panel.show_and_hide_panel(5)
with open(settings.path, encoding="utf-8") as setting_file:
    after_five = json.load(setting_file)["draw_setting"]["10"]

settings._live = None
settings._saved = None
settings._owned_preferences = set()
normal_config.system_setting = game_type.System_Setting()
settings.install()
print(
    json.dumps(
        [
            after_zero,
            after_five,
            normal_config.system_setting.scene_panel_show[0],
            normal_config.system_setting.draw_setting[10],
        ]
    )
)
"""
""" 在独立轻量子进程中验证 InScenePanel.show_and_hide_panel 即时写盘与重启保留。 """


class PanelSettingsImmediateFlushTest(FastTestCase):
    """各玩法与功能面板修改全局偏好后立即落盘并跨重启保留的测试集。"""

    def setUp(self) -> None:
        """创建博士角色、挂接独立临时 settings.json 并安装全局设置。"""
        super().setUp()
        self.world.chara(0, "博士")
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = os.path.join(folder, "settings.json")
        self.enterContext(mock.patch.object(settings, "path", self.path))
        self.enterContext(mock.patch.object(settings, "_live", None))
        self.enterContext(mock.patch.object(settings, "_saved", None))
        self.enterContext(
            mock.patch.object(settings, "_owned_preferences", set())
        )
        self.enterContext(mock.patch.object(settings, "_has_ai", False))
        normal_config.system_setting = game_type.System_Setting()
        settings.install()

    def restart(self) -> None:
        """模拟关闭窗口后重启：清空内存中的全局设置状态并重新 install。"""
        settings._live = None
        settings._saved = None
        settings._owned_preferences = set()
        normal_config.system_setting = game_type.System_Setting()
        settings.install()

    def on_disk(self) -> dict[str, Any]:
        """读取临时 settings.json 并返回解析后的字典。"""
        with open(self.path, encoding="utf-8") as setting_file:
            return json.load(setting_file)

    def test_in_scene_panel_toggle_flushes_immediately(self) -> None:
        """场景面板切换子面板显示与详细污浊开关立即写盘并跨重启保留。"""
        result = subprocess.run(
            [sys.executable, "-c", IN_SCENE_FLUSH_CHILD, self.path],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        summary = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(summary, [False, True, False, True])

        self.restart()
        self.assertIs(normal_config.system_setting.scene_panel_show[0], False)
        self.assertIs(normal_config.system_setting.draw_setting[10], True)

    def test_see_instruct_panel_filter_toggle_and_arts_sync_flush(self) -> None:
        """指令大类过滤在非H与H模式下的切换及技艺类联动立即写盘并跨重启保留。"""
        panel = see_instruct_panel.SeeInstructPanel(100)
        arts_non_h = constant.InstructType.ARTS
        arts_h = constant.SexInstructSubType.ARTS
        other_h = next(
            key
            for key in normal_config.system_setting.instruct_sex_type_filter
            if key != arts_h
        )
        before_arts = normal_config.system_setting.instruct_type_filter[
            arts_non_h
        ]
        before_other_h = normal_config.system_setting.instruct_sex_type_filter[
            other_h
        ]

        with mock.patch.object(
            handle_premise, "handle_now_show_h_instruct", return_value=False
        ):
            panel.change_filter(arts_non_h)
        self.assertTrue(os.path.exists(self.path))
        self.restart()
        self.assertEqual(
            (
                normal_config.system_setting.instruct_type_filter[arts_non_h],
                normal_config.system_setting.instruct_sex_type_filter[arts_h],
            ),
            (not before_arts, not before_arts),
        )

        with mock.patch.object(
            handle_premise, "handle_now_show_h_instruct", return_value=True
        ):
            panel.change_filter(arts_h)
            panel.change_filter(other_h)
        self.restart()
        self.assertEqual(
            (
                normal_config.system_setting.instruct_type_filter[arts_non_h],
                normal_config.system_setting.instruct_sex_type_filter[arts_h],
                normal_config.system_setting.instruct_sex_type_filter[other_h],
            ),
            (before_arts, before_arts, not before_other_h),
        )

    def test_instruct_filter_button_flushes_immediately(self) -> None:
        """单条指令过滤按钮切换后立即写盘并跨重启保留。"""
        instruct_id = next(iter(constant.handle_instruct_name_data))
        button = instruct_filter_panel.HandleFilterButtonList(
            instruct_id, 20, True, False, 0
        )
        before = normal_config.system_setting.instruct_index_filter[instruct_id]
        button.chose_button()
        self.assertTrue(os.path.exists(self.path))
        self.assertEqual(
            self.on_disk()["instruct_index_filter"][instruct_id], not before
        )
        self.restart()
        self.assertEqual(
            normal_config.system_setting.instruct_index_filter[instruct_id],
            not before,
        )

    def test_make_food_mode_and_confirmed_count_flush_before_chosen(
        self,
    ) -> None:
        """做饭烹饪模式切换及确认份数（即使抛出 player_pick.Chosen）立即写盘并跨重启保留。"""
        ca.ability(0)[43] = 5
        panel = make_food_panel.Make_food_Panel(100)
        panel.change_cook_mode(1)
        self.assertEqual(self.on_disk()["makefood_cook_mode"]["0"], 1)
        self.restart()
        self.assertEqual(normal_config.system_setting.makefood_cook_mode[0], 1)

        recipe_id = min(
            cid
            for cid, recipe in game_config.config_recipes.items()
            if recipe.type == 0
        )
        button = make_food_confirm_panel.SeeFoodListByFoodNameDraw(
            (str(recipe_id), "", 0, 0, 0), 100, True, True, 0
        )
        with (
            mock.patch.object(draw.NormalDraw, "draw"),
            mock.patch.object(draw.CenterButton, "draw"),
            mock.patch.object(
                flow_handle,
                "askfor_all",
                side_effect=["增加", "增加", "确认"],
            ),
            self.assertRaises(player_pick.Chosen),
        ):
            button.make_food_for_sure()

        self.assertEqual(self.on_disk()["makefood_make_count"]["0"], 3)
        self.restart()
        self.assertEqual(normal_config.system_setting.makefood_make_count[0], 3)

    def test_prts_choose_version_flushes_immediately(self) -> None:
        """PRTS 切换模板角色口上版本后立即写盘并跨重启保留。"""
        with npc_templates.only(npc_templates.template()):
            self.restart()
            adv_id = next(iter(character_config.character_tem_list))
            prts_service.choose_version(adv_id, 2)
            self.assertTrue(os.path.exists(self.path))
            self.assertEqual(
                self.on_disk()["character_text_version"][str(adv_id)], 2
            )
            self.restart()
            self.assertEqual(
                normal_config.system_setting.character_text_version[adv_id], 2
            )

    def test_medical_next_hint_flushes_only_on_actual_switch(self) -> None:
        """诊疗提示在只读查询或等级不足时不写盘，成功切换后立即写盘并跨重启保留。"""
        with working.based_on(core.state()):
            player = identity.get(0)
            abilities.ability(0)[medical_constant.MEDICAL_ABILITY_ID] = 0
            normal_config.system_setting.base_setting[
                medical_diagnose_service.HINT_SETTING_ID
            ] = 0
            medical_diagnose_service.hint_context(player)
            self.assertIsNotNone(medical_diagnose_service.next_hint(player))
            self.assertFalse(os.path.exists(self.path))

            abilities.ability(0)[medical_constant.MEDICAL_ABILITY_ID] = 2
            self.assertIsNone(medical_diagnose_service.next_hint(player))
        self.assertTrue(os.path.exists(self.path))
        self.assertEqual(
            self.on_disk()["base_setting"][
                str(medical_diagnose_service.HINT_SETTING_ID)
            ],
            1,
        )
        self.restart()
        self.assertEqual(
            normal_config.system_setting.base_setting[
                medical_diagnose_service.HINT_SETTING_ID
            ],
            1,
        )

    def test_ephemeral_panel_filters_do_not_write_settings_file(self) -> None:
        """修改做饭与怀孕总览的临时筛选条件不会创建或写入 settings.json。"""
        food_panel = make_food_panel.Make_food_Panel(100)
        food_panel.toggle_filter_type(0)
        food_panel.set_filter_difficulty(1)
        food_panel.set_filter_time(2)
        preg_panel = pregnancy_panel.Pregnancy_Overview_Panel(100)
        preg_panel.change_filter_type(2)
        self.assertEqual(view.makefood_filter_type, [0])
        self.assertEqual(view.makefood_filter_difficulty, 1)
        self.assertEqual(view.makefood_filter_time, 2)
        self.assertEqual(view.pregnancy_panel_filter_type, 2)
        self.assertFalse(os.path.exists(self.path))
