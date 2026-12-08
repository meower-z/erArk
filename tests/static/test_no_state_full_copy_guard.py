"""
内核与领域状态整表复制静态守卫测试
==================================
通过语法树检查 Script/Kernel、Script/Modules/domains、
Script/Modules/gameplay_resolution 与 plugins/working_buffer 下是否存在新增的整表字典解包（{**...}）、
deepcopy 调用，以及对状态映射（含 cast 拆包、working/working_buffer.get 与 fold/fold_* 首参）
的 dict(...) 与 .copy() 整表复制，并在报错中给出替代写法。
已迁移模块与内核目录保持零允许上限；未迁移领域文件按当前基线锁定上限，只减不增。
"""

import ast
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.world import ROOT

GUARDED_DIRS = (
    "Script/Kernel",
    "Script/Modules/domains",
    "Script/Modules/gameplay_resolution",
    "plugins/working_buffer",
)
""" 纳入整表复制守卫的目录 """
STRICT_ZERO_FILES = (
    "Script/Kernel/core.py",
    "Script/Kernel/state.py",
    "Script/Modules/domains/abilities.py",
    "Script/Modules/domains/body_manage.py",
    "Script/Modules/domains/counts.py",
    "Script/Modules/domains/flags.py",
    "Script/Modules/domains/fridge.py",
    "Script/Modules/domains/h_meters.py",
    "Script/Modules/domains/inventory.py",
    "Script/Modules/domains/needs.py",
    "Script/Modules/domains/npc_constraints.py",
    "Script/Modules/domains/plan.py",
    "Script/Modules/domains/player_pending.py",
    "Script/Modules/domains/roster.py",
    "Script/Modules/domains/scene_state.py",
    "Script/Modules/domains/status.py",
    "Script/Modules/domains/tallies.py",
    "Script/Modules/domains/warehouse.py",
    "plugins/working_buffer/__init__.py",
    "plugins/working_buffer/_effects.py",
    "plugins/working_buffer/_snapshot.py",
    "plugins/working_buffer/_values.py",
    "Script/Modules/gameplay_resolution/npc_reactions.py",
    "Script/Modules/gameplay_resolution/player_reactions.py",
    "Script/Modules/gameplay_resolution/actions.py",
    "Script/Modules/gameplay_resolution/time_hooks.py",
)
""" 强制零违规的已迁移核心与领域文件 """
STATE_ATTRS = frozenset(("characters", "data"))
""" 视为持久化状态映射的属性名 """
STATE_NAMES = frozenset(("offstage", "raw_offstage", "characters"))
""" 视为持久化状态映射的变量名 """
REPLACEMENT_HINT = (
    "请改用 immutables.Map.set() / .mutate() 或 core.with_value() / "
    "core.with_data() / core.StateBatch"
)
""" 违规时给出的替代模式提示 """

LEGACY_BUDGET: Mapping[str, int] = MappingProxyType(
    {
        "Script/Modules/domains/achievement.py": 2,
        "Script/Modules/domains/activity.py": 1,
        "Script/Modules/domains/activity_record.py": 2,
        "Script/Modules/domains/commission.py": 2,
        "Script/Modules/domains/country.py": 4,
        "Script/Modules/domains/diplomacy.py": 2,
        "Script/Modules/domains/dirty.py": 5,
        "Script/Modules/domains/economy.py": 1,
        "Script/Modules/domains/education.py": 4,
        "Script/Modules/domains/entertainment.py": 1,
        "Script/Modules/domains/facility.py": 1,
        "Script/Modules/domains/first_record.py": 7,
        "Script/Modules/domains/growth.py": 3,
        "Script/Modules/domains/h_state.py": 7,
        "Script/Modules/domains/history.py": 1,
        "Script/Modules/domains/hypnosis.py": 2,
        "Script/Modules/domains/identity.py": 1,
        "Script/Modules/domains/kitchen.py": 3,
        "Script/Modules/domains/location.py": 1,
        "Script/Modules/domains/maintenance.py": 3,
        "Script/Modules/domains/medical_patient.py": 1,
        "Script/Modules/domains/npc_template.py": 1,
        "Script/Modules/domains/official.py": 1,
        "Script/Modules/domains/physical_exam.py": 2,
        "Script/Modules/domains/playthrough.py": 3,
        "Script/Modules/domains/power.py": 2,
        "Script/Modules/domains/pregnancy.py": 4,
        "Script/Modules/domains/prison.py": 2,
        "Script/Modules/domains/production.py": 11,
        "Script/Modules/domains/recruit.py": 2,
        "Script/Modules/domains/visitor.py": 2,
        "Script/Modules/domains/wardrobe.py": 5,
        "Script/Modules/gameplay_resolution/new_round_service.py": 1,
        "Script/Modules/gameplay_resolution/panel_starters.py": 1,
        "Script/Modules/gameplay_resolution/start_gate.py": 1,
    }
)
""" 尚未迁移的遗留领域与桥接文件允许的既有命中计数上限 """


