from __future__ import annotations

import ast
from collections.abc import Iterator, Sequence
from typing import TypeGuard

from tests.static import sources
from tests.static.base import StaticTestCase
from tools.plugin_manifest_ast import ROOT, walk_repo_files

type _Assign = ast.Assign | ast.AnnAssign | ast.AugAssign
_ASSIGN_TYPES = (ast.Assign, ast.AnnAssign, ast.AugAssign)
_FIELD_FACTORIES = frozenset(
    ("character_field", "global_field", "character_map", "global_map")
)
_FACTORY_MARKERS = tuple(name.encode() for name in _FIELD_FACTORIES)


def _is_factory_call(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _FIELD_FACTORIES
    )


def _is_private_name(target: ast.expr) -> TypeGuard[ast.Name]:
    return isinstance(target, ast.Name) and target.id.startswith("_")


def _binding_targets(node: _Assign) -> list[ast.expr]:
    pending: list[ast.expr] = (
        list(node.targets) if isinstance(node, ast.Assign) else [node.target]
    )
    targets: list[ast.expr] = []
    for target in pending:
        if isinstance(target, ast.Tuple | ast.List):
            pending.extend(target.elts)
        elif isinstance(target, ast.Starred):
            pending.append(target.value)
        else:
            targets.append(target)
    return targets


def _collect_plugin_fields(
    path: str, tree: ast.Module, fields: set[str], found: list[str]
) -> None:
    def _walk_expr(root: ast.AST) -> Iterator[ast.AST]:
        if not isinstance(root, ast.Lambda | ast.NamedExpr):
            yield root
            for child in ast.iter_child_nodes(root):
                yield from _walk_expr(child)

    allowed_calls: set[int] = set()
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign | ast.AnnAssign) or not stmt.value:
            continue
        calls = [n for n in _walk_expr(stmt.value) if _is_factory_call(n)]
        if not calls:
            continue
        allowed_calls.update(id(call) for call in calls)
        for target in _binding_targets(stmt):
            if _is_private_name(target):
                fields.add(target.id)
            else:
                found.append(f"{path}:{stmt.lineno}: public descriptor")
    for node in ast.walk(tree):
        if _is_factory_call(node) and id(node) not in allowed_calls:
            found.append(f"{path}:{node.lineno}: outside private binding")


def _exposed_field_names(expr: ast.expr, fields: set[str]) -> set[str]:
    if isinstance(expr, ast.Name):
        return {expr.id} if expr.id in fields else set()
    if isinstance(expr, ast.Subscript | ast.Starred | ast.DictComp):
        return _exposed_field_names(expr.value, fields)
    if isinstance(expr, ast.ListComp | ast.SetComp):
        return _exposed_field_names(expr.elt, fields)
    if isinstance(expr, ast.Tuple | ast.List | ast.Set | ast.Dict):
        seq = expr.values if isinstance(expr, ast.Dict) else expr.elts
        return {n for child in seq for n in _exposed_field_names(child, fields)}
    return set()


def field_violations(paths: Sequence[str]) -> list[str]:
    found: list[str] = []
    fields: set[str] = set()
    for path in paths:
        if path.startswith("plugins/") and any(
            marker in sources.source(path) for marker in _FACTORY_MARKERS
        ):
            _collect_plugin_fields(path, sources.tree(path), fields, found)

    markers = tuple(name.encode() for name in fields | {"_fields", "_maps"})
    for path in paths:
        source = sources.source(path)
        if not any(marker in source for marker in markers):
            continue
        tree = sources.tree(path)
        top_level = set(tree.body)
        blocked_attrs = set(fields)
        if path.startswith("plugins/") or b"plugins" in source:
            blocked_attrs.update({"_fields", "_maps"})
        for item in ast.walk(tree):
            if isinstance(item, ast.ImportFrom):
                for alias in item.names:
                    if alias.name in fields:
                        found.append(f"{path}:{item.lineno}: {alias.name}")
            elif isinstance(item, ast.Attribute) and item.attr in blocked_attrs:
                found.append(f"{path}:{item.lineno}: {item.attr}")
            elif isinstance(item, _ASSIGN_TYPES) and item.value is not None:
                targets = _binding_targets(item)
                if isinstance(item.value, ast.Name) and item.value.id in fields:
                    found.append(f"{path}:{item.lineno}: {item.value.id}")
                elif item in top_level and any(
                    not _is_private_name(target) for target in targets
                ):
                    for name in _exposed_field_names(item.value, fields):
                        found.append(f"{path}:{item.lineno}: {name}")
                if "__all__" in {
                    t.id for t in targets if isinstance(t, ast.Name)
                }:
                    found.extend(
                        f"{path}:{p.lineno}: {p.value}"
                        for p in ast.walk(item.value)
                        if isinstance(p, ast.Constant) and p.value in fields
                    )
    return sorted(found)


