"""
event_priority_tier_registry 插件单元测试
========================================
验证零业务层边界、预设层级与间隔整数、偏序插入与登记序平手、幂等与冲突、
约束校验、必选/可选锚点、环检测及编译与冻结保护契约。
"""

import ast
from importlib.util import resolve_name
from pathlib import Path
import sys
from typing import Any
from unittest import mock

from plugins import event_priority_tier_registry as tiers_mod
from plugins.event_priority_tier_registry import (
    ACTION_CHAIN,
    DAY_ROLLOVER,
    DEFAULT_PRIORITY_STEP,
    DEFAULT_TABLE,
    GENERAL_REACTIONS,
    PRESET_TIERS,
    STATE_CALIBRATION,
    SUMMARY_CLEANUP,
    TIME_SYNC,
    CompiledPriorityTiers,
    DuplicateTierError,
    MissingTierAnchorError,
    PriorityTierTable,
    TierConstraintError,
    TierCycleError,
    TierSpec,
    TierTableFrozenError,
    UnknownTierError,
    compile_tiers,
)
from tests.fast.base import FastTestCase
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "event_priority_tier_registry"
FORBIDDEN = (
    "Script.Modules",
    "Script.Design",
    "Script.Settle",
    "Script.System",
    "Script.UI",
)


class _IntSubclass(int):
    """用于验证步长拒绝 int 子类的测试整型子类。"""


def _imported_modules(path: Path) -> list[tuple[int, str]]:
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


def _is_allowed_import(name: str) -> bool:
    if name.split(".", 1)[0] in sys.stdlib_module_names:
        return True
    ok = (
        "Script",
        "Script.Kernel",
        "plugins",
        "plugins.event_priority_tier_registry",
    )
    return (
        name in ok
        or name.startswith("Script.Kernel.")
        or name.startswith("plugins.event_priority_tier_registry.")
    )


