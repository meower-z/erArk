# -*- coding: UTF-8 -*-
"""
测试运行前的 data/ 生成物
=========================
tests/conftest.py 在 pytest 主进程里起子进程跑 prepare，成功后设上 BUILT_ENV。
测试进程与它们起的子进程继承这个变量，tests.world 载入世界时就不再原地改写生成物。
"""

import contextlib
import importlib
import io
import os

BUILT_ENV = "ERARK_TEST_DATA_BUILT"
""" 环境变量名：pytest 主进程构建好 data/ 生成物后设为 1 """


def prepare() -> None:
    """
    增量构建 data/ 生成物，再按 config.ini 的语言备好地图预处理文件。须在仓库根目录运行
    Keyword arguments:
    无
    Return arguments:
    无
    功能描述:
        解析地图字符画前先载入字体配置：<emoji> 等样式标签只有在字体配置里才认作样式，否则按标准样式写进预处理文件。
    """
    from tests import world

    build()
    world._fresh_config()
    from Script.Config import game_config, map_config

    game_config.init([game_config.load_font_data])
    map_config.init_map_data()


def build() -> None:
    """
    增量构建 data/ 生成物，构建的打印被收起；设了 BUILT_ENV 时生成物已构建好，什么也不做。须在仓库根目录运行
    Keyword arguments:
    无
    Return arguments:
    无
    """
    if not os.environ.get(BUILT_ENV):
        with contextlib.redirect_stdout(io.StringIO()):
            importlib.import_module("auto_build_config")
