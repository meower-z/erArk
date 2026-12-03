"""
计划队列彻底移除与私有目标边界静态守卫测试
==========================================
通过语法树与路径检查验证：
1. Script/Kernel 与 Script/Modules/gameplay_resolution 均不导入 npc_action_choice.goals；
2. Script/Design/handle_state_machine.py 不定义 queue_plan；
3. Script/Modules/gameplay_resolution/plan_queue.py 已彻底删除；
4. Script/Modules/domains/plan.py 不再定义 QUEUE/_queues/queue/set_queue/queues/clear_queues；
5. Script/ 下全部 .py 文件不存在任何 plan_queue 模块导入、名称或属性引用。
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
PLAN_QUEUE_PATH = "Script/Modules/gameplay_resolution/plan_queue.py"
""" 已删除的共享计划队列模块相对路径 """
PLAN_QUEUE_MODULE = "Script.Modules.gameplay_resolution.plan_queue"
""" 已删除的共享计划队列模块全名 """
PLAN_DOMAIN_PATH = "Script/Modules/domains/plan.py"
""" 玩家寻路与睡觉存档领域模块路径 """
FORBIDDEN_PLAN_SYMBOLS = frozenset(
    {"QUEUE", "_queues", "queue", "set_queue", "queues", "clear_queues"}
)
""" domains/plan.py 禁止再定义的计划队列符号集合 """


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


def _scan_plan_queue_refs(tree: ast.Module, relative: str) -> list[str]:
    """扫描单文件语法树，检出任意 plan_queue 模块导入、名称或属性引用"""
    hits: list[str] = []
    for line, name in _imported_targets(tree, relative):
        if (
            name == PLAN_QUEUE_MODULE
            or name.startswith(PLAN_QUEUE_MODULE + ".")
            or name == "plan_queue"
            or name.endswith(".plan_queue")
        ):
            hits.append(f"{relative}:{line}: 导入了 {name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "plan_queue":
            hits.append(f"{relative}:{node.lineno}: 引用了 plan_queue")
        elif isinstance(node, ast.Attribute) and node.attr == "plan_queue":
            hits.append(f"{relative}:{node.lineno}: 访问了 .plan_queue")
    return hits


def plan_domain_queue_violations() -> list[str]:
    """检查 domains/plan.py 是否重新定义了任何已移除的计划队列符号"""
    tree = sources.tree(PLAN_DOMAIN_PATH)
    defined: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.append((node.lineno, node.name))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined.append((node.lineno, target.id))
        elif isinstance(node, ast.AnnAssign) and isinstance(
            node.target, ast.Name
        ):
            defined.append((node.lineno, node.target.id))
    return [
        f"{PLAN_DOMAIN_PATH}:{line}: 定义了已移除符号 {name}"
        for line, name in defined
        if name in FORBIDDEN_PLAN_SYMBOLS
    ]


def npc_plan_queue_violations() -> list[str]:
    """扫描 Script/ 下全部残留的 plan_queue 导入与引用"""
    problems: list[str] = []
    for relative in _script_files(("Script",)):
        problems.extend(_scan_plan_queue_refs(sources.tree(relative), relative))
    return problems


class NpcPlanQueueBoundaryTest(StaticTestCase):
    """验证共享 plan_queue 已彻底删除，且私有目标边界未被越层导入。"""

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

    def test_plan_queue_file_deleted_and_plan_domain_cleaned(self) -> None:
        """断言 plan_queue.py 不存在且 domains/plan.py 未定义任何队列符号。"""
        self.assertFalse((Path(ROOT) / PLAN_QUEUE_PATH).exists())
        self.assertEqual(plan_domain_queue_violations(), [])

    def test_script_has_zero_plan_queue_references(self) -> None:
        """断言 Script/ 下零 plan_queue 模块导入与符号引用。"""
        self.assertEqual(npc_plan_queue_violations(), [])

    def test_planted_violations_are_caught(self) -> None:
        """验证内存注入的越层导入、plan_queue 导入/引用与 plan.py 队列定义均能被守卫检出。"""
        bad_import = b"from Script.Modules.npc_action_choice import goals\n"
        bad_pq = (
            b"from Script.Modules.gameplay_resolution import plan_queue\n"
            b"def f():\n"
            b"    plan_queue.plan_next(0, 'wait', 5)\n"
        )
        bad_plan = b"QUEUE = 'plan.queue'\ndef queues():\n    return {}\n"
        with sources.planted(
            {
                "Script/Modules/gameplay_resolution/npc_reactions.py": bad_import,
                "Script/Design/handle_npc_ai.py": bad_pq,
                PLAN_DOMAIN_PATH: bad_plan,
            }
        ):
            self.assertEqual(len(goal_import_violations()), 1)
            self.assertGreaterEqual(len(npc_plan_queue_violations()), 2)
            self.assertEqual(len(plan_domain_queue_violations()), 2)
