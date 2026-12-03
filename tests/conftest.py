# -*- coding: UTF-8 -*-
"""
pytest 的公共设置：固定哈希种子
==============================
PYTHONHASHSEED 只能在解释器启动前设定，未固定时用相同命令行重执行 pytest。
重执行放在 pytest_plugin_registered 中：pytest 自根向叶逐个导入并注册
conftest.py，并在本文件注册时立即调用该钩子，严格早于任何子目录 conftest.py
及其所属包 __init__.py 的导入。
"""

import os
import subprocess
import sys

import pytest

from tests.world import SEED

_hash_seed_verified = False
"""是否已确认当前进程 PYTHONHASHSEED 已固定，避免后续插件注册重复检查。"""


def pytest_plugin_registered(manager: pytest.PytestPluginManager) -> None:
    """
    固定 PYTHONHASHSEED：未固定时停止全局捕获并以相同命令行重执行进程。
    pytest 在本根级 conftest 注册为插件时立即调用本钩子，严格早于子目录
    conftest.py 及其所属包 __init__.py 的导入。
    Keyword arguments:
    manager -- pytest.PytestPluginManager，用于获取输出捕获插件
    Return arguments:
    None -- 种子已固定时直接返回；否则重执行，不返回
    """
    global _hash_seed_verified
    if _hash_seed_verified:
        return
    if os.environ.get("PYTHONHASHSEED") == str(SEED):
        _hash_seed_verified = True
        return
    capture = manager.get_plugin("capturemanager")
    stop = getattr(capture, "stop_global_capturing", None)
    if callable(stop):
        stop()
    sys.stdout.flush()
    sys.stderr.flush()
    env = dict(os.environ, PYTHONHASHSEED=str(SEED))
    argv = [sys.executable, *sys.orig_argv[1:]]
    if os.name == "nt":
        os._exit(subprocess.call(argv, env=env))
    os.execve(sys.executable, argv, env)
