"""
干员计划队列隔离与私有目标边界静态守卫测试
==========================================
通过语法树验证：
1. Script/Kernel 与 Script/Modules/gameplay_resolution 均不导入 npc_action_choice.goals；
2. Script/Design/handle_state_machine.py 不再定义 queue_plan；
3. Script/（plan_queue.py 本体除外）中全部 plan_queue.plan_next / plan_has / planned
   调用首参均限定为玩家 0（仅豁免玩家指令开始函数 _plan_then）。
"""

import ast
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.world import ROOT

GOALS_FORBIDDEN_DIRS = (
    "Script/Kernel",
    "Script/Modules/gameplay_resolution",
)
""" 禁止导入 npc_action_choice.goals 的目录 """
GOALS_MODULE = "Script.Modules.npc_action_choice.goals"
""" 干员决策插件私有目标模块全名 """
PLAN_QUEUE_METHODS = frozenset({"plan_next", "plan_has", "planned"})
""" 需要检查目标角色的 plan_queue 调用名 """
PLAN_QUEUE_EXEMPT_FUNCS = frozenset(
    {
        ("Script/System/Instruct_System/handle_instruct.py", "_plan_then"),
    }
)
""" 仅由玩家指令触发且首参为参数名 who 的既有调用位置 """


def _script_files(folders: tuple[str, ...]) -> list[str]:
    """收集指定目录下全部 .py 文件的仓库相对路径"""
    root = Path(ROOT)
    return [
        path.relative_to(root).as_posix()
        for folder in folders
        for path in sorted((root / folder).rglob("*.py"))
    ]


def _imported_targets(tree: ast.Module, relative: str) -> list[tuple[int, str]]:
    """解析语法树中全部导入语句的绝对模块或成员全名"""
    package = ".".join(PurePosixPath(relative).parent.parts)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found.append((node.lineno, base))
            found.extend(
                (node.lineno, f"{base}.{alias.name}") for alias in node.names
            )
    return found


def goal_import_violations() -> list[str]:
    """扫描 Kernel 与 gameplay_resolution 中对 npc_action_choice.goals 的非法导入"""
    problems: list[str] = []
    for relative in _script_files(GOALS_FORBIDDEN_DIRS):
        for line, name in _imported_targets(sources.tree(relative), relative):
            if name == GOALS_MODULE or name.startswith(GOALS_MODULE + "."):
                problems.append(f"{relative}:{line}: 导入了 {name}")
    return problems


def _is_zero_literal(node: ast.AST) -> bool:
    """判断 AST 节点是否为整型字面量 0（排除布尔值 False）"""
    return (
        isinstance(node, ast.Constant)
        and type(node.value) is int
        and node.value == 0
    )


def _scan_plan_queue_calls(tree: ast.Module, relative: str) -> list[str]:
    """扫描单文件语法树，找出首参不是 0 的 plan_queue.plan_next/plan_has/planned 调用"""
    hits: list[str] = []

    def visit(node: ast.AST, func_name: str) -> None:
        current = func_name
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            current = node.name
        elif isinstance(node, ast.Call) and isinstance(
            node.func, ast.Attribute
        ):
            if (
                node.func.attr in PLAN_QUEUE_METHODS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "plan_queue"
            ):
                if (relative, current) not in PLAN_QUEUE_EXEMPT_FUNCS and (
                    not node.args or not _is_zero_literal(node.args[0])
                ):
                    hits.append(
                        f"{relative}:{node.lineno}: plan_queue.{node.func.attr} 首参不是 0"
                    )
        for child in ast.iter_child_nodes(node):
            visit(child, current)

    visit(tree, "<module>")
    return hits


def npc_plan_queue_violations() -> list[str]:
    """扫描 Script/ 下除 plan_queue.py 本体外全部非玩家 0 的 plan_queue 调用"""
    problems: list[str] = []
    for relative in _script_files(("Script",)):
        if relative == "Script/Modules/gameplay_resolution/plan_queue.py":
            continue
        problems.extend(
            _scan_plan_queue_calls(sources.tree(relative), relative)
        )
    return problems


class NpcPlanQueueBoundaryTest(StaticTestCase):
    """验证干员不再调用 plan_queue，且私有目标边界未被越层导入。"""

    def test_kernel_and_gameplay_resolution_never_import_goals(self) -> None:
        """断言 Script/Kernel 与 Script/Modules/gameplay_resolution 均不导入 npc_action_choice.goals。"""
        self.assertEqual(goal_import_violations(), [])

    def test_handle_state_machine_has_no_queue_plan(self) -> None:
        """断言 Script/Design/handle_state_machine.py 不再定义 queue_plan。"""
        tree = sources.tree("Script/Design/handle_state_machine.py")
        defs = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertNotIn("queue_plan", defs)

    def test_script_plan_queue_calls_are_player_zero_only(self) -> None:
        """断言 Script/ 中剩余的 plan_queue.plan_next/plan_has/planned 调用均只面向玩家 0。"""
        self.assertEqual(npc_plan_queue_violations(), [])

    def test_planted_violations_are_caught(self) -> None:
        """验证内存注入的越层导入与非玩家 0 plan_queue 调用均能被守卫检出。"""
        bad_import = b"from Script.Modules.npc_action_choice import goals\n"
        bad_call = b"def f(cid):\n    plan_queue.plan_next(cid, 'wait', 5)\n"
        with sources.planted(
            {
                "Script/Modules/gameplay_resolution/npc_reactions.py": bad_import,
                "Script/Design/handle_npc_ai.py": bad_call,
            }
        ):
            self.assertEqual(len(goal_import_violations()), 1)
            self.assertEqual(len(npc_plan_queue_violations()), 1)