def _unwrap_cast(node: ast.AST) -> ast.AST:
    while isinstance(node, ast.Call):
        fn = node.func
        is_cast = (isinstance(fn, ast.Name) and fn.id == "cast") or (
            isinstance(fn, ast.Attribute) and fn.attr == "cast"
        )
        if is_cast and len(node.args) == 2 and not node.keywords:
            node = node.args[1]
            continue
        break
    return node


def _is_state_expr(node: ast.AST, aliases: set[str]) -> bool:
    node = _unwrap_cast(node)
    if isinstance(node, ast.Call):
        fn = node.func
        if (
            isinstance(fn, ast.Attribute)
            and fn.attr == "items"
            and not node.args
            and not node.keywords
        ):
            return _is_state_expr(fn.value, aliases)
        if isinstance(fn, ast.Attribute) and fn.attr in ("value", "state"):
            return True
        if (
            isinstance(fn, ast.Attribute)
            and fn.attr == "get"
            and isinstance(fn.value, ast.Name)
            and fn.value.id in ("working", "working_buffer")
        ):
            return True
    if isinstance(node, ast.Attribute) and node.attr in STATE_ATTRS:
        return True
    if isinstance(node, ast.Name) and (
        node.id in STATE_NAMES or node.id in aliases
    ):
        return True
    return False


