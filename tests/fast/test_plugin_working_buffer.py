"""
working_buffer 插件边界与无领域独立运行测试
==========================================
- 通过 AST 检查 plugins/working_buffer/ 下所有 .py 文件不导入任何 erArk 业务层
  （Script.Modules.*、Script.Design.*、Script.Settle.*、Script.System.*、Script.UI.*）。
- 验证在策略钩子为默认 None 时，plugins.working_buffer 可脱离 erArk 领域独立完成
  键值注册、缓冲读写、增量快照、角色进出与离场对齐，且自定义策略钩子按契约生效。
- 验证四个内核钩子函数定义在 plugins.working_buffer 顶层模块中。
"""

import ast
from collections.abc import Mapping
from importlib.util import resolve_name
from pathlib import Path
from unittest import mock

from immutables import Map

from Script.Kernel import core
from plugins import working_buffer
from tests.fast.kernel_toys import KernelTestCase
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "working_buffer"
""" working_buffer 插件源码目录 """
FORBIDDEN_PREFIXES = (
    "Script.Modules",
    "Script.Design",
    "Script.Settle",
    "Script.System",
    "Script.UI",
)
""" 插件内严禁依赖的业务层模块前缀 """


def _add_fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    assert op == "add" and isinstance(old, int) and isinstance(operand, int)
    return old + operand


