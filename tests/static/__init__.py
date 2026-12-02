# -*- coding: UTF-8 -*-
"""
静态层：把仓库里的源码与数据文件当作数据检查，不启动游戏
========================================================
运行：在仓库根目录 pytest tests/static。测试继承 tests.static.base.StaticTestCase。

本层只读文件，不导入游戏代码，不载入世界。导入本包时装上 StaticImportGuard：
导入 Script 下的模块、tests.fast 或 tests.slow 即抛 StaticLayerImportError。
要用游戏模块的检查属快速层。
快速层在本进程载入了小世界时，导入本包即抛 RuntimeError：各层分开跑。
解析 Python 源码的检查都经 tests.static.sources 取语法树，每个文件在一个进程里只解析一次。
"""

import importlib.abc
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import ModuleType

if "tests.fast" in sys.modules:
    raise RuntimeError(
        "快速层与静态层分开跑：pytest tests/fast，pytest tests/static"
    )

BLOCKED = ("Script", "tests.fast", "tests.slow")
""" 静态层不能导入的包：游戏代码与另两层 """


class StaticLayerImportError(ImportError):
    """静态层导入了游戏代码或另两层"""


class StaticImportGuard(importlib.abc.MetaPathFinder):
    """导入 BLOCKED 中的包及其子模块时抛 StaticLayerImportError；本身不负责查找模块"""

    def find_spec(
        self,
        fullname: str,
        path: "Sequence[str] | None",
        target: "ModuleType | None" = None,
    ) -> None:
        """
        受禁模块抛错，其他模块交给后面的查找器
        Keyword arguments:
        fullname -- 模块全名
        path -- 由导入系统传入，不使用
        target -- 由导入系统传入，不使用
        Return arguments:
        None -- 让导入系统继续用其他查找器
        """
        if any(
            fullname == name or fullname.startswith(name + ".")
            for name in BLOCKED
        ):
            raise StaticLayerImportError(
                f"静态层不能导入 {fullname}：要导入游戏模块的检查放进快速层",
                name=fullname,
            )
        return None


if not any(isinstance(finder, StaticImportGuard) for finder in sys.meta_path):
    sys.meta_path.insert(0, StaticImportGuard())
