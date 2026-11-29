# -*- coding: UTF-8 -*-
"""
拦下绕开 limited_run.py 的危险游戏进程
=======================================
经 venv 的 game_runner_guard.pth 安装（install_guard.sh）。
未设 limited_run.py 的 USE_GAME_RUNNER=1 时，首次导入 GUARDED 四项
或 tests/education/_bootstrap.py（按源文件匹配两种导入写法），
即打印说明并以退出码 3 退出：
  Script.Frontend.Tk.image_cache -- Tk 显示过的图片常驻内存
  Script.Core.era_image -- 旧名，供共享 venv 的旧分支拦截
  Script.Core.game_init -- 启动 Tk 游戏流程
  Script.UI.Flow -- FullWorld.load() 导入，MinimalWorld 不导入
导入它们的模块同样被拦；其他同名 _bootstrap 与其余模块照常导入。
"""

import os
import sys
import importlib.abc
import importlib.machinery

GUARDED = frozenset(
    {
        "Script.Frontend.Tk.image_cache",
        "Script.Core.era_image",
        "Script.Core.game_init",
        "Script.UI.Flow",
    }
)
""" 需要经 limited_run.py 才能导入的模块 """
BOOTSTRAP = ("tests", "education", "_bootstrap.py")
"""education 引导模块源文件路径的末三级片段。"""
MESSAGE = (
    "Blocked: importing {name} without limited_run.py. This module {why}, so "
    "the process must run under "
    "limited_run.py's memory cap and time limit (the Tk game runs through "
    "tk_game.py, which uses it):\n"
    "  <venv>/bin/python tools/verify/limited_run.py -- <venv>/bin/python -u <script>\n"
    "from the erArk checkout root.\n"
)
WHY = {
    "Script.Frontend.Tk.image_cache": (
        "keeps every image that Tk shows in memory until the process ends"
    ),
    "Script.Core.era_image": (
        "keeps every image that Tk shows in memory until the process ends"
    ),
    "Script.Core.game_init": (
        "configures the port and starts the game thread "
        "(under 2 GB at start, growing as images are shown)"
    ),
    "Script.UI.Flow": (
        "registers the UI flows, which only a fully loaded game imports "
        "(FullWorld in tests/world.py, used by tests/slow: about 1 GB)"
    ),
    "_bootstrap": (
        "is the tests/education bootstrap, which loads the game "
        "(up to about 1.7 GB per script)"
    ),
}
""" 各模块被拦下的原因 """


class GameRunnerGuard(importlib.abc.MetaPathFinder):
    """在导入受保护模块前检查 USE_GAME_RUNNER；本身不负责查找模块"""

    def find_spec(self, fullname, path, target=None):
        """
        先检查启动器标记 USE_GAME_RUNNER=1，已设置则直接放行；
        否则交由 blocked 判定，命中受保护模块时打印说明并结束进程
        参数：
            fullname (str): 模块全名
            path (Sequence[str] | None): 父包搜索路径，传给 blocked 解析源文件
            target: 由导入系统传入，不使用
        返回：
            None: 总是让导入系统继续使用后续查找器
        """
        if os.environ.get("USE_GAME_RUNNER") == "1":
            return None
        reason = blocked(fullname, path)
        if reason is not None:
            sys.stderr.write(MESSAGE.format(name=fullname, why=WHY[reason]))
            sys.stderr.flush()
            os._exit(3)
        return None


def blocked(fullname, path):
    """
    判断模块是否应被守卫拦截并返回 WHY 中的键，否则返回 None：
    fullname 在 GUARDED 中时返回模块全名；末段名为 _bootstrap 且
    PathFinder.find_spec(fullname, path) 解析到的源文件以
    tests/education/_bootstrap.py 结尾时返回 "_bootstrap"
    参数：
        fullname (str): 模块全名
        path (Sequence[str] | None): 导入系统传入的父包搜索路径
    返回：
        str | None: 需拦截时返回 WHY 键名，放行时返回 None
    """
    if fullname in GUARDED:
        return fullname
    if fullname.rpartition(".")[2] != "_bootstrap":
        return None
    spec = importlib.machinery.PathFinder.find_spec(fullname, path)
    origin = spec.origin if spec is not None else None
    if origin and os.path.normpath(origin).split(os.sep)[-3:] == list(
        BOOTSTRAP
    ):
        return "_bootstrap"
    return None


if not any(isinstance(finder, GameRunnerGuard) for finder in sys.meta_path):
    sys.meta_path.insert(0, GameRunnerGuard())
