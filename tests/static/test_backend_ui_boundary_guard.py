"""
后端界面边界守卫测试
====================
通过语法树检查 BACKEND_UI_FREE_DIRS 下的 .py 文件与 BACKEND_UI_FREE_FILES 中的文件
是否导入了 BANNED 中的界面、输入输出与 Tk 模块。
"""

import ast
from collections import Counter
from importlib.util import resolve_name
from pathlib import PurePosixPath

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.ui_boundary import ROOT, banned_imports

BACKEND_UI_FREE_DIRS = (
    "Script/Config",
    "Script/Core/constant",
    "Script/Design",
    "Script/Kernel",
    "Script/Modules/domains",
    "Script/Modules/gameplay_resolution",
    "Script/Modules/npc_action_choice",
    "Script/Modules/plugins",
    "Script/Modules/save_load",
    "Script/Protocol",
    "Script/Settle",
    "Script/StateMachine",
    "Script/System",
    "plugins",
)
""" 禁止导入界面与输入输出模块的后端目录 """
BACKEND_UI_FREE_FILES = (
    "Script/Core/constant_effect.py",
    "Script/Core/constant_promise.py",
    "Script/Core/dijkstra.py",
    "Script/Core/game_path_config.py",
    "Script/Core/game_type.py",
    "Script/Core/get_text.py",
    "Script/Core/image_catalog.py",
    "Script/Core/image_path_index.py",
    "Script/Core/input_cache.py",
    "Script/Core/json_handle.py",
    "Script/Core/mod_manager.py",
    "Script/Core/num.py",
    "Script/Core/old_chara_to_new.py",
    "Script/Core/rich_text.py",
    "Script/Core/save_handle.py",
    "Script/Core/text_handle.py",
    "Script/Core/value_handle.py",
    "Script/Modules/__init__.py",
)
""" 禁止导入界面与输入输出模块的单个后端文件 """
KERNEL_STATE_PATH = "Script/Modules/save_load/kernel_state.py"
""" 禁止导入 working 的存档内核编解码模块路径 """
WORKING_MODULE = "Script.Modules.gameplay_resolution.working"
""" 禁止 save_load.kernel_state 导入的工作集模块全名 """
SAVE_LOAD_DIR = "Script/Modules/save_load"
""" 禁止导入 plugins.game_state_invariant_check 的存档复位与读档目录 """
SAVE_HANDLE_PATH = "Script/Core/save_handle.py"
""" 禁止导入 plugins.game_state_invariant_check 的存档处理模块路径 """
STATIC_CHECK_PACKAGE = "plugins.game_state_invariant_check"
""" 禁止存档读档模块依赖的静态检查包全名 """


def guarded_files() -> list[str]:
    """
    收集 BACKEND_UI_FREE_DIRS 下的 .py 文件与 BACKEND_UI_FREE_FILES 所列文件的路径。
    Return arguments:
    list -- 仓库相对路径列表，先按目录顺序列出各目录内排序后的 .py 文件，再接单文件列表
    """
    found = [
        path.relative_to(ROOT).as_posix()
        for folder in BACKEND_UI_FREE_DIRS
        for path in sorted((ROOT / folder).rglob("*.py"))
    ]
    return found + list(BACKEND_UI_FREE_FILES)


def violations() -> list[str]:
    """
    读取 guarded_files() 返回的源码文件，收集命中 BANNED 的导入语句。
    Return arguments:
    list -- 形如 "相对路径:行号: 模块全名" 的违规记录列表
    """
    return [
        f"{relative}:{line}: {name}"
        for relative in guarded_files()
        for line, name in banned_imports(
            sources.import_tree(relative), relative
        )
    ]


def kernel_state_working_imports() -> list[tuple[int, str]]:
    """
    检查 Script/Modules/save_load/kernel_state.py 是否导入了 working 模块或其成员
    Return arguments:
    list -- 命中的 (行号, 解析后模块或成员全名) 列表
    """
    package = ".".join(PurePosixPath(KERNEL_STATE_PATH).parent.parts)
    found: list[tuple[int, str]] = []
    for node in sources.import_tree(KERNEL_STATE_PATH).body:
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        else:
            continue
        for name in names:
            if name == WORKING_MODULE or name.startswith(WORKING_MODULE + "."):
                found.append((node.lineno, name))
    return sorted(found)


