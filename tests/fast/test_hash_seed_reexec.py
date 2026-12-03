# -*- coding: UTF-8 -*-
"""
根级 conftest 哈希种子重执行时机与入口矩阵的单元测试
====================================================
验证 tests/conftest.py 在 pytest_plugin_registered 阶段固定 PYTHONHASHSEED，
严格早于子层 conftest.py 与包 __init__.py 的导入；覆盖根目录/子目录调用、
全部捕获模式、Windows 分支、入口参数矩阵、混合目录与慢速层单次导入。
"""

from collections.abc import Sequence
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tests.fast.base import FastTestCase
from tests.fast.pytest_workspace import HAS_PYTEST, build_workspace, run_pytest
from tests.world import SEED

SIMPLE_SEED_TEST = (
    "import os, unittest\n"
    "class OnceCase(unittest.TestCase):\n"
    "    def test_ok(self):\n"
    f"        self.assertEqual(os.environ.get('PYTHONHASHSEED'), '{SEED}')\n"
)
"""断言当前进程 PYTHONHASHSEED 已固定为仓库种子的最小测试模块。"""


def log_import_stub(filename: str) -> str:
    """
    生成在模块导入时向工作区根目录日志追加 pid:PYTHONHASHSEED 的桩源码。
    Keyword arguments:
    filename -- str，相对工作区根目录的日志文件名
    Return arguments:
    str -- 写入合成工作区的 Python 源码文本
    """
    return (
        "import os\nfrom pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parents[2]\n"
        f"with (ROOT / {filename!r}).open('a', encoding='utf-8') as f:\n"
        "    f.write(f\"{os.getpid()}:{os.environ.get('PYTHONHASHSEED')}\\n\")\n"
    )


STUB_FAST_CONFTEST = log_import_stub("fast_conftest.log")
"""模拟 tests/fast/conftest.py 导入并记录进程与哈希种子的桩代码。"""