def _is_forbidden(name: str) -> bool:
    return any(
        name == prefix or name.startswith(prefix + ".")
        for prefix in FORBIDDEN_PREFIXES
    )


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """解析单个源码文件中的全部导入模块名（含相对导入展开）"""
    rel = path.relative_to(ROOT)
    parts = list(rel.with_suffix("").parts)
    package = ".".join(parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found.append((node.lineno, base))
            for alias in node.names:
                found.append((node.lineno, f"{base}.{alias.name}"))
    return found


class PluginWorkingBufferTest(KernelTestCase):
    """验证 working_buffer 插件的零业务层边界与无领域策略钩子契约"""

    def _isolate_hooks(self) -> None:
        saved_guard = working_buffer._eligibility_guard
        saved_read = working_buffer._read_identity
        saved_has = working_buffer._has_identity

        def _restore() -> None:
            working_buffer.set_eligibility_guard(saved_guard)
            working_buffer.set_identity_hooks(
                read_identity=saved_read, has_identity=saved_has
            )

        self.addCleanup(_restore)
        working_buffer.set_eligibility_guard(None)
        working_buffer.set_identity_hooks(read_identity=None, has_identity=None)

    def test_plugin_sources_import_no_domain_or_ui_modules(self) -> None:
        """plugins/working_buffer 下所有 .py 文件不导入 Script.Modules/Design/Settle/System/UI"""
        files = sorted(PLUGIN_DIR.rglob("*.py"))
        self.assertEqual(
            [p.name for p in files],
            [
                "__init__.py",
                "_effects.py",
                "_snapshot.py",
                "_values.py",
                "_world_live.py",
            ],
        )
        violations = [
            f"{path.relative_to(ROOT).as_posix()}:{lineno}: {name}"
            for path in files
            for lineno, name in _imported_modules(path)
            if _is_forbidden(name)
        ]
        self.assertEqual(violations, [])

    def test_kernel_hooks_belong_to_plugin_root_module(self) -> None:
        """四个内核钩子函数的 __module__ 均为 plugins.working_buffer"""
        for fn in (
            working_buffer.note_actor,
            working_buffer.flush,
            working_buffer.drop_on_failure,
            working_buffer.drop_on_reset,
        ):
            self.assertEqual(fn.__module__, "plugins.working_buffer")

    def test_standalone_domain_free_usage_with_default_none_hooks(self) -> None:
        """策略钩子为 None 时可独立读写缓冲、生成快照、增删角色并保留未识别离场条目"""
        self._isolate_hooks()
        self.enterContext(mock.patch.dict(working_buffer._keys))
        plain_key = "test.plugin_wb.plain"
        count_key = "test.plugin_wb.count"
        working_buffer.register(plain_key, "init")
        working_buffer.register(count_key, 0, _add_fold, direct_commit=True)

        char_1 = core.Character(
            core.Action("1", core.idle.name, None, 0, 1),
            core.frozen_data({plain_key: "held"}),
        )
        base = core.GameState(
            0,
            Map({"1": char_1}),
            core.frozen_data(
                {
                    working_buffer.OFFSTAGE: {
                        "1": {"migrated": 7},
                        "99": {plain_key: "parked"},
                    }
                }
            ),
        )

        reconciled = working_buffer.reconcile(base)
        self.assertEqual(reconciled.characters["1"].data.get("migrated"), 7)
        offstage_after = reconciled.data.get(working_buffer.OFFSTAGE)
        self.assertIsInstance(offstage_after, Mapping)
        assert isinstance(offstage_after, Mapping)
        self.assertIn("99", offstage_after)

        with working_buffer.based_on(reconciled) as buf:
            working_buffer.put(None, plain_key, "updated")
            working_buffer.change("1", count_key, "add", 5)
            working_buffer.add_character("101")
            working_buffer.add_character("\u00b2")
            working_buffer.remove_character("1")

            self.assertEqual(working_buffer.get(None, plain_key), "updated")
            self.assertEqual(working_buffer.get("1", count_key), 5)
            snap = working_buffer.snapshot()
            self.assertIn("101", snap.characters)
            self.assertIn("\u00b2", snap.characters)
            self.assertNotIn("1", snap.characters)
            effects = buf.effects()

        self.assertTrue(
            any(
                isinstance(e, core.AddCharacter) and e.who == "101"
                for e in effects
            )
        )
        self.assertTrue(
            any(
                isinstance(e, core.AddCharacter) and e.who == "\u00b2"
                for e in effects
            )
        )
        self.assertTrue(
            any(
                isinstance(e, core.RemoveCharacter) and e.who == "1"
                for e in effects
            )
        )
        offstage_change = next(
            e
            for e in effects
            if isinstance(e, core.StateChange)
            and e.who is None
            and e.key == working_buffer.OFFSTAGE
        )
        self.assertIsInstance(offstage_change.new, Mapping)
        assert isinstance(offstage_change.new, Mapping)
        parked_1 = offstage_change.new["1"]
        self.assertIsInstance(parked_1, Mapping)
        assert isinstance(parked_1, Mapping)
        self.assertEqual(parked_1[plain_key], "held")
        self.assertEqual(parked_1["migrated"], 7)
        self.assertEqual(parked_1[count_key], 5)

    def test_custom_policy_hooks_enforce_eligibility_and_identity(self) -> None:
        """自定义资格与身份钩子在 AddCharacter、RemoveCharacter 与 reconcile 中按契约生效"""
        self._isolate_hooks()
        self.enterContext(mock.patch.dict(working_buffer._keys))
        key = "test.plugin_wb.custom"
        id_key = "test.plugin_wb.identities"
        working_buffer.register(key, 0)
        working_buffer.register(id_key, {})

        seen: list[str] = []

        def guard(who: str) -> None:
            seen.append(who)
            if who == "101":
                raise ValueError("disallowed")

        def has_identity(who: str, game: core.GameState) -> bool:
            identities = game.data.get(id_key)
            return isinstance(identities, Mapping) and who in identities

        working_buffer.set_eligibility_guard(guard)
        working_buffer.set_identity_hooks(
            read_identity=lambda read_key: read_key(None, id_key),
            has_identity=has_identity,
        )

        char_1 = core.Character(
            core.Action("1", core.idle.name, None, 0, 1),
            core.frozen_data({key: 42}),
        )
        base = core.GameState(
            0,
            Map({"1": char_1}),
            core.frozen_data(
                {
                    id_key: {"1": True, "2": True},
                    working_buffer.OFFSTAGE: {
                        "2": {key: 9},
                        "3": {key: 10},
                    },
                }
            ),
        )

        with working_buffer.based_on(base) as buf:
            working_buffer.add_character("0")
            working_buffer.add_character("hero")
            buf.effects()
        self.assertEqual(seen, ["0", "hero"])

        with working_buffer.based_on(base) as buf:
            working_buffer.add_character("101")
            with self.assertRaises(ValueError):
                buf.effects()
        self.assertEqual(seen, ["0", "hero", "101"])

        with working_buffer.based_on(base) as buf:
            working_buffer.remove_character("1")
            effects = buf.effects()
        offstage_change = next(
            e
            for e in effects
            if isinstance(e, core.StateChange)
            and e.who is None
            and e.key == working_buffer.OFFSTAGE
        )
        self.assertIsInstance(offstage_change.new, Mapping)
        assert isinstance(offstage_change.new, Mapping)
        parked_1 = offstage_change.new["1"]
        self.assertIsInstance(parked_1, Mapping)
        assert isinstance(parked_1, Mapping)
        self.assertEqual(parked_1[key], 42)

        reconciled = working_buffer.reconcile(base)
        reconciled_offstage = reconciled.data.get(working_buffer.OFFSTAGE)
        self.assertIsInstance(reconciled_offstage, Mapping)
        assert isinstance(reconciled_offstage, Mapping)
        self.assertIn("2", reconciled_offstage)
        self.assertNotIn("3", reconciled_offstage)