def save_load_static_check_imports() -> list[str]:
    """
    检查 Script/Modules/save_load 下全部模块与 Script/Core/save_handle.py 是否导入了 plugins.game_state_invariant_check
    Return arguments:
    list -- 形如 "相对路径:行号: 模块全名" 的违规记录列表
    """
    targets = [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / SAVE_LOAD_DIR).rglob("*.py"))
    ]
    targets.append(SAVE_HANDLE_PATH)
    found: list[str] = []
    for relative in targets:
        package = ".".join(PurePosixPath(relative).parent.parts)
        for node in ast.walk(sources.import_tree(relative)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name(
                    "." * node.level + (node.module or ""), package
                )
                names = [
                    base,
                    *(f"{base}.{alias.name}" for alias in node.names),
                ]
            else:
                continue
            for name in names:
                if name == STATIC_CHECK_PACKAGE or name.startswith(
                    STATIC_CHECK_PACKAGE + "."
                ):
                    found.append(f"{relative}:{node.lineno}: {name}")
                    break
    return sorted(found)


class BackendUiBoundaryGuardTest(StaticTestCase):
    """验证后端目录不导入界面与输入输出模块"""

    def test_backend_sources_import_no_ui(self) -> None:
        """断言 guarded_files() 返回的源码中不存在导入 BANNED 模块的语句"""
        self.assertEqual(violations(), [])

    def test_scan_entries_are_distinct_and_nonempty(self) -> None:
        """断言守卫目录均含 .py 文件、单文件条目均为存在的 .py 文件，且 guarded_files() 无重复路径"""
        for folder in BACKEND_UI_FREE_DIRS:
            self.assertTrue(any((ROOT / folder).rglob("*.py")), folder)
        for file in BACKEND_UI_FREE_FILES:
            self.assertTrue(
                file.endswith(".py") and (ROOT / file).is_file(), file
            )
        counts = Counter(guarded_files())
        self.assertEqual([file for file, n in counts.items() if n > 1], [])

    def test_violations_scan_file_entries(self) -> None:
        """断言在内存中为 BACKEND_UI_FREE_FILES 注入禁用导入后，violations() 按序报出各条目"""

        planted = dict.fromkeys(BACKEND_UI_FREE_FILES, b"import tkinter\n")
        with sources.planted(planted):
            found = violations()
        self.assertEqual(
            found, [f"{file}:1: tkinter" for file in BACKEND_UI_FREE_FILES]
        )

    def test_checker_resolves_absolute_and_relative_imports(self) -> None:
        """验证检查函数能检出绝对导入、相对导入与函数内导入，并放行仅前缀相近的模块"""
        source = "\n".join(
            (
                "from Script.UI.Moudle import draw",
                "from ...UI.Moudle import draw",
                "from ..save_load import reset",
                "from ... import UI",
                "import tkinter.font",
                "from _tkinter import TclError",
                "from PIL import Image, ImageTk",
                "from Script.Core import save_handle, flow_handle",
                "from ...Core import io_init",
                "from Script.Core import io_style",
                "import Script.Frontend.Tk",
                "from Script.UIX import widget",
                "def f():",
                "    from Script.UI.Panel import new_round",
                "from Script.Core import py_cmd",
                "from ...Core import py_cmd",
                "import Script.Modules.tk_ui",
                "from Script.Modules.tk_ui import callbacks",
                "from ..tk_ui import callbacks",
                "from Script.Modules.tk_ui import orders",
            )
        )
        self.assertEqual(
            banned_imports(source, "Script/Modules/domains/sample.py"),
            [
                (1, "Script.UI.Moudle.draw"),
                (2, "Script.UI.Moudle.draw"),
                (4, "Script.UI"),
                (5, "tkinter.font"),
                (6, "_tkinter.TclError"),
                (7, "PIL.ImageTk"),
                (8, "Script.Core.flow_handle"),
                (9, "Script.Core.io_init"),
                (10, "Script.Core.io_style"),
                (11, "Script.Frontend.Tk"),
                (14, "Script.UI.Panel.new_round"),
                (15, "Script.Core.py_cmd"),
                (16, "Script.Core.py_cmd"),
                (17, "Script.Modules.tk_ui"),
                (18, "Script.Modules.tk_ui.callbacks"),
                (19, "Script.Modules.tk_ui.callbacks"),
                (20, "Script.Modules.tk_ui.orders"),
            ],
        )

    def test_checker_resolves_relative_imports_in_package_init(self) -> None:
        """验证检查函数按所在包解析 __init__.py 中的相对导入，检出禁用导入并放行同包导入"""
        source = "from ..UI.Moudle import draw\nfrom . import core"
        self.assertEqual(
            banned_imports(source, "Script/Kernel/__init__.py"),
            [(1, "Script.UI.Moudle.draw")],
        )

    def test_save_load_kernel_state_does_not_import_working(self) -> None:
        """断言 save_load.kernel_state 不导入 working，且绝对与相对导入均能被检出"""
        self.assertEqual(kernel_state_working_imports(), [])
        planted = (
            b"from Script.Modules.gameplay_resolution import derived_registry\n"
            b"from Script.Modules.gameplay_resolution import working\n"
            b"from ..gameplay_resolution.working import normalize_value\n"
            b"import Script.Modules.gameplay_resolution.working\n"
        )
        with sources.planted({KERNEL_STATE_PATH: planted}):
            self.assertEqual(
                kernel_state_working_imports(),
                [
                    (2, WORKING_MODULE),
                    (3, WORKING_MODULE),
                    (3, f"{WORKING_MODULE}.normalize_value"),
                    (4, WORKING_MODULE),
                ],
            )

    def test_save_load_does_not_import_static_check(self) -> None:
        """断言 save_load 与 save_handle 不导入 plugins.game_state_invariant_check，且函数内延迟导入也能检出"""
        self.assertEqual(save_load_static_check_imports(), [])
        planted = {
            SAVE_HANDLE_PATH: (
                b"def f():\n"
                b"    from plugins import game_state_invariant_check\n"
                b"    return game_state_invariant_check\n"
            ),
            f"{SAVE_LOAD_DIR}/reset.py": (
                b"import plugins.game_state_invariant_check.plugin\n"
            ),
        }
        with sources.planted(planted):
            self.assertEqual(
                save_load_static_check_imports(),
                [
                    f"{SAVE_HANDLE_PATH}:2: plugins.game_state_invariant_check",
                    (
                        f"{SAVE_LOAD_DIR}/reset.py:1: "
                        "plugins.game_state_invariant_check.plugin"
                    ),
                ],
            )