@unittest.skipUnless(HAS_PYTEST, "未安装 pytest")
class HashSeedReexecTest(FastTestCase):
    """验证根级 conftest 重执行时机、捕获模式矩阵、Windows 分支与各启动入口。"""

    def run_reexec(
        self,
        files: dict[str, str],
        args: list[str],
        *,
        from_fast_dir: bool = False,
        base_cmd: Sequence[str] | None = None,
    ) -> tuple[int, str, str, Path]:
        """
        以未设 PYTHONHASHSEED 启动合成工作区 pytest。
        Keyword arguments:
        files -- dict[str, str]，工作区覆盖文件映射
        args -- list[str]，传给 pytest 的参数列表
        from_fast_dir -- bool，True 时在 tests/fast 子目录运行
        base_cmd -- Sequence[str] | None，自定义启动命令前缀
        Return arguments:
        tuple[int, str, str, Path] -- (退出码, stdout, 合并输出, 工作区根目录)
        """
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        build_workspace(root, files)
        cwd = root / "tests" / "fast" if from_fast_dir else root
        res = run_pytest(
            cwd, args, limit="0.5", hash_seed=None, base_cmd=base_cmd
        )
        return res.returncode, res.stdout, f"{res.stdout}\n{res.stderr}", root

    def assert_single_seeded_logs(self, root: Path, *filenames: str) -> None:
        """
        断言每个日志文件仅记录一次导入且 PYTHONHASHSEED 已固定为 SEED。
        Keyword arguments:
        root -- Path，工作区根目录
        filenames -- str，相对 root 的日志文件名序列
        Return arguments:
        None -- 无返回值
        """
        for filename in filenames:
            lines = (root / filename).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1, f"{filename}: {lines}")
            self.assertTrue(
                lines[0].endswith(f":{SEED}"), f"{filename}: {lines}"
            )

    def assert_fast_reexec(
        self,
        args: list[str],
        *,
        extra_files: dict[str, str] | None = None,
        from_fast_dir: bool = False,
        base_cmd: Sequence[str] | None = None,
        expected_summary: str = "1 passed",
    ) -> None:
        """
        在含 tests/fast/conftest.py 桩的工作区运行重执行并断言快速层仅载入一次。
        Keyword arguments:
        args -- list[str]，传给 pytest 的参数列表
        extra_files -- dict[str, str] | None，额外或覆盖文件映射
        from_fast_dir -- bool，True 时在 tests/fast 子目录运行
        base_cmd -- Sequence[str] | None，自定义启动命令前缀
        expected_summary -- str，期望出现在 stdout 的摘要文本
        Return arguments:
        None -- 无返回值
        """
        files = {
            "tests/fast/conftest.py": STUB_FAST_CONFTEST,
            "tests/fast/test_once.py": SIMPLE_SEED_TEST,
            **(extra_files or {}),
        }
        code, stdout, out, root = self.run_reexec(
            files, args, from_fast_dir=from_fast_dir, base_cmd=base_cmd
        )
        self.assertEqual(code, 0, out)
        self.assertIn(expected_summary, stdout)
        self.assert_single_seeded_logs(root, "boot.log", "fast_conftest.log")

    def test_root_invocation_with_hash_seed_unset_loads_once(self) -> None:
        """未设 PYTHONHASHSEED 从根目录运行快速层时，重执行早于子层 conftest 与包初始化。"""
        self.assert_fast_reexec(["-q", "tests/fast/test_once.py"])

    def test_subdir_relative_file_with_hash_seed_unset_loads_once(self) -> None:
        """未设 PYTHONHASHSEED 从 tests/fast 用相对路径运行时返回 0 且快速层仅载入一次。"""
        self.assert_fast_reexec(["-q", "test_once.py"], from_fast_dir=True)

    def test_subdir_bare_collect_with_hash_seed_unset_stays_in_fast(
        self,
    ) -> None:
        """未设 PYTHONHASHSEED 从 tests/fast 裸跑 --collect-only 仅收集快速层且只载入一次。"""
        files = {
            "tests/fast/conftest.py": STUB_FAST_CONFTEST,
            "tests/fast/test_inside.py": SIMPLE_SEED_TEST,
            "tests/other/test_outside.py": SIMPLE_SEED_TEST,
        }
        code, _, out, root = self.run_reexec(
            files, ["--collect-only", "-q"], from_fast_dir=True
        )
        self.assertEqual(code, 0, out)
        self.assertIn("test_inside.py::OnceCase::test_ok", out)
        self.assertNotIn("test_outside.py", out)
        self.assert_single_seeded_logs(root, "boot.log", "fast_conftest.log")

    def test_reexec_capture_fd(self) -> None:
        """--capture=fd 模式下重执行停止全局捕获并将结果输出到真实标准输出。"""
        self.assert_fast_reexec(
            ["--capture=fd", "-q", "test_once.py"], from_fast_dir=True
        )

    def test_reexec_capture_sys(self) -> None:
        """--capture=sys 模式下重执行停止全局捕获并仅载入快速层一次。"""
        self.assert_fast_reexec(
            ["--capture=sys", "-q", "test_once.py"], from_fast_dir=True
        )

    def test_reexec_capture_tee_sys(self) -> None:
        """--capture=tee-sys 模式下重执行停止全局捕获并仅载入快速层一次。"""
        self.assert_fast_reexec(
            ["--capture=tee-sys", "-q", "test_once.py"], from_fast_dir=True
        )

    def test_reexec_capture_disabled_flag(self) -> None:
        """-s 禁用捕获模式下重执行正常完成并仅载入快速层一次。"""
        self.assert_fast_reexec(
            ["-s", "-q", "test_once.py"], from_fast_dir=True
        )

    def test_reexec_capture_plugin_disabled(self) -> None:
        """-p no:capture 禁用捕获插件时缺少 capturemanager 仍能安全重执行。"""
        self.assert_fast_reexec(
            ["-p", "no:capture", "-q", "test_once.py"], from_fast_dir=True
        )

    def test_windows_nt_branch_stops_capture_and_propagates_exit_code(
        self,
    ) -> None:
        """模拟 os.name=='nt' 时调用 stop_global_capturing()、固定种子并传出退出码。"""
        import pytest
        from tests import conftest as root_conftest

        class ExitSentinel(BaseException):
            pass

        capture = mock.Mock()
        manager = mock.Mock(spec=pytest.PytestPluginManager)
        manager.get_plugin.return_value = capture
        fake_argv = [sys.executable, "-m", "pytest", "tests/fast"]
        clean_env = {
            k: v for k, v in os.environ.items() if k != "PYTHONHASHSEED"
        }
        with (
            mock.patch.object(root_conftest.os, "name", "nt"),
            mock.patch.dict(root_conftest.os.environ, clean_env, clear=True),
            mock.patch.object(root_conftest.sys, "orig_argv", fake_argv),
            mock.patch.object(
                root_conftest.subprocess, "call", return_value=7
            ) as call_mock,
            mock.patch.object(
                root_conftest.os, "_exit", side_effect=ExitSentinel
            ) as exit_mock,
            mock.patch.object(root_conftest.os, "execve") as execve_mock,
        ):
            with self.assertRaises(ExitSentinel):
                root_conftest.pytest_plugin_registered(manager)
            capture.stop_global_capturing.assert_called_once_with()
            call_mock.assert_called_once()
            self.assertEqual(call_mock.call_args.args[0], fake_argv)
            self.assertEqual(
                call_mock.call_args.kwargs["env"]["PYTHONHASHSEED"], str(SEED)
            )
            exit_mock.assert_called_once_with(7)
            execve_mock.assert_not_called()

        manager.reset_mock()
        with mock.patch.dict(
            root_conftest.os.environ, {"PYTHONHASHSEED": str(SEED)}
        ):
            root_conftest.pytest_plugin_registered(manager)
        manager.get_plugin.assert_not_called()

    def test_reexec_under_python_safe_path_flag(self) -> None:
        """python -P 安全路径模式下重执行保留 -P 并仅载入快速层一次。"""
        src = (
            "import os, sys, unittest\nclass SafeCase(unittest.TestCase):\n"
            f"    def test_ok(self):\n        assert sys.flags.safe_path\n"
            f"        assert os.environ.get('PYTHONHASHSEED') == '{SEED}'\n"
        )
        self.assert_fast_reexec(
            ["-q", "tests/fast/test_once.py"],
            extra_files={"tests/fast/test_once.py": src},
            base_cmd=(sys.executable, "-B", "-P", "-m", "pytest"),
        )

    def test_reexec_with_plugin_autoload_disabled(self) -> None:
        """PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 下根级 conftest 仍正常触发重执行。"""
        src = (
            "import os, unittest\nclass NoAutoCase(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        assert os.environ.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD') == '1'\n"
            f"        assert os.environ.get('PYTHONHASHSEED') == '{SEED}'\n"
        )
        self.assert_fast_reexec(
            ["-q", "tests/fast/test_once.py"],
            extra_files={"tests/fast/test_once.py": src},
        )

    def test_reexec_via_pytest_console_script(self) -> None:
        """通过 pytest 控制台脚本入口运行时重执行正常完成并仅载入快速层一次。"""
        bin_dir = Path(sys.executable).parent
        pytest_bin = next(
            (
                bin_dir / n
                for n in ("pytest", "pytest.exe")
                if (bin_dir / n).is_file()
            ),
            None,
        )
        if pytest_bin is None:
            self.skipTest("当前解释器脚本目录不含 pytest 可执行入口")
        self.assert_fast_reexec(
            ["-q", "tests/fast/test_once.py"], base_cmd=(str(pytest_bin),)
        )

    def test_reexec_mixed_fast_and_other_dirs_loads_once(self) -> None:
        """混合传入 tests/fast 与其他目录时仅重执行并载入快速层一次，全部测试通过。"""
        self.assert_fast_reexec(
            ["-q", "tests/fast/test_once.py", "tests/other/test_outside.py"],
            extra_files={"tests/other/test_outside.py": SIMPLE_SEED_TEST},
            expected_summary="2 passed",
        )

    def test_slow_sibling_layer_imports_once_after_reexec(self) -> None:
        """运行兄弟目录 tests/slow 时，slow/__init__ 与 slow/conftest 仅在重执行后载入一次。"""
        files = {
            "tests/fast/conftest.py": STUB_FAST_CONFTEST,
            "tests/slow/__init__.py": log_import_stub("slow_init.log"),
            "tests/slow/conftest.py": log_import_stub("slow_conftest.log"),
            "tests/slow/test_slow_once.py": SIMPLE_SEED_TEST,
        }
        code, stdout, out, root = self.run_reexec(
            files, ["-q", "tests/slow/test_slow_once.py"]
        )
        self.assertEqual(code, 0, out)
        self.assertIn("1 passed", stdout)
        self.assert_single_seeded_logs(
            root, "slow_init.log", "slow_conftest.log"
        )
        self.assertFalse((root / "boot.log").exists())
        self.assertFalse((root / "fast_conftest.log").exists())
