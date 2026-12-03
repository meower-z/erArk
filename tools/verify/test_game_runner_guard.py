#!/usr/bin/env python3
# -*- coding: UTF-8 -*-
"""
game_runner_guard.py 单元测试：在子进程中先移除启动时已安装的
GameRunnerGuard（venv 副本），再通过 runpy 加载仓库内的守卫，
确保仅测试当前仓库副本；验证未设 USE_GAME_RUNNER 时对六种导入写法
（四个受保护模块名、_bootstrap 及 tests.education._bootstrap）
与各类世界加载的拦截行为，除世界加载测试外不启动游戏

用法（在仓库根目录运行）：
    python3 -m unittest tools.verify.test_game_runner_guard
"""

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
"""仓库根目录路径。"""
GUARD = ROOT / "tools" / "verify" / "game_runner_guard.py"
"""仓库内 game_runner_guard.py 守卫文件路径。"""


def guarded_child(
    code: str, runner: bool = False
) -> subprocess.CompletedProcess:
    """
    在子 Python 进程中先移除启动时已安装的 GameRunnerGuard（venv 副本），
    再加载仓库内守卫文件以仅测试该副本，并按 runner 控制 USE_GAME_RUNNER
    参数：
        code (str): 在子进程中执行的 Python 代码
        runner (bool): 为 True 时设置 USE_GAME_RUNNER=1，否则移除该变量
    返回：
        subprocess.CompletedProcess: 子进程结束后的结果对象
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "USE_GAME_RUNNER"
    }
    if runner:
        env["USE_GAME_RUNNER"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys\n"
            "sys.meta_path[:] = [f for f in sys.meta_path"
            " if type(f).__name__ != 'GameRunnerGuard']\n"
            f"runpy.run_path({str(GUARD)!r})\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n{code}",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=300,
    )


class GameRunnerGuardReach(unittest.TestCase):
    """通过子进程验证守卫对各受保护模块、启动器标记及各类世界加载的处理"""

    def assert_blocked(
        self, child: subprocess.CompletedProcess, name: str
    ) -> None:
        """
        断言子进程以退出码 3 结束且 stderr 含指定模块的拦截提示
        参数：
            child (subprocess.CompletedProcess): 已结束的子进程结果
            name (str): 预期被拦截的模块全名
        返回：None
        """
        self.assertEqual(child.returncode, 3, child.stderr)
        self.assertIn(f"Blocked: importing {name} without", child.stderr)

    def test_every_guarded_import_exits_3(self) -> None:
        """
        断言未设启动器标记时，导入六种受保护写法（四个受保护模块名、
        _bootstrap 及 tests.education._bootstrap）均以退出码 3 被拦下。
        """
        cases = {
            "Script.Frontend.Tk.image_cache": "import Script.Frontend.Tk.image_cache",
            "Script.Core.era_image": "import Script.Core.era_image",
            "Script.Core.game_init": "import Script.Core.game_init",
            "Script.UI.Flow": "from Script.UI.Flow import title_flow",
            "_bootstrap": "sys.path.insert(0, 'tests/education')\nimport _bootstrap",
            "tests.education._bootstrap": "import tests.education._bootstrap",
        }
        for name, code in cases.items():
            with self.subTest(name):
                self.assert_blocked(guarded_child(code), name)

    def test_only_the_checkout_guard_is_installed(self) -> None:
        """
        断言子进程仅安装了一个 GameRunnerGuard，
        即从仓库内守卫文件加载的实例（模块名为 <run_path>）。
        """
        child = guarded_child(
            "print([type(f).__module__ for f in sys.meta_path"
            " if type(f).__name__ == 'GameRunnerGuard'])"
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout.split(), ["['<run_path>']"])

    def test_other_bootstrap_modules_import(self) -> None:
        """
        断言启用守卫时，
        其他目录下名为 _bootstrap 的模块可正常导入并执行。
        """
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        folder = pathlib.Path(tmpdir.name)
        (folder / "_bootstrap.py").write_text(
            "NAME = 'other'\n", encoding="utf-8"
        )
        child = guarded_child(
            f"sys.path.insert(0, {str(folder)!r})\n"
            "import _bootstrap\nprint(_bootstrap.NAME)"
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout.split(), ["other"])

    def test_launcher_marker_lets_imports_through(self) -> None:
        """
        断言设置 USE_GAME_RUNNER=1 后，
        导入旧图片模块名仅报 ModuleNotFoundError 而不触发守卫拦截提示。
        """
        child = guarded_child("import Script.Core.era_image", runner=True)
        self.assertEqual(child.returncode, 1, child.stderr)
        self.assertIn("ModuleNotFoundError", child.stderr)
        self.assertNotIn("Blocked", child.stderr)

    def test_full_world_is_blocked(self) -> None:
        """
        断言无启动器标记时，
        FullWorld.load() 会在 Script.UI.Flow 处以退出码 3 被拦下。
        """
        child = guarded_child(
            "from tests.world import FullWorld\nFullWorld.load()"
        )
        self.assert_blocked(child, "Script.UI.Flow")

    def test_minimal_world_loads(self) -> None:
        """
        断言无启动器标记时，全量配置、不导入界面流程的 MinimalWorld.load()
        可完整载入口上与角色模板并正常退出。
        """
        child = guarded_child(
            "from tests.world import MinimalWorld\n"
            "MinimalWorld.load()\n"
            "from Script.Config import character_config, game_config\n"
            "assert len(game_config.config_talk) > 0\n"
            "assert len(character_config.character_tem_list) > 0\n"
            "assert 'Script.UI.Flow' not in sys.modules\n"
            "print('loaded', MinimalWorld.__name__)"
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn("loaded MinimalWorld", child.stdout)

    def test_fast_world_loads(self) -> None:
        """
        断言无启动器标记时，快速层导入 tests.fast 载入 FastWorld 可正常退出，
        不会触发游戏启动器守卫拦截。
        """
        child = guarded_child(
            "import tests.fast\n"
            "print('loaded', type(tests.fast.WORLD).__name__)"
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn("loaded FastWorld", child.stdout)


if __name__ == "__main__":
    unittest.main()
