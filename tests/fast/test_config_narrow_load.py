"""
只载入部分配置表
================
game_config.init(tables) 只运行点名的载入函数，不读近 200 MB 的口上与事件 json。
"""

from typing import cast

from Script.Config import game_config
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


class NarrowConfigLoadTest(FastTestCase):
    """只载入点名的配置表"""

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
