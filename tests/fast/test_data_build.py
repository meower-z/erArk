# -*- coding: UTF-8 -*-
"""
测试运行前备好的地图预处理文件
==============================
预处理文件不存在时，tests.data_build.prepare 由 data/map 重建它们，地图字符画里 <emoji> 标签的样式同游戏启动时一样保留。
"""

import os
import pickle
import subprocess
import sys
import tempfile

from tests.data_build import BUILT_ENV
from tests.fast.base import FastTestCase
from tests.world import ROOT

PREPARE = """
import os, sys
from Script.Config import map_config
out = sys.argv[1]
map_config.all_scene_data_path = os.path.join(out, "SceneData")
map_config.all_map_data_path = os.path.join(out, "MapData")
map_config.all_place_data_path = os.path.join(out, "PlaceData")
from tests import data_build
data_build.prepare()
"""
""" 子进程脚本：把三个预处理文件的路径换到 argv[1] 指定的空目录，再跑 prepare """


class PrepareMapStylesTest(FastTestCase):
    """冷缓存上 prepare 写出的地图数据"""

    def test_cold_prepare_keeps_emoji_style(self) -> None:
        """预处理文件不存在时 prepare 重建它们，大浴场地图里含🚿 的字符段样式都为 emoji"""
        out = self.enterContext(tempfile.TemporaryDirectory())
        result = subprocess.run(
            [sys.executable, "-c", PREPARE, out],
            cwd=ROOT,
            env={**os.environ, BUILT_ENV: "1"},
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        with open(os.path.join(out, "MapData"), "rb") as map_file:
            bath = pickle.load(map_file)["大浴场"]
        styles = [
            segment.style
            for line in bath.map_draw.draw_text
            for segment in line.draw_list
            if "🚿" in segment.text
        ]
        self.assertTrue(styles)
        self.assertEqual(set(styles), {"emoji"})
