"""
只载入部分配置表
================
game_config.init(tables) 只运行点名的载入函数，不读近 200 MB 的口上与事件 json；
map_config.init_map_data(edges=False) 不读寻路路径 ScenePath，第一次取寻路路径时才读。
"""

import json
import os
import tempfile
from typing import cast
from unittest import mock

from Script.Config import game_config, map_config
from Script.Core import constant
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

NARROW_RUN = """
import time
from Script.Config import normal_config
normal_config.init_normal_config()
from Script.Config import game_config
started = time.perf_counter()
game_config.init(
    [game_config.load_medical_complication, game_config.load_medical_body_system]
)
payload["seconds"] = time.perf_counter() - started
payload["filled"] = [
    name
    for name in (
        "config_medical_body_system",
        "config_medical_complication",
        "config_talent",
        "config_talk",
        "config_talk_common_data",
        "config_event",
        "character_talk_data",
        "talk_common_data",
        "character_event_data",
    )
    if getattr(game_config, name)
]
"""
""" 子进程：倒序点名两张有依赖的医疗表，记下 init 的秒数，以及点名的、没点名的与口上事件的表里哪些非空 """


def write_edges(path: str, edges: dict[str, dict[str, list]]) -> None:
    """
    把寻路路径写成 json 文件
    Keyword arguments:
    path -- 文件路径
    edges -- 寻路路径
    Return arguments:
    无
    """
    with open(path, "w", encoding="utf-8") as edge_file:
        json.dump(edges, edge_file, ensure_ascii=False)


class NarrowConfigLoadTest(FastTestCase):
    """只载入点名的配置表，以及寻路路径的延后读入"""

    def test_named_tables_load_in_order_without_talk(self) -> None:
        """倒序点名的两张医疗表按 LOADERS 的顺序载入，其他表与口上、事件 json 都空着，init 不到 0.5 秒"""
        run = run_ui_free(NARROW_RUN)
        self.assertEqual(
            run.payload["filled"],
            ["config_medical_body_system", "config_medical_complication"],
        )
        self.assertLess(cast(float, run.payload["seconds"]), 0.5)

    def test_function_outside_loaders_is_refused(self) -> None:
        """点名 LOADERS 以外的函数时 init 报 ValueError"""
        with self.assertRaises(ValueError):
            game_config.init([game_config.load_data_json])

    def test_edges_load_at_init_or_on_first_access(self) -> None:
        """
        默认的 init_map_data 当场读 ScenePath；edges=False 时第一次取寻路路径才读，之后不再读。
        ScenePath 换成临时文件，每步之后改写它，看取到的是哪一次写的内容
        """
        for edges, expected in ((True, "初始"), (False, "改写1")):
            with (
                self.subTest(edges=edges),
                tempfile.TemporaryDirectory() as folder,
                mock.patch.object(
                    map_config,
                    "scene_path_edge_path",
                    os.path.join(folder, "ScenePath"),
                ),
                mock.patch.object(
                    map_config, "_scene_path_edge", map_config.scene_path_edge()
                ),
                mock.patch.multiple(
                    constant,
                    scene_data=constant.scene_data,
                    map_data=constant.map_data,
                    place_data=constant.place_data,
                ),
            ):
                write_edges(map_config.scene_path_edge_path, {"初始": {}})
                map_config.init_map_data(edges=edges)
                write_edges(map_config.scene_path_edge_path, {"改写1": {}})
                first = map_config.scene_path_edge()
                write_edges(map_config.scene_path_edge_path, {"改写2": {}})
                self.assertEqual(
                    (first, map_config.scene_path_edge()),
                    ({expected: {}}, {expected: {}}),
                )