class PrivateFieldsTest(StaticTestCase):
    def test_plugin_fields_are_private(self) -> None:
        paths = walk_repo_files(ROOT, "plugins", ".py")
        paths.extend(walk_repo_files(ROOT, "Script", ".py"))
        self.assertEqual(field_violations(paths), [])

    def test_cross_plugin_access_and_exports(self) -> None:
        files = {
            "plugins/a/__init__.py": (
                b"_X: CharacterField = plugin.character_field('x', kind)\n"
                b"Y = plugin.global_map('y', kind)\n"
                b"__all__ = ('_X',)\n"
                b"Z: CharacterField = _X\n"
                b"def set_x(handle, x): handle.set(_X, x)\n"
            ),
            "Script/consumer.py": b"import plugins.a as a\na._X\n",
            "plugins/b/__init__.py": (
                b"from plugins.a import _X as other\n"
                b"handle.add(a._X, 1)\n"
                b"handle.put(a.PLUGIN._maps['y'], 'k', 0)\n"
                b"a.set_x(handle, 1)\n"
            ),
        }
        with sources.planted(files):
            self.assertEqual(
                field_violations(tuple(files)),
                [
                    "Script/consumer.py:2: _X",
                    "plugins/a/__init__.py:2: public descriptor",
                    "plugins/a/__init__.py:3: _X",
                    "plugins/a/__init__.py:4: _X",
                    "plugins/b/__init__.py:1: _X",
                    "plugins/b/__init__.py:2: _X",
                    "plugins/b/__init__.py:3: _maps",
                ],
            )

    def test_nested_and_non_top_level_factory_calls(self) -> None:
        mod, other = "plugins/p/__init__.py", "plugins/q/__init__.py"
        files = {
            mod: (
                b"_F = {**{k: p.global_field(k, k) for k in ('a',)}, "
                b"'b': p.character_map('b', k)}\n"
                b"D = {'c': p.character_field('c', k)}\n"
                b"L = [p.global_field('d', k)]\n"
                b"T, _S = (p.character_map('e', k),), {p.global_map('f', k)}\n"
                b"C = [p.global_field(x, k) for x in ('g',)]\n"
                b"R = _F['a']\n"
                b"__all__ = ('_F',)\n"
                b"def fn(): _L = p.character_field('h', k)\n"
                b"class Box: _C = p.global_map('i', k)\n"
                b"if True: _B = p.character_field('j', k)\n"
                b"_W = (LEAK := p.character_field('w', k))\n"
                b"_LAM = lambda: p.global_field('k', k)\n"
                b"p.global_field('m', k)\n"
                b"def ok(v): fld = _F['a']; return v.get(fld)\n"
            ),
            other: b"from plugins.p import _F\np._F['a']; p._S\n",
        }
        expected = [
            *(f"{mod}:{n}: public descriptor" for n in range(2, 6)),
            f"{mod}:6: _F",
            f"{mod}:7: _F",
            *(f"{mod}:{n}: outside private binding" for n in range(8, 14)),
            *(f"{other}:{hit}" for hit in ("1: _F", "2: _F", "2: _S")),
        ]
        with sources.planted(files):
            self.assertEqual(field_violations(tuple(files)), sorted(expected))
