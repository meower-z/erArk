# -*- coding: UTF-8 -*-
"""
合成 pytest 工作区与子进程执行辅助模块
======================================
将仓库真实的 pytest 配置片段、tests/conftest.py 与快速层耗时上限模块复制到
临时目录，供快速层耗时上限测试与哈希种子重执行测试共用。
"""

from collections.abc import Sequence
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from tests import fast_time_limit
from tests.world import ROOT, SEED

HAS_PYTEST = importlib.util.find_spec("pytest") is not None
"""当前解释器环境是否已安装 pytest。"""
HAS_COVERAGE = importlib.util.find_spec("coverage") is not None
"""当前解释器环境是否已安装 coverage。"""
TESTS_ROOT = Path(ROOT) / "tests"
"""仓库中真实的 tests 目录路径。"""
PYPROJECT_SOURCE = Path(ROOT) / "pyproject.toml"
"""仓库根目录的 pyproject.toml 文件路径。"""
TIME_LIMIT_SOURCE = TESTS_ROOT / "fast_time_limit.py"
"""仓库中真实的快速层耗时上限辅助模块路径。"""
BREAKDOWN_PATTERN = re.compile(
    r"快速层测试超时：总耗时 (?P<total>\d+\.\d+)s > 上限 (?P<limit>\d+\.\d+)s"
    r"（setup=(?P<setup>\d+\.\d+)s，call=(?P<call>\d+\.\d+)s，"
    r"teardown=(?P<teardown>\d+\.\d+)s）"
)
"""匹配快速层超时报错首行中总耗时、上限与三阶段明细的正则表达式。"""
CHDIR_FAST_INIT = (
    "import os\n"
    "from pathlib import Path\n"
    "ROOT = Path(__file__).resolve().parents[2]\n"
    "with (ROOT / 'boot.log').open('a', encoding='utf-8') as f:\n"
    "    f.write(f\"{os.getpid()}:{os.environ.get('PYTHONHASHSEED')}\\n\")\n"
    "os.chdir(ROOT)\n"
)
"""模拟 tests.fast 导入时记录进程/哈希种子并切换工作目录到仓库根目录的桩代码。"""
COV_START_HEADER = (
    "import atexit, coverage, time\n"
    "_cov = coverage.Coverage("
    "data_file=None, config_file=False, include=[__file__])\n"
    "_cov.start()\n"
    "atexit.register(_cov.stop)\n"
)
"""在合成测试模块内启动内存 coverage 采样并在退出时停止的通用头部。"""


def _toml_literal(value: object) -> str:
    """
    将 [tool.pytest.ini_options] 中的 Python 值序列化为最小 TOML 字面量。
    Keyword arguments:
    value -- object，来自 tomllib 解析结果的配置值
    Return arguments:
    str -- 合法的 TOML 值文本
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        items = ", ".join(_toml_literal(item) for item in value)
        return f"[{items}]"
    if isinstance(value, dict):
        pairs = ", ".join(
            f"{key} = {_toml_literal(item)}" for key, item in value.items()
        )
        return f"{{{pairs}}}"
    raise TypeError(f"不支持的 TOML 配置值类型：{type(value).__name__}")


def render_pytest_pyproject() -> str:
    """
    从仓库真实 pyproject.toml 读取 [tool.pytest.ini_options] 并序列化为最小配置文本。
    Keyword arguments:
    无
    Return arguments:
    str -- 仅含 [tool.pytest.ini_options] 节的 TOML 文本
    """
    with PYPROJECT_SOURCE.open("rb") as f:
        data = tomllib.load(f)
    options = data.get("tool", {}).get("pytest", {}).get("ini_options", {})
    lines = ["[tool.pytest.ini_options]"]
    for key, value in options.items():
        lines.append(f"{key} = {_toml_literal(value)}")
    return "\n".join(lines) + "\n"


def build_workspace(root: Path, files: dict[str, str]) -> None:
    """
    在临时目录构建带真实 pytest 配置、根级 conftest 与默认 chdir 快速层桩的工作区。
    Keyword arguments:
    root -- Path，临时工作区根目录
    files -- dict[str, str]，相对 root 的测试文件路径到源码文本的映射
    Return arguments:
    None -- 无返回值
    """
    (root / "pyproject.toml").write_text(
        render_pytest_pyproject(), encoding="utf-8"
    )
    defaults = {
        "tests/__init__.py": "",
        "tests/world.py": f"SEED = {SEED}\n",
        "tests/fast/__init__.py": CHDIR_FAST_INIT,
        "tests/fast_time_limit.py": TIME_LIMIT_SOURCE.read_text(
            encoding="utf-8"
        ),
    }
    for conftest_path in sorted(TESTS_ROOT.rglob("conftest.py")):
        if "__pycache__" not in conftest_path.parts:
            rel = conftest_path.relative_to(ROOT).as_posix()
            defaults[rel] = conftest_path.read_text(encoding="utf-8")
    for rel_path, content in {**defaults, **files}.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def run_pytest(
    cwd: Path,
    args: list[str],
    *,
    limit: str | None = "0.05",
    hash_seed: str | None = str(SEED),
    base_cmd: Sequence[str] | None = None,
    disable_plugin_autoload: bool = True,
) -> subprocess.CompletedProcess[str]:
    """
    在给定目录中隔离编码、插件与 addopts 环境变量并运行 pytest 子进程。
    Keyword arguments:
    cwd -- Path，子进程工作目录
    args -- list[str]，传给 pytest 的参数列表
    limit -- str | None，写入 ERARK_FAST_TEST_LIMIT_S 的值，None 表示移除该变量
    hash_seed -- str | None，写入 PYTHONHASHSEED 的值，None 表示移除该变量
    base_cmd -- Sequence[str] | None，自定义启动前缀，默认使用当前解释器 -B -m pytest
    disable_plugin_autoload -- bool，True 时设置 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
    Return arguments:
    subprocess.CompletedProcess[str] -- 包含退出码与标准输出/错误的进程结果
    """
    env = dict(os.environ)
    if disable_plugin_autoload:
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    else:
        env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTHONPATH", None)
    if hash_seed is None:
        env.pop("PYTHONHASHSEED", None)
    else:
        env["PYTHONHASHSEED"] = hash_seed
    if limit is None:
        env.pop(fast_time_limit.LIMIT_ENV, None)
    else:
        env[fast_time_limit.LIMIT_ENV] = limit
    cmd = (
        list(base_cmd)
        if base_cmd is not None
        else [sys.executable, "-B", "-m", "pytest"]
    )
    return subprocess.run(
        [*cmd, "-p", "no:cacheprovider", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def extract_breakdown(output: str) -> dict[str, float]:
    """
    从 pytest 输出中提取第一条超时报错的总耗时、上限与三阶段耗时（秒）。
    Keyword arguments:
    output -- str，pytest 进程的标准输出与标准错误合并文本
    Return arguments:
    dict[str, float] -- 含 total、limit、setup、call、teardown 键的浮点数字典
    """
    match = BREAKDOWN_PATTERN.search(output)
    if match is None:
        raise AssertionError(f"未在输出中找到超时阶段明细：\n{output}")
    return {name: float(value) for name, value in match.groupdict().items()}
