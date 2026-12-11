"""
四位定点连续数值缩放静态检查
============================
连续数值域（body.needs、h.meters、body.status、body.dirty 精液量与 player.ability 理智消耗）
以 SCALE = 10_000 的四位定点整数 Num 存储。
扫描 Script 与 plugins 下全部 .py 源码，拦截两类未缩放回归：
1. 连续数值读取直接与非零整数或浮点字面量比较（如 hit > 1、urine <= 300、tired >= 160）。
2. 连续数值读取直接参与未反缩放的真除法（如 tired / 160，应改用整数交叉相乘或 num.to_float）。
"""

import ast
import pathlib

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.static.test_stat_display import (
    WHOLE_H_METERS,
    WHOLE_NEEDS,
    is_num_read,
)
from tests.world import ROOT

SCAN_ROOTS: tuple[str, ...] = ("Script", "plugins")
""" 需要执行定点缩放静态检查的源码根目录。 """

_TABLE_MODULES: frozenset[str] = frozenset({"needs", "h_meters", "status"})
""" 提供 .of(cid) 表读取的连续数值领域模块名。 """


def _is_raw_nonzero_literal(node: ast.AST) -> bool:
    """判断表达式是否为非零的整数或浮点字面量（含一元正负号）。"""
    if isinstance(node, ast.UnaryOp) and isinstance(
        node.op, (ast.UAdd, ast.USub)
    ):
        node = node.operand
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value != 0
    return False


def _table_module_of(node: ast.AST) -> str | None:
    """若表达式为 needs.of / h_meters.of / status.of 调用则返回模块名。"""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "of"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in _TABLE_MODULES
    ):
        return node.func.value.id
    return None


def _is_continuous_key(module: str, key: ast.AST) -> bool:
    """判断指定领域模块下标或字段键是否对应四位定点连续字段。"""
    if module == "status":
        return True
    if module == "needs":
        return not (isinstance(key, ast.Constant) and key.value in WHOLE_NEEDS)
    if module == "h_meters":
        return not (
            isinstance(key, ast.Constant) and key.value in WHOLE_H_METERS
        )
    return False


def _is_continuous_read(
    node: ast.AST, num_vars: set[str], table_vars: dict[str, str]
) -> bool:
    """判断表达式是否为连续 Num 读取（含单跳局部变量与表别名下标）。"""
    if is_num_read(node):
        return True
    if isinstance(node, ast.Name) and node.id in num_vars:
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.attr == "get"
        and len(node.args) >= 2
    ):
        mod = node.func.value.id
        if mod in ("needs", "h_meters"):
            return _is_continuous_key(mod, node.args[1])
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id in table_vars
    ):
        return _is_continuous_key(table_vars[node.value.id], node.slice)
    return False


def _walk_own_scope(scope: ast.AST) -> list[ast.AST]:
    """按源码正向顺序遍历单个作用域内的全部节点，不跨越子函数或类定义边界。"""
    nodes: list[ast.AST] = []
    stack = list(reversed(list(ast.iter_child_nodes(scope))))
    while stack:
        node = stack.pop()
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        nodes.append(node)
        stack.extend(reversed(list(ast.iter_child_nodes(node))))
    return nodes


def _collect_scope_bindings(
    nodes: list[ast.AST],
) -> tuple[set[str], dict[str, str]]:
    """收集单个作用域内直接绑定自连续数值读取或领域表的局部变量名。"""
    num_vars: set[str] = set()
    table_vars: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if not isinstance(target, ast.Name):
            continue
        table_mod = _table_module_of(value)
        if table_mod is not None:
            table_vars[target.id] = table_mod
        elif _is_continuous_read(value, num_vars, table_vars):
            num_vars.add(target.id)
    return num_vars, table_vars


