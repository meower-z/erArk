# -*- coding: UTF-8 -*-
"""
全局设置没变时不重写 settings.json
==================================
save 只在文件路径或设置内容变了时写文件，写出的文本格式不变。
- 设置没变时，save 不碰文件；设置变了时，写出带缩进、键排序的 JSON。
- 换了文件路径时，即使设置没变，save 也把设置写到新路径。
- 原地改设置里的字典与列表，save 照样写出改动，改回原值也写出。
- 1 与 True 比较相等但写进 JSON 不同，save 照样写出。
"""

import json
import os
import tempfile
from typing import Any
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Modules.save_load import settings
from tests.fast.base import FastTestCase


class SettingsSaveSkip(FastTestCase):
    """每个测试用临时目录里的 settings.json，全局设置对象重新建"""

    def setUp(self) -> None:
        """复原小世界，换上临时目录，清掉 settings 模块的装入状态后装一次"""
        super().setUp()
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = os.path.join(self.folder, "settings.json")
        self.enterContext(mock.patch.object(settings, "path", self.path))
        self.enterContext(mock.patch.object(settings, "_live", None))
        self.enterContext(mock.patch.object(settings, "_saved", None))
        self.enterContext(mock.patch.object(settings, "_has_ai", False))
        self.enterContext(
            mock.patch.object(settings, "_owned_preferences", set())
        )
        settings.install()
        self.setting = normal_config.system_setting

    def read(self, path: str | None = None) -> str:
        """
        读出 settings.json 的文本
        Keyword arguments:
        path -- 文件路径，不给时为本测试的 settings.json
        Return arguments:
        str -- 文件文本
        """
        with open(path or self.path, encoding="utf-8") as setting_file:
            return setting_file.read()

    def on_disk(self) -> dict[str, Any]:
        """
        读出 settings.json 的内容
        Return arguments:
        dict -- JSON 解析后的字典
        """
        return json.loads(self.read())

    def test_unchanged_save_leaves_file(self) -> None:
        """装好后没改设置时不写文件；写过一次后没再改，save 不碰文件"""
        settings.save()
        self.assertFalse(os.path.exists(self.path))
        draw_id = min(game_config.config_draw_setting)
        self.setting.draw_setting[draw_id] += 1
        settings.save()
        with open(self.path, "w", encoding="utf-8") as setting_file:
            setting_file.write("marker")
        settings.save()
        self.assertEqual(self.read(), "marker")

    def test_changed_save_writes_indented_json(self) -> None:
        """改了设置，save 写出改动，文本是带一格缩进、键排序、不转义非 ASCII 的 JSON"""
        draw_id = min(game_config.config_draw_setting)
        changed = self.setting.draw_setting[draw_id] + 1
        self.setting.draw_setting[draw_id] = changed
        settings.save()
        text = self.read()
        data = json.loads(text)
        self.assertEqual(data["draw_setting"][str(draw_id)], changed)
        self.assertEqual(
            text,
            json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True),
        )

    def test_new_path_gets_written(self) -> None:
        """写到一个路径后换了路径，设置没变，save 也在新路径写出同样的文本"""
        draw_id = min(game_config.config_draw_setting)
        self.setting.draw_setting[draw_id] += 1
        settings.save()
        other = os.path.join(self.folder, "other.json")
        with mock.patch.object(settings, "path", other):
            settings.save()
        self.assertEqual(self.read(other), self.read())

    def test_in_place_edits_are_written(self) -> None:
        """原地改字典与列表里的值后 save 写出改动；改回原值后 save 也写出原值"""
        draw_id = min(game_config.config_draw_setting)
        draw = self.setting.draw_setting[draw_id]
        shown = self.setting.scene_panel_show[0]
        self.setting.draw_setting[draw_id] = draw + 1
        self.setting.scene_panel_show[0] = not shown
        settings.save()
        data = self.on_disk()
        self.assertEqual(
            (data["draw_setting"][str(draw_id)], data["scene_panel_show"][0]),
            (draw + 1, not shown),
        )
        self.setting.draw_setting[draw_id] = draw
        self.setting.scene_panel_show[0] = shown
        settings.save()
        data = self.on_disk()
        self.assertEqual(
            (data["draw_setting"][str(draw_id)], data["scene_panel_show"][0]),
            (draw, shown),
        )

    def test_equal_values_with_other_json_are_written(self) -> None:
        """绘制设定从 1 改成 True：两者比较相等，写进 JSON 却不同，save 写出 true"""
        draw_id = min(game_config.config_draw_setting)
        self.setting.draw_setting[draw_id] = 1
        settings.save()
        self.setting.draw_setting[draw_id] = True
        settings.save()
        self.assertIs(self.on_disk()["draw_setting"][str(draw_id)], True)
