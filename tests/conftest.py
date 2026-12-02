# -*- coding: UTF-8 -*-
"""
pytest 的公共设置：固定字符串哈希的随机化，开跑前构建一次 data/ 生成物
========================================================================
PYTHONHASHSEED 只能在解释器启动前设定，它决定字符串集合的遍历顺序。
没有设成 tests.world.SEED 时，这里用同样的命令行重新执行一次 pytest，让每次运行的哈希顺序相同。
要载入世界的运行由主进程起一个子进程构建 data/ 生成物并备好地图预处理文件，再设上 tests.data_build.BUILT_ENV。
测试进程（含 pytest-xdist 的工作进程）与它们起的子进程继承这个变量，载入世界时不再原地改写这些文件。
"""

import os
import subprocess
import sys
from typing import TYPE_CHECKING

from tests.data_build import BUILT_ENV
from tests.world import ROOT, SEED

if TYPE_CHECKING:
    import pytest


def pytest_configure(config: "pytest.Config") -> None:
    """
    PYTHONHASHSEED 不是固定值时，带上它重新执行同一条命令，并以子进程的退出码结束；是固定值时构建 data/ 生成物
    Keyword arguments:
    config -- pytest 配置对象
    Return arguments:
    无
    功能描述:
        先暂停 pytest 的输出捕获，新进程才写到真正的终端；Windows 没有真正的 exec，就起子进程并等它结束。
    """
    if os.environ.get("PYTHONHASHSEED") == str(SEED):
        _prepare_data(config)
        return
    capture = config.pluginmanager.getplugin("capturemanager")
    if capture is not None:
        capture.suspend_global_capture(in_=True)
    sys.stdout.flush()
    sys.stderr.flush()
    env = dict(os.environ, PYTHONHASHSEED=str(SEED))
    argv = [sys.executable, *sys.orig_argv[1:]]
    if os.name == "nt":
        os._exit(subprocess.call(argv, env=env))
    os.execve(sys.executable, argv, env)


def _prepare_data(config: "pytest.Config") -> None:
    """
    在子进程里跑 tests.data_build.prepare，成功后设上 BUILT_ENV。
    已设了这个变量（上层进程已构建）、本进程是 pytest-xdist 的工作进程或只跑静态层时什么也不做。
    构建失败时抛 subprocess.CalledProcessError，构建的报错已写到标准错误
    Keyword arguments:
    config -- pytest 配置对象
    Return arguments:
    无
    """
    if os.environ.get(BUILT_ENV) or os.environ.get("PYTEST_XDIST_WORKER"):
        return
    static = os.path.join(ROOT, "tests", "static")
    here = config.invocation_params.dir
    paths = [
        os.path.abspath(os.path.join(here, str(arg).split("::")[0]))
        for arg in config.args
    ]
    if all(os.path.commonpath([static, path]) == static for path in paths):
        return
    code = "from tests import data_build; data_build.prepare()"
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        check=True,
    )
    os.environ[BUILT_ENV] = "1"
