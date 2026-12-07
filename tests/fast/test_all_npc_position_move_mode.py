# -*- coding: UTF-8 -*-
"""
干员位置面板召集/移动方式全局持久化
===================================
- 在干员位置面板切换召集/移动方式后，立即写入全局设置 settings.json，模拟重开游戏后重新打开面板仍保留该选择。
- 仅在 debug 模式可用的选项 3 在非 debug 存档打开面板时回退为 0（不向非 debug 存档泄露 debug 跟随），在 debug 存档中照常保留 3。
- settings.json 中出现越界或错误类型的移动方式值时，打开面板安全回退为 0。
"""

import json
import os
import tempfile
from typing import Any
from unittest import mock

from Script.Config import normal_config
from Script.Core import flow_handle, game_type
from Script.Modules.domains import modes
from Script.Modules.save_load import settings
from Script.UI.Moudle import view
from Script.UI.Panel import all_npc_position_panel
from tests import kernel_data, npc_templates
from tests.fast.base import FastTestCase

START = ["宿舍", "1区", "101"]
""" 博士所在位置 """
OFFICE = ["中枢", "博士办公室"]
""" 干员所在位置 """


class AllNpcPositionMoveModeTest(FastTestCase):
    """干员位置面板召集/移动方式读写、落盘与边界回退"""

    def setUp(self) -> None:
        """建最小场景与干员，并把全局设置文件指向临时目录"""
        self.enterContext(npc_templates.only(npc_templates.template()))
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.settings_path = os.path.join(folder, "settings.json")
        self.enterContext(
            mock.patch.object(settings, "path", self.settings_path)
        )
        self.enterContext(mock.patch.object(settings, "_live", None))
        self.enterContext(mock.patch.object(settings, "_saved", None))
        self.enterContext(
            mock.patch.object(settings, "_owned_preferences", set())
        )
        settings.install()
        self.world.scene(OFFICE)
        self.world.chara(0, "博士", position=START)
        self.world.chara(1, "干员1", position=OFFICE)

    def _fresh_process(self) -> None:
        """模拟重启游戏进程并重新装入 settings.json"""
        settings._live = None
        settings._saved = None
        settings._owned_preferences = set()
        normal_config.system_setting = game_type.System_Setting()
        settings.install()

    def _open_and_leave(self) -> all_npc_position_panel.All_Npc_Position_Panel:
        """打开干员位置面板并直接点击返回，返回面板对象以检查读取后的模式与子项"""
        panel_obj = all_npc_position_panel.All_Npc_Position_Panel(80)

        def pick_back(return_list: list[str]) -> str:
            return return_list[-1]

        with mock.patch.object(
            flow_handle, "askfor_all", side_effect=pick_back
        ):
            panel_obj.draw()
        return panel_obj

    def test_move_type_persists_across_restart_and_absent_from_view(
        self,
    ) -> None:
        """切换移动方式立即落盘到 settings.json，重启后再打开面板仍保持所选模式，且 view 不再持有该字段"""
        self.assertFalse(hasattr(view, "all_npc_position_panel_move_type"))
        panel_obj = all_npc_position_panel.All_Npc_Position_Panel(80)
        panel_obj.move_type_change(2)
        self.assertEqual(
            normal_config.system_setting.all_npc_position_panel_move_type, 2
        )
        with open(self.settings_path, encoding="utf-8") as setting_file:
            on_disk = json.load(setting_file)
        self.assertEqual(on_disk["all_npc_position_panel_move_type"], 2)

        self._fresh_process()
        reopened = self._open_and_leave()
        self.assertEqual(reopened.move_type, 2)
        self.assertEqual(reopened.handle_panel.text_list, [[1, 2]])

    def test_debug_mode_3_clamped_outside_debug_and_kept_in_debug(self) -> None:
        """选项 3 在 debug 模式下生效并持久化，在非 debug 存档中打开面板时安全回退为 0"""
        kernel_data.written(modes.set_debug, True)
        panel_obj = all_npc_position_panel.All_Npc_Position_Panel(80)
        panel_obj.move_type_change(3)
        self._fresh_process()
        reopened_debug = self._open_and_leave()
        self.assertEqual(reopened_debug.move_type, 3)
        self.assertEqual(reopened_debug.handle_panel.text_list, [[1, 3]])

        kernel_data.written(modes.set_debug, False)
        reopened_normal = self._open_and_leave()
        self.assertEqual(reopened_normal.move_type, 0)
        self.assertEqual(reopened_normal.handle_panel.text_list, [[1, 0]])
        self.assertEqual(
            normal_config.system_setting.all_npc_position_panel_move_type, 3
        )

    def test_invalid_persisted_values_fall_back_to_zero(self) -> None:
        """settings.json 写入越界整数、布尔或字符串时，打开面板回退为 0"""
        bad_values: list[Any] = [99, -1, True, False, "2", None, 1.5]
        for raw in bad_values:
            with self.subTest(raw=raw):
                with open(
                    self.settings_path, "w", encoding="utf-8"
                ) as setting_file:
                    json.dump(
                        {"all_npc_position_panel_move_type": raw}, setting_file
                    )
                self._fresh_process()
                reopened = self._open_and_leave()
                self.assertEqual(reopened.move_type, 0)
                self.assertEqual(reopened.handle_panel.text_list, [[1, 0]])
