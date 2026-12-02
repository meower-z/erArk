# -*- coding: UTF-8 -*-
"""
测试的登记检查
==============
测试靠位置与基类登记，没有总清单：
- tests/static/ 下的测试类继承 tests.static.base.StaticTestCase；
- tests/fast/ 下的测试类继承 tests.fast.base.FastTestCase；
- tests/slow/ 下的测试类继承 tests.slow.base.SlowTestCase；
- 仓库里别处不能有 test_*.py，NOT_IN_LAYERS 列出的除外。
tests.registration 在本进程像 unittest discover 那样导入静态层再查。
快速层导入时载入小世界，所以由 tests.static.source_modules 按源码造出模块，用同一套规则查；其导入出错由 pytest tests/fast 报。
慢速层在子进程里以 python -m tests.registration 查，子进程拦下对 Script 的导入。
各层之外的文件取自 git：已跟踪的，加上没有被忽略的新文件。
"""

import json
import os
import shutil
import subprocess
import sys
import unittest

from tests.registration import (
    FAST_LAYER,
    SLOW_LAYER,
    STATIC_LAYER,
    is_test_file,
    layer_problems,
)
from tests.static import source_modules, sources
from tests.static.base import StaticTestCase
from tests.world import ROOT

LAYERS = (STATIC_LAYER, FAST_LAYER, SLOW_LAYER)
""" 各层的目录 """
NOT_IN_LAYERS = {
    "tests/education/": "生长养成系统的脚本，由慢速层的 test_education_suite.py 运行",
    "tools/test_quality/": "测试质量报告脚本自己的单元测试，测的是报告脚本，不是游戏",
    "tools/verify/": "验证脚本自己的单元测试，测的是启动与复现脚本，不是游戏",
}
""" 可以不在各层里的 test_*.py：路径（以 / 结尾的是目录）: 原因 """


CASE = "import {1}\nclass {0}({1}.TestCase):\n    pass\n"
""" 种下的基类文件：一个不带测试的 TestCase 子类 """
PLANTED_CASES = """
import unittest as ut
from tests.fast.base import FastTestCase
from .helper import HelperCase
Alias = FastTestCase
class AliasedTest(Alias):
    def test_a(self): ...
class DirectTest(ut.TestCase):
    def test_a(self): ...
class IndirectTest(HelperCase):
    def test_a(self): ...
class Mixin:
    def test_m(self): ...
class TestShared:
    def test_s(self): ...
class Holder:
    test_ids = frozenset(range(3))
    @property
    def test_value(self): ...
class SharedTest(TestShared, FastTestCase):
    class Inner(FastTestCase):
        def test_i(self): ...
def test_free(): ...
test_lambda = lambda: None
test_rows = tuple(range(3))
test_names = [f"n{i}" for i in range(2)]
def load_tests(loader, tests, pattern): ...
"""
""" 种下的测试文件：AliasedTest、Holder、SharedTest 与算出来的 test_rows、test_names 合规，其余各犯一种登记问题 """


