# -*- coding: UTF-8 -*-
"""
做饭与怀孕总览面板排序偏好持久化测试
====================================
验证做饭排序与怀孕总览排序写入 settings.json 并在模拟重启后保留，
筛选条件保持临时不落盘，以及损坏/越界/布尔值的安全兜底与恢复。
"""

import json
import os
import tempfile
from unittest import mock

from Script.Config import normal_config
from Script.Core import game_type
from Script.Modules.gameplay_resolution import make_food_service as food_service
from Script.Modules.save_load import settings
from Script.UI.Moudle import draw, view
from Script.UI.Panel import make_food_panel, pregnancy_panel
from tests.fast.base import FastTestCase


class PanelSortPreferencesTest(FastTestCase):
    """做饭与怀孕总览面板排序偏好的持久化与边界兜底测试。"""

    def setUp(self) -> None:
        """为本用例准备独立临时 settings.json 并重新安装全局设置。"""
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
        """模拟进程重启：清空内存中的全局设置与临时筛选后重新 install。"""
        settings._live = None
        settings._saved = None
        settings._owned_preferences = set()
        normal_config.system_setting = game_type.System_Setting()
        view.makefood_filter_type = []
        view.makefood_filter_difficulty = -1
        view.makefood_filter_time = -1
        view.pregnancy_panel_filter_type = 0
        settings.install()

    def on_disk(self) -> dict[str, object]:
        """读取临时 settings.json 并返回解析后的字典。"""
        with open(self.path, encoding="utf-8") as setting_file:
            return json.load(setting_file)

    def test_make_food_sort_persists_and_resets_while_filters_stay_ephemeral(
        self,
    ) -> None:
        """做饭排序与重置立即写盘并跨重启保留，筛选条件保持临时不写入文件。"""
        panel = make_food_panel.Make_food_Panel(100)
        panel.toggle_filter_type(1)
        panel.set_filter_difficulty(2)
        panel.set_filter_time(1)
        self.assertFalse(os.path.exists(self.path))

        panel.set_sort_type(2)
        panel.set_sort_order(1)
        data = self.on_disk()
        self.assertEqual(
            (data["makefood_sort_type"], data["makefood_sort_order"]), (2, 1)
        )
        for ephemeral in (
            "makefood_filter_type",
            "makefood_filter_difficulty",
            "makefood_filter_time",
        ):
            self.assertNotIn(ephemeral, data)

        self.restart()
        self.assertEqual(
            (food_service.sort_type(), food_service.sort_order()), (2, 1)
        )
        self.assertEqual(
            (
                view.makefood_filter_type,
                view.makefood_filter_difficulty,
                view.makefood_filter_time,
            ),
            ([], -1, -1),
        )

        panel.clear_filter_and_sort()
        data = self.on_disk()
        self.assertEqual(
            (data["makefood_sort_type"], data["makefood_sort_order"]), (0, 0)
        )
        self.restart()
        self.assertEqual(
            (food_service.sort_type(), food_service.sort_order()), (0, 0)
        )

    def test_pregnancy_sort_persists_while_filter_stays_ephemeral(self) -> None:
        """怀孕总览排序切换立即写盘并跨重启保留，阶段筛选不落盘。"""
        panel = pregnancy_panel.Pregnancy_Overview_Panel(100)
        panel.change_filter_type(2)
        self.assertFalse(os.path.exists(self.path))

        panel.change_sort_type()
        data = self.on_disk()
        self.assertEqual(data["pregnancy_panel_sort_type"], 1)
        self.assertNotIn("pregnancy_panel_filter_type", data)

        self.restart()
        self.assertEqual(
            normal_config.system_setting.pregnancy_panel_sort_type, 1
        )
        self.assertEqual(view.pregnancy_panel_filter_type, 0)

        panel.change_sort_type()
        self.assertEqual(self.on_disk()["pregnancy_panel_sort_type"], 0)

    def test_corrupt_sort_values_fallback_and_recover(self) -> None:
        """settings.json 中的越界、非整数或布尔排序值回退为 0 且不崩溃，切换后正常恢复。"""
        bad_values: tuple[object, ...] = (99, -1, "bad", True, False, None)
        for bad in bad_values:
            with self.subTest(bad=bad):
                with open(self.path, "w", encoding="utf-8") as setting_file:
                    json.dump(
                        {
                            "makefood_sort_type": bad,
                            "makefood_sort_order": bad,
                            "pregnancy_panel_sort_type": bad,
                        },
                        setting_file,
                    )
                self.restart()
                self.assertEqual(
                    (food_service.sort_type(), food_service.sort_order()),
                    (0, 0),
                )
                self.assertEqual(
                    food_service.status_text(make_food_panel.current_filter()),
                    ("筛选：无", "排序：无"),
                )
                food_panel = make_food_panel.Make_food_Panel(100)
                preg_panel = pregnancy_panel.Pregnancy_Overview_Panel(100)
                with (
                    mock.patch.object(draw.NormalDraw, "draw"),
                    mock.patch.object(draw.CenterButton, "draw"),
                    mock.patch.object(draw.LeftButton, "draw"),
                ):
                    food_panel.draw_list_options([])
                    preg_panel.draw_overview_page()
                preg_panel.change_sort_type()
                self.assertEqual(
                    normal_config.system_setting.pregnancy_panel_sort_type, 1
                )
                self.assertEqual(self.on_disk()["pregnancy_panel_sort_type"], 1)

    def test_invalid_mutators_and_bool_cook_mode_reset_to_zero(self) -> None:
        """写入非法做饭排序值时归零写盘，布尔烹饪模式校验后归零。"""
        food_service.set_sort_type(2)
        food_service.set_sort_order(1)
        food_service.set_sort_type(True)
        food_service.set_sort_order(9)
        self.assertEqual(
            (food_service.sort_type(), food_service.sort_order()), (0, 0)
        )
        data = self.on_disk()
        self.assertEqual(
            (data["makefood_sort_type"], data["makefood_sort_order"]), (0, 0)
        )
        normal_config.system_setting.makefood_cook_mode[0] = True
        food_service.check_cook_mode(0)
        self.assertIs(type(food_service.cook_mode(0)), int)
        self.assertEqual(food_service.cook_mode(0), 0)
