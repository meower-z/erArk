"""内核层的领域零侵入静态纯度护栏。"""

import ast
from pathlib import Path
import re

from Script.Kernel import contract, schema
from Script.Modules.gameplay_resolution import actions
from tests.fast.base import FastTestCase
from tests.world import ROOT

_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "chara.",
    "body.",
    "activity.",
    "base.",
    "abilities.",
    "mode.",
    "world.",
    "h.",
    "player.",
    "npc.",
    "npc_ai.",
    "roster.",
    "social.",
    "life.",
    "inventory.",
    "history.",
)

_FORBIDDEN_IMPORTS: tuple[str, ...] = (
    "Script.Config",
    "Script.Core.constant",
    "Script.Design",
    "Script.Modules",
    "Script.Settle",
    "Script.StateMachine",
    "Script.System",
    "Script.UI",
)

_FIVE_MIN_IDENT_RE = re.compile(
    r"\b("
    r"stop_at_boundary"
    r"|FIVE_MIN(?:UTES?)?"
    r"|5_MIN(?:UTES?)?"
    r"|MINUTES_PER_STEP"
    r"|STEP_BOUNDARY_MINUTES"
    r"|DOCK_INTERVAL_MINUTES"
    r")\b",
    re.IGNORECASE,
)


def _python_imports(tree: ast.AST) -> list[str]:
    """提取 Python 语法树中的全部导入目标模块路径。"""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def _python_string_literals(tree: ast.AST) -> set[str]:
    """提取 Python 语法树中排除模块/类/函数文档字符串后的字符串字面量。"""
    doc_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_nodes.add(id(node.body[0].value))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in doc_nodes
    }


class VmLayerPurityTest(FastTestCase):
    """验证 Script/Kernel 零领域键、玩法前缀与 5 分钟常量。"""

    def _domain_keys(self) -> set[str]:
        keys = set(schema.default_schema().tables())
        keys.update((actions.TICKED, actions.SETTLED_DAY, actions.OPEN))
        keys.discard(contract.SAVE_SEED_KEY)
        return keys

    def _assert_literals_pure(
        self, rel: str, literals: set[str], domain_keys: set[str]
    ) -> None:
        self.assertEqual(
            literals & domain_keys, set(), f"{rel}: forbidden domain keys"
        )
        for lit in literals:
            for prefix in _FORBIDDEN_PREFIXES:
                self.assertFalse(
                    lit.startswith(prefix),
                    f"{rel}: forbidden gameplay prefix in literal {lit!r}",
                )

    def test_python_shared_layers_are_domain_free(self) -> None:
        """Script/Kernel/ 零业务导入、零领域键、零玩法前缀与 5 分钟常量。"""
        root = Path(ROOT)
        domain_keys = self._domain_keys()
        kernel_files = sorted((root / "Script" / "Kernel").glob("*.py"))
        self.assertGreater(len(kernel_files), 0)
        for path in kernel_files:
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            self.assertIsNone(
                _FIVE_MIN_IDENT_RE.search(text),
                f"{rel}: forbidden 5-minute constant",
            )
            for mod in _python_imports(tree):
                for banned in _FORBIDDEN_IMPORTS:
                    self.assertFalse(
                        mod == banned or mod.startswith(f"{banned}."),
                        f"{rel}: forbidden import {mod!r}",
                    )
            lits = _python_string_literals(tree)
            self._assert_literals_pure(rel, lits, domain_keys)