def slow_layer_problems() -> list:
    """
    在子进程里检查慢速层
    Keyword arguments:
    无
    Return arguments:
    list[str] -- layer_problems 对慢速层的结果
    """
    result = subprocess.run(
        [sys.executable, "-m", "tests.registration"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"检查慢速层的子进程出错：\n{result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def repository_test_files() -> list:
    """
    列出仓库里现有的 test_*.py：git 跟踪的，加上没有被忽略的新文件
    Keyword arguments:
    无
    Return arguments:
    list[str] -- 相对仓库根目录、用 / 分隔的路径
    """
    output = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    paths = output.decode("utf-8").split("\0")
    return [
        path
        for path in paths
        if is_test_file(path) and os.path.isfile(os.path.join(ROOT, path))
    ]


def covers(entry: str, path: str) -> bool:
    """
    LAYERS 或 NOT_IN_LAYERS 的一项是否包含该文件：以 / 结尾的项是目录，包含其下全部文件；其余的项只包含同名文件
    Keyword arguments:
    entry -- 表中的一项
    path -- 用 / 分隔的路径
    Return arguments:
    bool -- 是否包含
    """
    return path.startswith(entry) if entry.endswith("/") else path == entry


class RegistrationTest(StaticTestCase):
    """各层里的测试类继承该层的基类；别处的 test_*.py 只有 NOT_IN_LAYERS 列出的"""

    def check(self, problems: list) -> None:
        """
        有问题时逐行列出并失败
        Keyword arguments:
        problems -- 问题
        Return arguments:
        无
        """
        if problems:
            self.fail("\n" + "\n".join(problems))

    def test_fast_layer_uses_fast_base(self) -> None:
        """快速层收集到的测试类都继承 FastTestCase，没有不会运行的测试"""
        self.check(
            source_modules.layer_problems(
                FAST_LAYER, "tests.fast.base.FastTestCase"
            )
        )

    def test_source_check_finds_planted_problems(self) -> None:
        """按源码查快速层，种下的每种登记问题都报出，经别名或另一模块继承 FastTestCase 的、调用算出的值不报"""
        planted = {
            "tests/__init__.py": "",
            "tests/fast/__init__.py": "",
            "tests/fast/base.py": CASE.format("FastTestCase", "unittest"),
            "tests/fast/helper.py": CASE.format("HelperCase", "unittest"),
            "tests/fast/test_cases.py": PLANTED_CASES,
            "tests/fast/test_a_imports_broken.py": "from .test_broken import x\n",
            "tests/fast/test_broken.py": "def (:\n",
            "tests/fast/sub/test_lost.py": "",
        }
        with sources.planted(
            {path: text.encode() for path, text in planted.items()}
        ):
            problems = source_modules.layer_problems(
                FAST_LAYER, "tests.fast.base.FastTestCase", planted
            )
        path, base = "tests/fast/test_cases.py", "tests.fast.base.FastTestCase"
        self.assertCountEqual(
            problems,
            [
                "模块 tests.fast.test_a_imports_broken 导入出错（SyntaxError: invalid syntax）：修好导入，其中的测试才查得到",
                "模块 tests.fast.test_broken 导入出错（SyntaxError: invalid syntax）：修好导入，其中的测试才查得到",
                "tests/fast/sub/test_lost.py：unittest discover 没有载入它，所在目录要有 __init__.py",
                f"{path} 类 DirectTest：不是 {base} 的子类，让它继承该基类",
                f"{path} 类 IndirectTest：不是 {base} 的子类，让它继承该基类",
                f"{path} 类 Mixin：它的测试不会运行，写成模块级的类并继承 {base}",
                f"{path} 类 TestShared：名字以 Test 开头，pytest 会不经 {base} 单独运行它；"
                "测试类继承该基类，混入类改用不以 Test 开头的名字",
                f"{path} 类 SharedTest.Inner：它的测试不会运行，写成模块级的类并继承 {base}",
                f"{path} 函数 test_free：模块级的 test 函数 unittest 不收集，写成继承 {base} 的类里的方法",
                f"{path} 函数 test_lambda：模块级的 test 函数 unittest 不收集，写成继承 {base} 的类里的方法",
                f"{path} load_tests：它决定 unittest 收集哪些测试，本检查按模块里的类查，各层里不用它",
            ],
        )

    def test_slow_layer_uses_slow_base(self) -> None:
        """慢速层收集到的测试类都继承 SlowTestCase，没有不会运行的测试"""
        self.check(slow_layer_problems())

    def test_static_layer_uses_static_base(self) -> None:
        """静态层收集到的测试类都继承 StaticTestCase，没有不会运行的测试"""
        self.check(layer_problems(STATIC_LAYER, StaticTestCase))

    def test_no_test_outside_layers(self) -> None:
        """test_*.py 只在各层的目录与 NOT_IN_LAYERS 里；NOT_IN_LAYERS 的每一项都还有 test_*.py"""
        if shutil.which("git") is None or not os.path.exists(
            os.path.join(ROOT, ".git")
        ):
            raise unittest.SkipTest(
                "各层之外的文件从 git 取，这里没有 git 或不是 git 检出"
            )
        paths = repository_test_files()
        misplaced = [
            path
            for path in paths
            if not any(
                covers(entry, path) for entry in (*LAYERS, *NOT_IN_LAYERS)
            )
        ]
        stale = [
            f"NOT_IN_LAYERS 的 {entry} 已没有 test_*.py：从表里去掉"
            for entry in NOT_IN_LAYERS
            if not any(covers(entry, path) for path in paths)
        ]
        self.check(
            [
                f"{path}：测试放进 tests/static/、tests/fast/ 或 tests/slow/"
                for path in misplaced
            ]
            + stale
        )
