"""
角色在场/激活状态插件（plugins.character_activation_status）内核集成测试
====================================================================
验证单点存留不变量、activate/hibernate 无损往返与标准内核洋葱钩子扩展、
显式快照透明读写翻译（含 working_buffer 暂态快照与规则归属 Change）、
提交期增量升序活跃角色索引、Rust/Python 双后端等价性以及零业务/零 working_buffer 依赖边界。
"""

from __future__ import annotations

import ast
from contextlib import nullcontext
from fractions import Fraction
from importlib.util import resolve_name
from pathlib import Path
from unittest import mock

from Script.Kernel import core
from Script.Modules.plugins import (
    PythonComponent,
    RustComponent,
    discover_plugins,
)
from plugins import character_activation_status as cas
from plugins import working_buffer
from plugins.character_activation_status import _ops as cas_ops
from tests.fast.kernel_toys import KernelTestCase, Toy
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "character_activation_status"
""" character_activation_status 插件源码目录 """
FORBIDDEN_PREFIXES = (
    "plugins.working_buffer",
    "Script.Modules",
    "Script.Design",
    "Script.Settle",
    "Script.System",
    "Script.UI",
)
""" 插件内严禁导入的依赖前缀（硬依赖仅限事件内核） """


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """解析单个 Python 源码文件中的全部导入模块名（含相对导入展开）。"""
    rel = path.relative_to(ROOT)
    package = ".".join(rel.with_suffix("").parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found.append((node.lineno, base))
            found.extend((node.lineno, f"{base}.{a.name}") for a in node.names)
    return found


def _is_forbidden(name: str) -> bool:
    return any(
        name == p or name.startswith(p + ".") for p in FORBIDDEN_PREFIXES
    )


def _state(
    active: dict[str, dict[str, core.JSON]],
    offstage: dict[str, dict[str, core.JSON]] | None = None,
) -> core.GameState:
    """构造含指定活跃与休眠角色的测试 GameState。"""
    chars = core.EMPTY_CHARACTERS
    for who, payload in active.items():
        act = core.Action(
            who,
            core.idle.name,
            None,
            0,
            0,
            core.ActionStatus.FINISHED,
            None,
            True,
        )
        chars = chars.set(who, core.Character(act, core.frozen_data(payload)))
    data = core.EMPTY_DATA
    if offstage is not None:
        data = core.frozen_data({cas.OFFSTAGE_KEY: offstage})
    return core.GameState(clock=0, characters=chars, data=data)


class PluginCharacterActivationStatusTest(KernelTestCase):
    """验证 plugins.character_activation_status 的核心契约与内核集成行为。"""

    def test_kernel_only_dependency_boundary_and_manifest_discovery(
        self,
    ) -> None:
        """验证插件源码不依赖 working_buffer 或任何领域层，且可由 plugin.toml 自动发现。"""
        files = sorted(PLUGIN_DIR.rglob("*.py"))
        self.assertEqual([p.name for p in files], ["__init__.py", "_ops.py"])
        violations = [
            f"{path.relative_to(ROOT).as_posix()}:{lineno}: {name}"
            for path in files
            for lineno, name in _imported_modules(path)
            if _is_forbidden(name)
        ]
        self.assertEqual(violations, [])
        self.assertEqual(cas.apply_offstage.name, f"apply {cas.OFFSTAGE_KEY}")
        for fn in (cas.maintain_active_index, cas.rebuild_index_on_reset):
            self.assertEqual(
                fn.__module__, "plugins.character_activation_status"
            )
        manifest = {m.id: m for m in discover_plugins()}[
            "character_activation_status"
        ]
        self.assertEqual(manifest.dependencies, ())
        self.assertEqual(
            manifest.rust, RustComponent(crate="character_activation_status")
        )
        self.assertEqual(
            manifest.python,
            PythonComponent(
                package="plugins.character_activation_status", optional=None
            ),
        )

    def test_activate_hibernate_lossless_roundtrip_and_single_location(
        self,
    ) -> None:
        """验证活跃与休眠双向原子迁徙 100% 无损、幂等且全程守卫单点存留不变量。"""
        core.load([cas])
        rich: dict[str, core.JSON] = {
            "hp": 95,
            "ratio": Fraction(5, 8),
            "flag": True,
            "empty_val": None,
            "tags": ("a", "b"),
            "nested": {"room": "dorm", "level": 3},
        }
        core.reset_state(
            _state(
                {"2": rich, "10": {}, "alice": {"hp": 40}}, {"5": {"hp": 50}}
            )
        )
        s0 = core.state()
        self.assertEqual(cas.active_characters(s0), ("2", "10", "alice"))
        self.assertEqual(cas.hibernated_characters(s0), ("5",))
        self.assertTrue(cas.is_active(s0, "2") and cas.is_hibernated(s0, "5"))
        self.assertFalse(cas.is_hibernated(s0, "2") or cas.exists(s0, "99"))
        self.assertTrue(cas.exists(s0, "5"))

        orig_2 = cas.read_character(s0, "2")
        s1 = core.preview(s0, cas.hibernate(s0, "2"))
        cas.check_single_location_invariant(s1)
        self.assertFalse(cas.is_active(s1, "2"))
        self.assertTrue(cas.is_hibernated(s1, "2"))
        self.assertEqual(cas.active_characters(s1), ("10", "alice"))
        self.assertEqual(cas.hibernated_characters(s1), ("2", "5"))
        self.assertEqual(cas.read_character(s1, "2"), orig_2)
        self.assertEqual(cas.hibernate(s1, "2"), ())

        s2 = core.preview(s1, cas.hibernate(s1, "10"))
        self.assertTrue(cas.is_hibernated(s2, "10"))
        self.assertEqual(cas.read_character(s2, "10"), core.EMPTY_DATA)
        s3 = core.preview(s2, (*cas.activate(s2, "2"), *cas.activate(s2, "10")))
        cas.check_single_location_invariant(s3)
        self.assertEqual(cas.active_characters(s3), ("2", "10", "alice"))
        self.assertEqual(cas.read_character(s3, "2"), orig_2)
        self.assertEqual(cas.read_character(s3, "10"), core.EMPTY_DATA)
        self.assertEqual(cas.activate(s3, "2"), ())

        for fn in (cas.activate, cas.hibernate, cas.read_character):
            with self.assertRaises(KeyError):
                fn(s3, "missing")

    def test_single_location_violation_and_rule_ownership_rejected(
        self,
    ) -> None:
        """验证双处存留冲突在查询、重置、提交期维护钩子与直接改写离场键时均立即报错。"""
        core.load([cas])
        corrupted = _state({"2": {"hp": 10}}, {"2": {"hp": 99}})
        with self.assertRaises(cas.SingleLocationError):
            cas.status_of(corrupted, "2")
        with self.assertRaises(cas.SingleLocationError):
            cas.check_single_location_invariant(corrupted)
        with self.assertRaises(cas.SingleLocationError):
            core.reset_state(corrupted)

        core.reset_state(_state({"1": {}}, {"5": {"hp": 50}}))
        with self.assertRaises(cas.SingleLocationError):
            core.preview(core.state(), (core.AddCharacter("5", {"hp": 1}),))
        with self.assertRaises(RuntimeError):
            off = core.state().data[cas.OFFSTAGE_KEY]
            eff = (core.StateChange(None, cas.OFFSTAGE_KEY, off, {}),)
            core.preview(core.state(), eff)

    def test_onion_hooks_extend_activate_and_hibernate_in_kernel_step(
        self,
    ) -> None:
        """验证外部玩法插件可通过标准内核洋葱钩子直接扩展 activate 与 hibernate。"""
        plugin = Toy()
        log: list[str] = []

        @plugin.input_hook(cas.activate)
        def before_activate(
            state: core.GameState, who: str
        ) -> tuple[core.GameState, str]:
            log.append(f"in:activate:{who}")
            return (state, who)

        @plugin.output_hook(cas.activate)
        def after_activate(effects: core.Effects) -> core.Effects:
            log.append("out:activate")
            return (
                *effects,
                *(
                    core.StateChange(e.who, "arrived", None, True)
                    for e in effects
                    if isinstance(e, core.AddCharacter)
                ),
            )

        @plugin.input_hook(cas.hibernate)
        def before_hibernate(
            state: core.GameState, who: str
        ) -> tuple[core.GameState, str]:
            log.append(f"in:hibernate:{who}")
            return (state, who)

        @plugin.output_hook(cas.hibernate)
        def after_hibernate(effects: core.Effects) -> core.Effects:
            log.append("out:hibernate")
            return (
                *effects,
                *(
                    core.StateChange(None, "last_hibernated", None, e.who)
                    for e in effects
                    if isinstance(e, core.RemoveCharacter)
                ),
            )

        @plugin.action("SwapRoster")
        def swap_roster(act: core.Action) -> core.Effects:
            snap = core.state()
            return (*cas.activate(snap, "5"), *cas.hibernate(snap, "2"))

        @plugin.input_hook(core.pick_next_action)
        def pick_swap(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(swap_roster, who, 5))

        core.load([cas, plugin.module])
        core.reset_state(_state({"1": {}, "2": {"hp": 80}}, {"5": {"hp": 60}}))
        core.step()
        after = core.state()

        expected = [
            "in:activate:5",
            "out:activate",
            "in:hibernate:2",
            "out:hibernate",
        ]
        self.assertEqual(log, expected)
        self.assertEqual(cas.active_characters(after), ("1", "5"))
        self.assertEqual(cas.hibernated_characters(after), ("2",))
        self.assertTrue(cas.read_field(after, "5", "arrived"))
        self.assertEqual(after.data.get("last_hibernated"), "2")
        self.assertEqual(cas.read_field(after, "2", "hp"), 80)

    def test_transparent_write_change_and_working_buffer_snapshot(
        self,
    ) -> None:
        """验证活跃/休眠透明读写、规则归属 Change 钩子与 working_buffer 暂态快照兼容。"""
        owner, ext = Toy(), Toy()
        energy_key = owner.name("energy")

        @owner.rule("energy")
        def apply_energy(
            game: core.GameState, change: core.Change
        ) -> core.GameState:
            cur = core.value(game, change.who, change.key)
            assert change.op == "add" and isinstance(change.operand, int)
            base = cur if isinstance(cur, int) else 0
            return core.with_value(
                game, change.who, change.key, base + change.operand
            )

        @ext.input_hook(apply_energy)
        def double_energy(
            game: core.GameState, c: core.Change
        ) -> tuple[core.GameState, core.Change]:
            assert isinstance(c.operand, int)
            return (
                game,
                core.Change(c.who, c.key, c.op, c.operand * 2, c.reason),
            )

        core.load([cas, owner.module, ext.module])
        core.reset_state(
            _state(
                {"2": {"hp": 100, energy_key: 10}},
                {"5": {"hp": 50, energy_key: 20}},
            )
        )
        s0 = core.state()
        s1 = core.preview(
            s0,
            (
                *cas.translate_write(s0, "2", "hp", 100, 90),
                *cas.translate_write(s0, "5", "hp", 50, 65),
                *cas.translate_write(s0, "5", "note", None, "rested"),
                *cas.translate_change(s0, "2", energy_key, "add", 5, "tick"),
                *cas.translate_change(s0, "5", energy_key, "add", 5, "tick"),
            ),
        )
        self.assertEqual(cas.read_field(s1, "2", "hp"), 90)
        self.assertEqual(cas.read_field(s1, "5", "hp"), 65)
        self.assertEqual(cas.read_field(s1, "5", "note"), "rested")
        self.assertEqual(cas.read_field(s1, "2", energy_key), 20)
        self.assertEqual(cas.read_field(s1, "5", energy_key), 30)
        with self.assertRaises(RuntimeError):
            core.preview(s1, cas.translate_write(s1, "5", "hp", 50, 77))

        wb_key = owner.name("mood")
        with mock.patch.dict(working_buffer._keys):
            working_buffer.register(wb_key, "neutral")
            with working_buffer.based_on(s1) as buf:
                working_buffer.put("2", wb_key, "happy")
                draft = buf.snapshot()
                self.assertEqual(cas.read_field(draft, "2", wb_key), "happy")
                self.assertEqual(cas.read_field(draft, "5", "hp"), 65)
                eff = (
                    *cas.translate_write(draft, "2", wb_key, "happy", "joy"),
                    *cas.translate_write(draft, "5", "hp", 65, 75),
                )
                draft_next = core.preview(draft, eff)
                self.assertEqual(cas.read_field(draft_next, "2", wb_key), "joy")
                self.assertEqual(cas.read_field(draft_next, "5", "hp"), 75)

    def test_rust_and_python_fallback_parity_and_fine_grained_triggers(
        self,
    ) -> None:
        """验证 Rust 与纯 Python 回退在排序、增量索引和离场写上一致，且事件读追踪精确到单角色。"""
        base = _state(
            {"10": {}, "2": {}, "bob": {}, "0": {}, "alice": {}},
            {"5": {"hp": 10}, "6": {"hp": 20}},
        )
        results: list[tuple[tuple[str, ...], core.JSON]] = []
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(cas_ops, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                core.load([cas])
                core.reset_state(base)
                s0 = core.state()
                s1 = core.preview(
                    s0,
                    (
                        *cas.activate(s0, "5"),
                        *cas.hibernate(s0, "10"),
                        *cas.translate_write(s0, "6", "hp", 20, 35),
                    ),
                )
                results.append(
                    (cas.active_characters(s1), cas.read_field(s1, "6", "hp"))
                )
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], (("0", "2", "5", "alice", "bob"), 35))

        watcher = Toy()
        evals: list[str] = []

        def watch_six(game: core.GameState) -> int | None:
            evals.append("check")
            hp = cas.read_field(game, "6", "hp")
            return int(hp) if isinstance(hp, int) and hp >= 100 else None

        @watcher.event("SixReady", watch_six)
        def on_six_ready(val: int) -> core.Effects:
            return cas.translate_write(core.state(), "6", "hp", val, 0)

        @watcher.action("BumpFive")
        def bump_five(act: core.Action) -> core.Effects:
            snap = core.state()
            hp = cas.read_field(snap, "5", "hp")
            assert isinstance(hp, int)
            return cas.translate_write(snap, "5", "hp", hp, hp + 1)

        @watcher.input_hook(core.pick_next_action)
        def pick_bump(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(bump_five, who, 1))

        core.load([cas, watcher.module])
        core.reset_state(_state({"1": {}}, {"5": {"hp": 10}, "6": {"hp": 20}}))
        core.step()
        after_first = len(evals)
        core.step()
        core.step()
        self.assertEqual(len(evals), after_first)