def _fold_state_params(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[str]:
    if node.name != "fold" and not node.name.startswith("fold_"):
        return set()
    params = [*node.args.posonlyargs, *node.args.args]
    names = {arg.arg for arg in params if arg.arg == "old"}
    if params:
        first = (
            params[1].arg
            if params[0].arg in ("self", "cls") and len(params) > 1
            else params[0].arg
        )
        names.add(first)
    return names


class _FullCopyScanner(ast.NodeVisitor):
    """按作用域跟踪同函数内状态别名与 fold 参数并收集整表复制命中"""

    def __init__(self) -> None:
        self.hits: list[tuple[int, str]] = []
        self._aliases: set[str] = set()

    def _visit_scope(
        self, body: list[ast.stmt], initial: Iterable[str] = ()
    ) -> None:
        previous = self._aliases
        self._aliases = set(initial)
        for stmt in body:
            self.visit(stmt)
        self._aliases = previous

    def _visit_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        self._visit_scope(node.body, _fold_state_params(node))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw)
        self._visit_scope(node.body)

    def _track_target(self, target: ast.AST, is_state: bool) -> None:
        if isinstance(target, ast.Name):
            if is_state:
                self._aliases.add(target.id)
            else:
                self._aliases.discard(target.id)
        else:
            self.visit(target)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        is_state = _is_state_expr(node.value, self._aliases)
        for target in node.targets:
            self._track_target(target, is_state)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self._track_target(
                node.target, _is_state_expr(node.value, self._aliases)
            )

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self._track_target(
            node.target, _is_state_expr(node.value, self._aliases)
        )

    def visit_Dict(self, node: ast.Dict) -> None:
        if any(k is None for k in node.keys):
            self.hits.append(
                (node.lineno, f"dict-unpack ({{**...}}): {REPLACEMENT_HINT}")
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        fn = node.func
        if (isinstance(fn, ast.Name) and fn.id == "deepcopy") or (
            isinstance(fn, ast.Attribute) and fn.attr == "deepcopy"
        ):
            self.hits.append((node.lineno, f"deepcopy: {REPLACEMENT_HINT}"))
        elif (
            isinstance(fn, ast.Name)
            and fn.id == "dict"
            and len(node.args) == 1
            and _is_state_expr(node.args[0], self._aliases)
        ):
            self.hits.append(
                (
                    node.lineno,
                    f"dict-thaw-state (dict(...)): {REPLACEMENT_HINT}",
                )
            )
        elif (
            isinstance(fn, ast.Attribute)
            and fn.attr == "copy"
            and not node.args
            and not node.keywords
            and _is_state_expr(fn.value, self._aliases)
        ):
            self.hits.append(
                (node.lineno, f"state-copy (.copy()): {REPLACEMENT_HINT}")
            )
        self.generic_visit(node)


def find_full_copies(tree: ast.Module) -> list[tuple[int, str]]:
    """
    扫描单棵语法树，返回整表字典解包、deepcopy 与状态映射 dict(...)/.copy() 命中
    Keyword arguments:
    tree -- 待扫描的模块语法树
    Return arguments:
    list[tuple[int, str]] -- 按行号排序的 (行号, 违规类型与替代提示) 列表
    """
    scanner = _FullCopyScanner()
    scanner.visit(tree)
    scanner.hits.sort()
    return scanner.hits


def guarded_files() -> list[str]:
    """
    收集 GUARDED_DIRS 下全部 .py 文件的仓库相对路径
    Return arguments:
    list[str] -- 排序后的仓库相对路径列表
    """
    root = Path(ROOT)
    return [
        path.relative_to(root).as_posix()
        for folder in GUARDED_DIRS
        for path in sorted((root / folder).rglob("*.py"))
    ]


def violations() -> list[str]:
    """
    扫描受守卫目录，返回所有超出允许上限的整表复制违规记录
    Return arguments:
    list[str] -- 违规描述列表，无超限时为空
    """
    problems: list[str] = []
    for relative in guarded_files():
        hits = find_full_copies(sources.tree(relative))
        allowed = LEGACY_BUDGET.get(relative, 0)
        if len(hits) > allowed:
            for line, detail in hits:
                problems.append(
                    f"{relative}:{line}: {detail}"
                    f" (count {len(hits)} > allowed {allowed})"
                )
    return problems


class NoStateFullCopyGuardTest(StaticTestCase):
    """验证内核与领域目录不存在新增的整表字典复制或 deepcopy"""

    def _assert_planted_hits(
        self,
        source: str,
        expected: tuple[tuple[int, str], ...],
    ) -> None:
        target = "Script/Kernel/core.py"
        with sources.planted({target: source.encode("utf-8")}):
            found = violations()
        self.assertEqual(len(found), len(expected), found)
        for line, kind in expected:
            self.assertTrue(
                any(
                    f"{target}:{line}: {kind}" in item
                    and "immutables.Map" in item
                    for item in found
                ),
                found,
            )

    def test_no_new_full_table_copies(self) -> None:
        """断言受守卫目录内无任何超出基线的新增整表复制模式"""
        self.assertEqual(violations(), [])

    def test_strict_migrated_files_have_zero_budget(self) -> None:
        """断言已迁移核心与领域文件不在遗留配额表中且命中数为 0"""
        for relative in STRICT_ZERO_FILES:
            self.assertNotIn(relative, LEGACY_BUDGET)
            self.assertEqual(find_full_copies(sources.tree(relative)), [])

    def test_legacy_budget_entries_exist(self) -> None:
        """断言遗留配额表中的所有条目均为存在的受守卫文件且上限为正"""
        known = set(guarded_files())
        for relative, allowed in LEGACY_BUDGET.items():
            self.assertIn(relative, known)
            self.assertGreater(allowed, 0)

    def test_planted_patterns_are_rejected_with_guidance(self) -> None:
        """断言内存注入的 {**...}、deepcopy 与 dict(game.characters) 均被检出并附替代提示"""
        bad = (
            "import copy\n"
            "def f(game, offstage):\n"
            "    a = {**game.characters, '1': None}\n"
            "    b = copy.deepcopy(game)\n"
            "    c = dict(game.characters)\n"
            "    d = dict(game.data)\n"
            "    e = dict(offstage)\n"
            "    return a, b, c, d, e\n"
        )
        self._assert_planted_hits(
            bad,
            (
                (3, "dict-unpack"),
                (4, "deepcopy"),
                (5, "dict-thaw-state"),
                (6, "dict-thaw-state"),
                (7, "dict-thaw-state"),
            ),
        )

    def test_persistent_map_updates_and_local_copies_pass(self) -> None:
        """断言 immutables.Map 更新与非状态局部字典/列表的 .copy()/dict() 均被放行"""
        good = (
            "from typing import cast\n"
            "def f(game):\n"
            "    m = game.characters.set('1', None)\n"
            "    mut = game.data.mutate()\n"
            "    mut['k'] = {'plain': 1}\n"
            "    saved = game.characters\n"
            "    saved = {'plain': 1}\n"
            "    local_list = [1, 2]\n"
            "    def inner(old):\n"
            "        return dict(old), old.copy()\n"
            "    return (\n"
            "        m, mut.finish(), dict(saved), saved.copy(),\n"
            "        cast(dict[str, int], saved).copy(), local_list.copy(),\n"
            "        inner({}), dict([('a', 1)]),\n"
            "    )\n"
            "def fold(old, op, operand):\n"
            "    def helper(old):\n"
            "        return old.copy()\n"
            "    return helper({})\n"
        ).encode("utf-8")
        target = "Script/Kernel/core.py"
        with sources.planted({target: good}):
            self.assertEqual(find_full_copies(sources.tree(target)), [])

    def test_items_and_local_alias_copies_are_rejected(self) -> None:
        """断言 .items() 包装与同函数内局部别名复制均被 AST 护栏检出"""
        bad = (
            "def f(game):\n"
            "    a = dict(game.data.items())\n"
            "    saved = game.characters\n"
            "    b = dict(saved)\n"
            "    c = dict(saved.items())\n"
            "    pairs = game.data.items()\n"
            "    d = dict(pairs)\n"
            "    alias = saved\n"
            "    e = dict(alias)\n"
            "    return a, b, c, d, e\n"
        )
        self._assert_planted_hits(
            bad,
            (
                (2, "dict-thaw-state"),
                (4, "dict-thaw-state"),
                (5, "dict-thaw-state"),
                (7, "dict-thaw-state"),
                (9, "dict-thaw-state"),
            ),
        )

    def test_state_copy_cast_working_get_and_fold_are_rejected(self) -> None:
        """断言状态 .copy()、cast 拆包、working.get 与 fold/fold_* 复制均被检出"""
        bad = (
            "import typing\n"
            "from collections.abc import Mapping\n"
            "from types import MappingProxyType\n"
            "from typing import cast\n"
            "def f(game, working, offstage):\n"
            "    a = game.data.copy()\n"
            "    b = offstage.copy()\n"
            "    c = dict(working.get(None, 'k'))\n"
            "    d = working.get(None, 'k').copy()\n"
            "    alias = cast(Mapping[str, int], working.get(None, 'k'))\n"
            "    e = alias.copy()\n"
            "    g = dict(alias)\n"
            "    return a, b, c, d, e, g\n"
            "def fold(old, op, operand):\n"
            "    a = old.copy()\n"
            "    b = dict(old)\n"
            "    c = cast(MappingProxyType[str, int], old).copy()\n"
            "    d = dict(typing.cast(Mapping[str, int], old))\n"
            "    return a, b, c, d\n"
            "def fold_traded(old, op, operand):\n"
            "    return old.copy(), dict(old)\n"
            "def fold_custom(state, op, operand):\n"
            "    return state.copy()\n"
        )
        self._assert_planted_hits(
            bad,
            (
                (6, "state-copy"),
                (7, "state-copy"),
                (8, "dict-thaw-state"),
                (9, "state-copy"),
                (11, "state-copy"),
                (12, "dict-thaw-state"),
                (15, "state-copy"),
                (16, "dict-thaw-state"),
                (17, "state-copy"),
                (18, "dict-thaw-state"),
                (21, "state-copy"),
                (21, "dict-thaw-state"),
                (23, "state-copy"),
            ),
        )