def _scan_scope(scope: ast.AST, rel: str, out: set[tuple[int, str]]) -> None:
    """在指定作用域中找出所有未缩放比较与未反缩放真除法。"""
    nodes = _walk_own_scope(scope)
    num_vars, table_vars = _collect_scope_bindings(nodes)
    for node in nodes:
        if isinstance(node, ast.Compare):
            parts = [node.left, *node.comparators]
            for left, right in zip(parts, parts[1:], strict=False):
                if (
                    _is_continuous_read(left, num_vars, table_vars)
                    and _is_raw_nonzero_literal(right)
                ) or (
                    _is_continuous_read(right, num_vars, table_vars)
                    and _is_raw_nonzero_literal(left)
                ):
                    out.add(
                        (
                            node.lineno,
                            f"{rel}:{node.lineno} {ast.unparse(node)}",
                        )
                    )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_continuous_read(node.left, num_vars, table_vars):
                out.add(
                    (node.lineno, f"{rel}:{node.lineno} {ast.unparse(node)}")
                )


def hits_in(tree: ast.Module, rel: str) -> list[str]:
    """扫描单份语法树并返回按行号排序的未缩放定点违规列表。"""
    found: set[tuple[int, str]] = set()
    _scan_scope(tree, rel, found)
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            _scan_scope(node, rel, found)
    return [entry for _line, entry in sorted(found)]


def scanned() -> list[str]:
    """扫描 Script 与 plugins 下全部 .py 源码并汇总违规条目。"""
    out: list[str] = []
    for folder in SCAN_ROOTS:
        root_path = pathlib.Path(ROOT) / folder
        for path in sorted(root_path.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            out.extend(hits_in(sources.tree(rel), rel))
    return out


class FixedPointScaleTest(StaticTestCase):
    """防止对四位定点连续数值写入未缩放字面量比较或裸除法。"""

    def test_no_unscaled_fixed_point_comparisons(self) -> None:
        """Script 与 plugins 下不存在未缩放非零字面量比较或裸真除法。"""
        hits = scanned()
        self.assertEqual(
            hits,
            [],
            "连续 Num 数值比较须经 num.from_int / num.SCALE 缩放，除法须经 num.to_float：\n"
            + "\n".join(hits),
        )

    def test_scan_detects_regressions_and_allows_scaled_forms(self) -> None:
        """验证扫描器能检出直接/别名未缩放比较与裸除法，同时放行 0、缩放常量与整型上限字段。"""
        source = "\n".join(
            [
                "def bad(cid):",
                '    a = needs.of(cid)["hit"] > 1',
                "    b = status.of(cid)[8] <= 300",
                '    c = h_meters.of(cid)["eja"] >= 600',
                "    d = dirty.body_semen_amount(cid, 6) > 5",
                "    n = needs.of(cid)",
                '    e = n["urine"] < 240',
                '    u = n["urine"]',
                "    g = u < 240",
                '    x = needs.of(cid)["hit"]',
                "    y = x",
                "    h = y > 1",
                '    t = needs.get(cid, "tired")',
                "    f = t / 160",
                "def good(cid):",
                '    a = needs.of(cid)["hit"] > num.from_int(1)',
                "    b = status.of(cid)[8] == 0",
                '    c = needs.of(cid)["hit_max"] > 100',
                '    d = h_meters.of(cid)["semen_max"] >= 50',
                '    e = needs.of(cid)["tired"] <= 160 * 7400',
                '    f = num.to_float(needs.of(cid)["tired"]) / 160',
            ]
        )
        hits = hits_in(ast.parse(source), "sample.py")
        self.assertEqual(
            hits,
            [
                "sample.py:2 needs.of(cid)['hit'] > 1",
                "sample.py:3 status.of(cid)[8] <= 300",
                "sample.py:4 h_meters.of(cid)['eja'] >= 600",
                "sample.py:5 dirty.body_semen_amount(cid, 6) > 5",
                "sample.py:7 n['urine'] < 240",
                "sample.py:9 u < 240",
                "sample.py:12 y > 1",
                "sample.py:14 t / 160",
            ],
        )
