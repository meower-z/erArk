"""
可选插件登记表、依赖 DAG 求解与持久化存储快速测试
================================================
覆盖清单校验、未启用插件严格不导入、三态激活与传递前置依赖自动启用、依赖拓扑序求解、
未知依赖与环路及非法层级报错、plugins.json 原子读写与旧版字段兼容，以及无界面零 UI 导入。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

from Script.Modules import backend_load_order, load_order
from Script.Modules.plugins import (
    OptionalPluginSpec,
    PluginActivation,
    PluginKind,
    PluginLoadError,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PluginStore,
    parse_selection,
)
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

HEADLESS_PLUGINS_SCRIPT = """
from types import ModuleType
from Script.Kernel import core
from Script.Modules import backend_load_order, plugins

reg = plugins.PluginRegistry()
reg.register(plugins.OptionalPluginSpec(
    plugin_id="headless_base", display_name="无界面底层",
    kind="infra", modules=("fake.headless.base",),
))
reg.register(plugins.OptionalPluginSpec(
    plugin_id="headless_demo", display_name="无界面插件",
    kind="gameplay", modules=("fake.headless.plugin",),
    dependencies=("headless_base",),
))
mods_by_name = {
    "fake.headless.base": ModuleType("fake.headless.base"),
    "fake.headless.plugin": ModuleType("fake.headless.plugin"),
}
mods = reg.resolve_modules(
    backend_load_order.BACKEND_LOAD_ORDER,
    plugins.PluginSelection(enabled={"headless_demo": True}),
    importer=mods_by_name.__getitem__,
)
core.load(mods)
names = [m.__name__ for m in mods]
payload["topo_tail"] = names[-2:]
payload["loaded_ok"] = len(core.loaded_plugins()) > 2
"""
""" 无界面子进程脚本：验证 Script.Modules.plugins 在零 Tk/UI 环境下完成 DAG 自动启用与 core.load """


def _spec(
    pid: str,
    mod: str | None = None,
    *,
    kind: PluginKind = "gameplay",
    default_enabled: bool = False,
    dependencies: tuple[str, ...] = (),
) -> OptionalPluginSpec:
    return OptionalPluginSpec(
        plugin_id=pid,
        display_name=pid.upper(),
        kind=kind,
        modules=(mod or f"opt.{pid}",),
        default_enabled=default_enabled,
        dependencies=dependencies,
    )


class OptionalPluginRegistryAndStoreTest(FastTestCase):
    """登记表校验、严格延迟导入、DAG 求解与持久化存储测试"""

    def test_registry_validation_and_selection_immutability(self) -> None:
        """校验清单字段检查、重复登记拒绝、注销操作及 PluginSelection 的只读语义"""
        reg = PluginRegistry()
        spec = _spec("alpha", "demo.alpha")
        self.assertIs(reg.register(spec), spec)
        self.assertIs(reg.get("alpha"), spec)
        self.assertEqual(reg.specs(), (spec,))
        with self.assertRaises(ValueError):
            reg.register(spec)
        with self.assertRaises(ValueError):
            reg.register(_spec("alpha_dup_mod", "demo.alpha"))

        invalid_kwargs: list[dict[str, Any]] = [
            {"plugin_id": "", "display_name": "x", "modules": ("m",)},
            {"plugin_id": " a ", "display_name": "x", "modules": ("m",)},
            {"plugin_id": "a", "display_name": "   ", "modules": ("m",)},
            {"plugin_id": "a", "display_name": "x", "modules": ()},
            {"plugin_id": "a", "display_name": "x", "modules": ("m", "m")},
            {"plugin_id": "a", "display_name": "x", "modules": (" m ",)},
            {
                "plugin_id": "a",
                "display_name": "x",
                "kind": "unknown",
                "modules": ("m",),
            },
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "dependencies": ("a",),
            },
            {
                "plugin_id": "a",
                "display_name": "x",
                "modules": ("m",),
                "dependencies": ("b", "b"),
            },
        ]
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    OptionalPluginSpec(**kwargs)

        raw_map = {"alpha": True}
        sel = PluginSelection(enabled=raw_map)
        raw_map["alpha"] = False
        self.assertTrue(sel.is_enabled(spec))
        bad_map: Any = sel.enabled
        with self.assertRaises(TypeError):
            bad_map["alpha"] = False
        self.assertFalse(sel.with_enabled("alpha", False).is_enabled(spec))
        self.assertTrue(sel.is_enabled(spec))
        self.assertTrue(reg.unregister("alpha"))
        self.assertFalse(reg.unregister("alpha"))
        self.assertIsNone(reg.get("alpha"))

    def test_unselected_plugin_is_never_imported_until_enabled(self) -> None:
        """未启用插件在登记、查询与组装期间绝不导入；仅在启用组装时导入，导入失败抛 PluginLoadError"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sentinel = "_opt_plugin_sentinel_lazy_test"
        broken = "_opt_plugin_broken_lazy_test"
        marker = tmpdir / "imported.flag"
        (tmpdir / f"{sentinel}.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ok', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (tmpdir / f"{broken}.py").write_text(
            "raise RuntimeError('broken plugin import')\n", encoding="utf-8"
        )
        sys.path.insert(0, str(tmpdir))
        self.addCleanup(sys.path.remove, str(tmpdir))
        self.addCleanup(sys.modules.pop, sentinel, None)
        self.addCleanup(sys.modules.pop, broken, None)

        reg = PluginRegistry()
        reg.register(_spec("lazy", sentinel))
        reg.register(_spec("broken", broken))
        base_mod = ModuleType("demo.base")

        disabled = PluginSelection(enabled={"lazy": False, "broken": False})
        self.assertEqual(len(reg.specs()), 2)
        self.assertEqual(
            reg.resolve_modules((base_mod,), disabled), (base_mod,)
        )
        self.assertFalse(marker.exists())
        self.assertNotIn(sentinel, sys.modules)
        self.assertNotIn(broken, sys.modules)

        resolved = reg.resolve_modules(
            (base_mod,), disabled.with_enabled("lazy", True)
        )
        self.assertTrue(marker.exists())
        self.assertIn(sentinel, sys.modules)
        self.assertEqual(
            (resolved[0], resolved[1].__name__), (base_mod, sentinel)
        )

        with self.assertRaises(PluginLoadError) as ctx:
            reg.resolve_modules(
                (base_mod,), disabled.with_enabled("broken", True)
            )
        self.assertEqual(ctx.exception.plugin_id, "broken")
        self.assertEqual(ctx.exception.module_name, broken)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_dag_auto_enables_transitive_deps_and_toposorts_with_tiebreak(
        self,
    ) -> None:
        """验证三态激活、传递前置依赖自动启用、级联禁用与按依赖拓扑序（同级按 id）排序"""
        reg = PluginRegistry()
        reg.register_always_on("core_infra", kind="infra")
        reg.register(
            _spec("canteen", kind="gameplay", dependencies=("hunger",))
        )
        reg.register(
            _spec(
                "hunger",
                kind="gameplay",
                dependencies=("clock_beat", "core_infra"),
            )
        )
        reg.register(_spec("clock_beat", kind="infra"))
        reg.register(_spec("zebra", kind="gameplay"))
        reg.register(_spec("alpha", kind="tool"))

        sel = PluginSelection(
            enabled={"canteen": True, "hunger": False, "zebra": True}
        )
        activations = reg.resolve_activations(sel)
        self.assertEqual(
            activations["canteen"],
            PluginActivation("canteen", "explicit_on", ()),
        )
        self.assertEqual(
            activations["hunger"],
            PluginActivation("hunger", "auto_on", ("canteen",)),
        )
        self.assertEqual(
            activations["clock_beat"],
            PluginActivation("clock_beat", "auto_on", ("canteen", "hunger")),
        )
        self.assertEqual(
            activations["zebra"],
            PluginActivation("zebra", "explicit_on", ()),
        )
        self.assertEqual(
            activations["alpha"],
            PluginActivation("alpha", "off", ()),
        )

        enabled_ids = [s.plugin_id for s in reg.enabled_specs(sel)]
        self.assertEqual(
            enabled_ids, ["clock_beat", "hunger", "canteen", "zebra"]
        )

        base = tuple(m.__name__ for m in backend_load_order.BACKEND_LOAD_ORDER)
        outer = tuple(
            m.__name__ for m in backend_load_order.OUTER_BACKEND_ORDER
        )
        planned = reg.plan_order(base, sel, outer_modules=outer)
        split = len(base) - len(outer)
        self.assertEqual(
            planned[split : split + 4],
            ("opt.clock_beat", "opt.hunger", "opt.canteen", "opt.zebra"),
        )
        self.assertEqual(planned[split + 4 :], outer)

        full_base = tuple(m.__name__ for m in load_order.LOAD_ORDER)
        full_planned = reg.plan_order(full_base, sel, outer_modules=outer)
        full_split = len(full_base) - len(outer)
        self.assertEqual(
            full_planned[full_split : full_split + 4],
            ("opt.clock_beat", "opt.hunger", "opt.canteen", "opt.zebra"),
        )
        self.assertEqual(full_planned[full_split + 4 :], outer)

        cascaded = reg.disable_with_dependents(sel, "clock_beat")
        self.assertEqual(
            [s.plugin_id for s in reg.enabled_specs(cascaded)], ["zebra"]
        )

        off_canteen = sel.with_enabled("canteen", False)
        self.assertEqual(
            [s.plugin_id for s in reg.enabled_specs(off_canteen)], ["zebra"]
        )

    def test_dag_rejects_missing_dep_cycle_illegal_kind_and_base_overlap(
        self,
    ) -> None:
        """未知依赖、环路、infra->gameplay 反向依赖与基础模块重叠均立即抛 PluginOrderError"""
        base = tuple(m.__name__ for m in backend_load_order.BACKEND_LOAD_ORDER)

        missing = PluginRegistry()
        missing.register(_spec("orphan", dependencies=("ghost_dep",)))
        with self.assertRaises(PluginOrderError):
            missing.resolve_activations(PluginSelection())
        with self.assertRaises(PluginOrderError):
            missing.enabled_specs(PluginSelection(enabled={"orphan": True}))

        cyc = PluginRegistry()
        cyc.register(_spec("c1", dependencies=("c2",)))
        cyc.register(_spec("c2", dependencies=("c1",)))
        with self.assertRaises(PluginOrderError):
            cyc.plan_order(
                base, PluginSelection(enabled={"c1": True, "c2": True})
            )

        bad_layer = PluginRegistry()
        bad_layer.register(_spec("gp", kind="gameplay"))
        bad_layer.register(_spec("inf", kind="infra", dependencies=("gp",)))
        with self.assertRaises(PluginOrderError):
            bad_layer.resolve_activations(PluginSelection())

        dup_base = PluginRegistry()
        dup_base.register(_spec("overlap", "Script.Modules.save_load.reset"))
        with self.assertRaises(PluginOrderError):
            dup_base.plan_order(
                base, PluginSelection(enabled={"overlap": True})
            )

        bad_outer = PluginRegistry()
        bad_outer.register(_spec("ok", "opt.ok"))
        with self.assertRaises(PluginOrderError):
            bad_outer.plan_order(
                base,
                PluginSelection(enabled={"ok": True}),
                outer_modules=("Script.Modules.save_load.autosave",),
            )

    def test_store_persistence_legacy_order_ignored_corruption_and_reset(
        self,
    ) -> None:
        """验证原子持久化往返、无临时文件残留、忽略旧版 order 字段、损坏容错与重置"""
        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store_path = tmpdir / "plugins.json"
        store = PluginStore(store_path)

        self.assertEqual(store.load(), PluginSelection())
        sel = PluginSelection(enabled={"a": True, "ghost_old": False})
        store.save(sel)
        self.assertEqual([p.name for p in tmpdir.iterdir()], ["plugins.json"])
        mtime_first = store_path.stat().st_mtime_ns
        store.save(sel)
        self.assertEqual(store_path.stat().st_mtime_ns, mtime_first)

        reloaded = PluginStore(store_path).load()
        self.assertEqual(
            dict(reloaded.enabled), {"a": True, "ghost_old": False}
        )

        reg = PluginRegistry()
        spec_a = reg.register(_spec("a"))
        spec_b = reg.register(_spec("b", default_enabled=True))
        self.assertTrue(reloaded.is_enabled(spec_a))
        self.assertTrue(reloaded.is_enabled(spec_b))

        store_path.write_text("{corrupt json", encoding="utf-8")
        self.assertEqual(PluginStore(store_path).load(), PluginSelection())
        self.assertEqual(
            parse_selection(
                {
                    "version": 1,
                    "enabled": {"ok": True, "int_bad": 1, "  ": False},
                    "order": ["ok", "next"],
                }
            ),
            PluginSelection(enabled={"ok": True}),
        )
        self.assertEqual(
            parse_selection(["not", "a", "dict"]), PluginSelection()
        )

        store.reset()
        self.assertEqual(
            json.loads(store_path.read_text(encoding="utf-8")),
            {"version": 1, "enabled": {}},
        )

    def test_headless_subprocess_imports_no_ui_or_tk(self) -> None:
        """无界面子进程导入 Script.Modules.plugins 并按 DAG 组装 BACKEND_LOAD_ORDER 时零 UI/Tk 导入"""
        child = run_ui_free(HEADLESS_PLUGINS_SCRIPT)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload,
            {
                "topo_tail": ["fake.headless.base", "fake.headless.plugin"],
                "loaded_ok": True,
            },
        )