class EventPriorityTierRegistryUnitTest(FastTestCase):
    """验证命名事件优先级层级表的边界、偏序编译、校验与冻结语义。"""

    def test_plugin_sources_import_only_kernel_and_stdlib(self) -> None:
        """plugins/event_priority_tier_registry 下全部 .py 仅导入 stdlib、Kernel 与自身。"""
        files = sorted(PLUGIN_DIR.rglob("*.py"))
        self.assertEqual([p.name for p in files], ["__init__.py", "_tiers.py"])
        bad = [
            f"{p.relative_to(ROOT).as_posix()}:{ln}: {name}"
            for p in files
            for ln, name in _imported_modules(p)
            if any(name == x or name.startswith(x + ".") for x in FORBIDDEN)
            or not _is_allowed_import(name)
        ]
        self.assertEqual(bad, [])

    def test_preset_tiers_order_spacing_names_and_step_validation(self) -> None:
        """验证六档预设顺序、中文名、等间距精确整数、只读视图与非法步长拒绝。"""
        expected = (
            (TIME_SYNC, "时间同步"),
            (DAY_ROLLOVER, "换日"),
            (STATE_CALIBRATION, "状态标定"),
            (ACTION_CHAIN, "行动连锁反应"),
            (SUMMARY_CLEANUP, "摘要与清理"),
            (GENERAL_REACTIONS, "一般反应"),
        )
        names = tuple(n for n, _ in expected)
        compiled = compile_tiers(PRESET_TIERS)
        self.assertIsInstance(DEFAULT_TABLE, PriorityTierTable)
        self.assertIsInstance(compiled, CompiledPriorityTiers)
        self.assertEqual(compiled.ordered_names, names)
        self.assertEqual(tuple(compiled), names)
        self.assertEqual(len(compiled), 6)
        self.assertEqual(compiled.step, DEFAULT_PRIORITY_STEP)
        for n, disp in expected:
            self.assertIn(n, compiled)
            self.assertEqual(compiled.specs[n].display_name, disp)
        prios = [tiers_mod.resolve(n, tiers=compiled) for n in names]
        self.assertEqual(prios, [500, 400, 300, 200, 100, 0])
        self.assertTrue(all(type(p) is int for p in prios))

        custom = compile_tiers(PRESET_TIERS, step=25)
        self.assertEqual(
            [custom.resolve(n) for n in names], [125, 100, 75, 50, 25, 0]
        )
        view: Any = custom.priorities
        with self.assertRaises(TypeError):
            view[TIME_SYNC] = 999
        for bad_tier in ("nonexistent", 123):
            t_any: Any = bad_tier
            with self.assertRaises(UnknownTierError):
                compiled.resolve(t_any)
        self.assertNotIn(123, compiled)

        for bad in (0, -10, True, False, 1.5, "100", None, _IntSubclass(10)):
            s_any: Any = bad
            with self.assertRaises(TierConstraintError):
                compile_tiers(PRESET_TIERS, step=s_any)
            with self.assertRaises(TierConstraintError):
                PriorityTierTable(step=s_any)

    def test_custom_tier_insertion_and_chaining_across_presets(self) -> None:
        """验证可在预设之前、之间、之后插入并串接多个自定义层级且保持等间距。"""
        t = PriorityTierTable(step=10)
        t.register("pre", before=(TIME_SYNC,))
        t.register("buff", after=(DAY_ROLLOVER,), before=(STATE_CALIBRATION,))
        t.register("weather", after=(DAY_ROLLOVER,), before=("buff",))
        t.register("late", after=(GENERAL_REACTIONS,))
        c = t.compile()
        expected = (
            "pre",
            TIME_SYNC,
            DAY_ROLLOVER,
            "weather",
            "buff",
            STATE_CALIBRATION,
            ACTION_CHAIN,
            SUMMARY_CLEANUP,
            GENERAL_REACTIONS,
            "late",
        )
        self.assertEqual(c.ordered_names, expected)
        self.assertEqual(
            [c.resolve(n) for n in c], [90, 80, 70, 60, 50, 40, 30, 20, 10, 0]
        )
        empty = PriorityTierTable(include_presets=False).compile()
        self.assertEqual((empty.ordered_names, len(empty)), ((), 0))

    def test_registration_order_tie_breaking_ignores_lexicographic_name(
        self,
    ) -> None:
        """同锚点无直接约束的自定义层级严格按登记序平手，不受名称字典序影响。"""
        for first, second in (("z_tier", "a_tier"), ("a_tier", "z_tier")):
            t = PriorityTierTable()
            t.register(first, after=(ACTION_CHAIN,), before=(SUMMARY_CLEANUP,))
            t.register(second, after=(ACTION_CHAIN,), before=(SUMMARY_CLEANUP,))
            c = t.compile()
            names = c.ordered_names
            self.assertLess(names.index(first), names.index(second))
            self.assertGreater(c.resolve(first), c.resolve(second))

    def test_idempotent_reregistration_and_duplicate_conflicts(self) -> None:
        """相同声明（含集合等价锚点序）幂等且保原登记序，冲突定义抛 DuplicateTierError。"""
        t = PriorityTierTable()
        s1 = t.register(
            "z_c",
            display_name="甲",
            after=(STATE_CALIBRATION, DAY_ROLLOVER),
            before=(SUMMARY_CLEANUP,),
        )
        t.register("a_c", after=(STATE_CALIBRATION,), before=(SUMMARY_CLEANUP,))
        s2 = t.register(
            "z_c",
            display_name="甲",
            after=(DAY_ROLLOVER, STATE_CALIBRATION, DAY_ROLLOVER),
            before=(SUMMARY_CLEANUP,),
        )
        self.assertEqual(s1, s2)
        ord_names = t.compile().ordered_names
        self.assertEqual(ord_names.index("z_c") + 1, ord_names.index("a_c"))

        aft_pair = (STATE_CALIBRATION, DAY_ROLLOVER)
        conflicts = (
            TierSpec("z_c", "乙", (SUMMARY_CLEANUP,), aft_pair),
            TierSpec("z_c", "甲", (SUMMARY_CLEANUP,), (ACTION_CHAIN,)),
            TierSpec(TIME_SYNC, "改名"),
        )
        for spec in conflicts:
            with self.assertRaises(DuplicateTierError):
                t.register_spec(spec)

        with self.assertRaises(DuplicateTierError):
            compile_tiers((TierSpec("d", "一"), TierSpec("d", "二")))
        same = compile_tiers(
            (
                TierSpec("z", after=(TIME_SYNC,)),
                TierSpec(TIME_SYNC),
                TierSpec("a", after=(TIME_SYNC,)),
                TierSpec("z", after=(TIME_SYNC,)),
            )
        )
        self.assertEqual(same.ordered_names, (TIME_SYNC, "z", "a"))

    def test_validation_errors_for_malformed_specs_and_event_args(self) -> None:
        """自引用、直接矛盾、空或带空白名、裸字符串锚点及非法事件参数均立即报错。"""
        t = PriorityTierTable()
        bad_kw: tuple[dict[str, Any], ...] = (
            {"name": "x", "before": ("x",)},
            {"name": "x", "after": ("x",)},
            {"name": "x", "before_optional": ("x",)},
            {"name": "x", "after_optional": ("x",)},
            {"name": "x", "before": ("a",), "after": ("a",)},
            {"name": "x", "before": ("a",), "after_optional": ("a",)},
            {"name": "x", "before_optional": ("a",), "after": ("a",)},
            {"name": "x", "before_optional": ("a",), "after_optional": ("a",)},
            {"name": ""},
            {"name": " x "},
            {"name": "x", "after": ("",)},
            {"name": "x", "before": (" time_sync",)},
            {"name": "x", "before": TIME_SYNC},
            {"name": "x", "after": b"time_sync"},
            {"name": "x", "display_name": 42},
        )
        for kw in bad_kw:
            with self.assertRaises(TierConstraintError):
                t.register(**kw)
        raw_spec: Any = TierSpec
        with self.assertRaises(TierConstraintError):
            raw_spec("x", before=["time_sync"])
        with self.assertRaises(TierConstraintError):
            raw_spec("x", after="time_sync")
        compiled = compile_tiers(PRESET_TIERS)
        for ev_fn in (compiled.event, tiers_mod.event):
            fn_any: Any = ev_fn
            with mock.patch.object(
                tiers_mod, "DEFAULT_TABLE", PriorityTierTable()
            ):
                with self.assertRaises(ValueError):
                    fn_any(
                        "bad.s", lambda _g: None, tier=TIME_SYNC, scope="other"
                    )
                with self.assertRaises(ValueError):
                    fn_any(
                        "bad.k",
                        lambda _g: None,
                        tier=TIME_SYNC,
                        scope="global",
                        order_key=int,
                    )
                self.assertFalse(tiers_mod.DEFAULT_TABLE.frozen)

    def test_required_and_optional_anchor_semantics(self) -> None:
        """必选锚点缺失抛 MissingTierAnchorError；可选锚点缺失静默忽略、存在时生效。"""
        for spec in (
            TierSpec("x", before=("ghost",)),
            TierSpec("x", after=("ghost",)),
        ):
            t = PriorityTierTable()
            t.register_spec(spec)
            with self.assertRaises(MissingTierAnchorError):
                t.compile()
        t_abs = PriorityTierTable()
        t_abs.register(
            "opt",
            after=(ACTION_CHAIN,),
            before=(SUMMARY_CLEANUP,),
            after_optional=("off_a",),
            before_optional=("off_b",),
        )
        self.assertIn("opt", t_abs.compile())
        t_pre = PriorityTierTable()
        t_pre.register(
            "first",
            after=(ACTION_CHAIN,),
            before=(SUMMARY_CLEANUP,),
            after_optional=("second",),
        )
        t_pre.register(
            "second", after=(ACTION_CHAIN,), before=(SUMMARY_CLEANUP,)
        )
        names = t_pre.compile().ordered_names
        self.assertLess(names.index("second"), names.index("first"))

    def test_cycle_detection_returns_closed_deterministic_cycle(self) -> None:
        """两节点、三节点、跨越预设链与可选锚点环路均抛 TierCycleError 并携带闭合环。"""
        s_ab = (TierSpec("a", before=("b",)), TierSpec("b", before=("a",)))
        s_3 = (
            TierSpec("n1", before=("n2",)),
            TierSpec("n2", before=("n3",)),
            TierSpec("n3", before=("n1",)),
            TierSpec("tail", after=("n2",)),
        )
        br = TierSpec("br", after=(GENERAL_REACTIONS,), before=(TIME_SYNC,))
        s_op = (
            TierSpec("u", before=("v",)),
            TierSpec("v", before_optional=("u",)),
        )
        for presets, specs in (
            (False, s_ab),
            (False, s_3),
            (True, (br,)),
            (False, s_op),
        ):
            t = PriorityTierTable(include_presets=presets)
            for s in specs:
                t.register_spec(s)
            with self.assertRaises(TierCycleError) as ctx:
                t.compile()
            cyc = ctx.exception.cycle
            self.assertGreaterEqual(len(cyc), 3)
            self.assertEqual(cyc[0], cyc[-1])
            self.assertEqual(len(set(cyc[:-1])), len(cyc) - 1)

    def test_freeze_semantics_caching_and_independent_copy(self) -> None:
        """compile 不冻结，resolve/event/freeze 冻结并拦截变更，copy 生成独立未冻结副本。"""
        t = PriorityTierTable(step=50)
        self.assertFalse(t.frozen)
        self.assertEqual((t.step, len(t), len(t.specs())), (50, 6, 6))
        self.assertIn(TIME_SYNC, t)
        self.assertIsNotNone(t.get(TIME_SYNC))
        c1 = t.compile()
        self.assertIs(t.compile(), c1)
        self.assertFalse(t.frozen)
        t.register("extra", after=(TIME_SYNC,), before=(DAY_ROLLOVER,))
        self.assertIsNot(t.compile(), c1)

        broken = t.copy()
        broken.register("bad", before=("missing",))
        with self.assertRaises(MissingTierAnchorError):
            broken.freeze()
        self.assertFalse(broken.frozen)

        with self.assertRaises(UnknownTierError):
            t.resolve("nonexistent")
        t_ev: Any = t.event
        with self.assertRaises(ValueError):
            t_ev("bad.s", lambda _g: None, tier=TIME_SYNC, scope="other")
        mod_ev: Any = tiers_mod.event
        with self.assertRaises(ValueError):
            mod_ev(
                "bad.k", lambda _g: None, tier=TIME_SYNC, order_key=int, tiers=t
            )
        self.assertFalse(t.frozen)

        self.assertEqual(tiers_mod.resolve("extra", tiers=t), 250)
        self.assertTrue(t.frozen)
        t.register("extra", after=(TIME_SYNC,), before=(DAY_ROLLOVER,))
        with self.assertRaises(TierTableFrozenError):
            t.register("too_late", after=(GENERAL_REACTIONS,))
        with self.assertRaises(TierTableFrozenError):
            t.register("extra", display_name="改名", after=(TIME_SYNC,))

        cloned = t.copy()
        self.assertFalse(cloned.frozen)
        self.assertEqual((cloned.step, cloned.specs()), (50, t.specs()))
        cloned.register("after_copy", after=(GENERAL_REACTIONS,))
        self.assertIn("after_copy", cloned.compile())
        self.assertNotIn("after_copy", t)

        with mock.patch.object(tiers_mod, "DEFAULT_TABLE", PriorityTierTable()):
            tiers_mod.register(
                "mid", after=(DAY_ROLLOVER,), before=(STATE_CALIBRATION,)
            )
            tiers_mod.register_spec(
                TierSpec("tail", after=(GENERAL_REACTIONS,))
            )
            d, m, c = (
                tiers_mod.resolve(DAY_ROLLOVER),
                tiers_mod.resolve("mid"),
                tiers_mod.resolve(STATE_CALIBRATION),
            )
            self.assertTrue(d > m > c and tiers_mod.DEFAULT_TABLE.frozen)
            with self.assertRaises(TierTableFrozenError):
                tiers_mod.register("too_late", after=(GENERAL_REACTIONS,))
