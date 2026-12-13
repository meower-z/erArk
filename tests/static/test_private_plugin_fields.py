from __future__ import annotations

import ast
from collections.abc import Sequence

from tests.static import sources
from tests.static.base import StaticTestCase
from tools.plugin_manifest_ast import ROOT, walk_repo_files

_FIELD_FACTORIES = {
    "character_field",
    "global_field",
    "character_map",
    "global_map",
}


def _targets(node: ast.Assign | ast.AnnAssign) -> list[ast.expr]:
    return node.targets if isinstance(node, ast.Assign) else [node.target]


def field_violations(paths: Sequence[str]) -> list[str]:
    found: list[str] = []
    fields: set[str] = set()
    for path in paths:
        if not path.startswith("plugins/"):
            continue
        for node in sources.tree(path).body:
            if not isinstance(node, ast.Assign | ast.AnnAssign):
                continue
            value = node.value
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Attribute)
                and value.func.attr in _FIELD_FACTORIES
            ):
                for target in _targets(node):
                    if isinstance(target, ast.Name) and target.id.startswith(
                        "_"
                    ):
                        fields.add(target.id)
                    else:
                        found.append(f"{path}:{node.lineno}: public descriptor")

    markers = tuple(name.encode() for name in fields | {"_fields", "_maps"})
    for path in paths:
        source = sources.source(path)
        if not any(marker in source for marker in markers):
            continue
        for item in ast.walk(sources.tree(path)):
            if isinstance(item, ast.ImportFrom):
                for alias in item.names:
                    if alias.name in fields:
                        found.append(f"{path}:{item.lineno}: {alias.name}")
            elif isinstance(item, ast.Attribute) and (
                item.attr in fields
                or (
                    item.attr in {"_fields", "_maps"}
                    and (path.startswith("plugins/") or b"plugins" in source)
                )
            ):
                found.append(f"{path}:{item.lineno}: {item.attr}")
            elif isinstance(item, ast.Assign | ast.AnnAssign) and item.value:
                if isinstance(item.value, ast.Name) and item.value.id in fields:
                    found.append(f"{path}:{item.lineno}: {item.value.id}")
                if any(
                    isinstance(t, ast.Name) and t.id == "__all__"
                    for t in _targets(item)
                ):
                    for part in ast.walk(item.value):
                        if (
                            isinstance(part, ast.Constant)
                            and part.value in fields
                        ):
                            found.append(f"{path}:{part.lineno}: {part.value}")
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
