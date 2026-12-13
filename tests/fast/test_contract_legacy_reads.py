"""
契约过渡态 legacy_reads 边界读与会话挂载快速测试
================================================
覆盖 SyntheticView/SyntheticTriggerView、外层遗留写入下五类存储与名册变更的
pre-write 边界读隔离、ContractRuntime 全入口校验与原子挂载，以及 PluginSession
从 plugin.toml 清单透传 legacy_reads 与失败回滚保留语义。
"""

from __future__ import annotations

import itertools
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from typing import Any, cast

from Script.Kernel import _world_boundary, contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from Script.Modules.plugins import (
    MANIFEST_FILENAME,
    ManifestCatalog,
    PluginRegistry,
    PluginSelection,
    PluginSession,
    PluginStore,
    register_discovered_plugins,
)
from Script.Modules.save_load import plugin_migrations as saves
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy

_serial = itertools.count()


def _toy_module(prefix: str) -> ModuleType:
    mod = ModuleType(f"tests.fast.{prefix}_{next(_serial)}")
    sys.modules[mod.__name__] = mod
    return mod


def _fresh_game(clock: int = 10, chars: tuple[str, ...] = ("1",)) -> GameState:
    return GameState(
        clock,
        core.EMPTY_CHARACTERS.update(
            {
                who: Character(
                    Action(
                        who,
                        core.idle.name,
                        None,
                        clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    ),
                    core.EMPTY_DATA,
                )
                for who in chars
            }
        ),
        core.EMPTY_DATA,
    )


class ContractLegacyReadsTest(FastTestCase):
    """验证 legacy_reads 在合成视图、边界视图、运行时各入口与会话挂载上的约束"""

    def tearDown(self) -> None:
        contract.set_strict_watch(False)
        contract.unmount_plugins()
        super().tearDown()

    def test_synthetic_view_and_trigger_enforce_legacy_reads_and_watch(
        self,
    ) -> None:
        """SyntheticView 与 SyntheticTriggerView 强制校验 legacy_reads、默认值与 watch"""
        sv = contract.SyntheticView(
            clock=60,
            plugin_id="hunger",
            characters={
                "1": {
                    "body.needs": {"hit": 500, "mana": 300},
                    "legacy.explicit_none": None,
                }
            },
            globals_={"base.shops_open": ("1", "2")},
            legacy_reads=(
                "body.needs",
                "base.shops_open",
                "legacy.explicit_none",
                "legacy.absent",
            ),
        )
        self.assertEqual(
            sv.read_legacy("body.needs", "1"),
            core.frozen_data({"hit": 500, "mana": 300}),
        )
        self.assertEqual(sv.read_legacy("base.shops_open"), ("1", "2"))
        self.assertIsNone(
            sv.read_legacy("legacy.explicit_none", "1", default=99)
        )
        self.assertIsNone(sv.read_legacy("legacy.absent", "1"))
        self.assertEqual(sv.read_legacy("legacy.absent", "1", default=42), 42)
        self.assertEqual(
            sv.read_legacy("legacy.absent", default="fallback"), "fallback"
        )

        with self.assertRaises(KeyError):
            sv.read_legacy("body.needs", "missing")
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            sv.read_legacy("activity.behavior", "1")
        with self.assertRaises(TypeError):
            sv.read_legacy(cast(Any, 123), "1")
        with self.assertRaises(ValueError):
            sv.read_legacy(" body.needs ", "1")
        with self.assertRaises(TypeError):
            sv.read_legacy("body.needs", cast(Any, 1))

        with self.assertRaises(TypeError):
            contract.SyntheticView(legacy_reads="body.needs")
        with self.assertRaises(ValueError):
            contract.SyntheticView(legacy_reads=("",))
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.SyntheticView(
                characters={"1": {"body.needs": {"hit": 1}}}
            ).read_legacy("body.needs", "1")

        tv = sv.as_trigger(watch=("body.needs",), strict_watch=True)
        self.assertEqual(
            tv.read_legacy("body.needs", "1"),
            core.frozen_data({"hit": 500, "mana": 300}),
        )
        with self.assertRaises(contract.UndeclaredWatchError):
            tv.read_legacy("base.shops_open")
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            tv.read_legacy("activity.behavior", "1")

        tv_relaxed = sv.as_trigger(watch=(), strict_watch=False)
        self.assertEqual(tv_relaxed.read_legacy("base.shops_open"), ("1", "2"))
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            tv_relaxed.read_legacy("activity.behavior", "1")

    def test_pre_write_boundary_isolates_all_table_shapes_and_roster(
        self,
    ) -> None:
        """外层遗留钩子改写五类表与名册后，View.read_legacy 仍读步前边界且区分显式 None"""
        tag = f"leg_{next(_serial)}"
        k_scalar = f"{tag}.scalar"
        k_none = f"{tag}.none_scalar"
        k_struct = f"{tag}.struct"
        k_struct_abs = f"{tag}.struct_abs"
        k_family = f"{tag}.family"
        k_bag = f"{tag}.bag"
        k_extra = f"{tag}.extra"
        k_extra_none = f"{tag}.extra_none"
        all_keys = (
            k_scalar,
            k_none,
            k_struct,
            k_struct_abs,
            k_family,
            k_bag,
            k_extra,
            k_extra_none,
        )

        reg = schema.default_schema()
        reg.declare_scalar(k_scalar, "character", schema.Int(0))
        reg.declare_scalar(k_none, "global", schema.Time(None))
        reg.declare_struct(
            k_struct,
            "character",
            {"hit": schema.Int(0), "mana": schema.Int(0)},
        )
        reg.declare_struct(
            k_struct_abs,
            "character",
            {"flag": schema.Int(0)},
        )
        reg.declare_family(k_family, "character", schema.Int(0))
        reg.declare_bag(k_bag, "global")
        for key in (
            k_scalar,
            k_none,
            k_struct,
            k_struct_abs,
            k_family,
            k_bag,
        ):
            self.addCleanup(reg.unregister, key)

        p = contract.Plugin("legacy_boundary_demo")
        observed: dict[str, Any] = {}
        held: list[contract.View] = []

        def start_probe(view: contract.View, act: Action) -> contract.Changes:
            observed["scalar"] = view.read_legacy(k_scalar, "1")
            observed["none_scalar"] = view.read_legacy(k_none, default=99)
            observed["struct"] = view.read_legacy(k_struct, "1")
            observed["struct_abs"] = view.read_legacy(
                k_struct_abs, "1", default="absent"
            )
            observed["family"] = view.read_legacy(k_family, "1")
            observed["bag"] = view.read_legacy(k_bag)
            observed["extra"] = view.read_legacy(k_extra, "1")
            observed["extra_none"] = view.read_legacy(
                k_extra_none, "1", default=77
            )
            observed["removed_char"] = view.read_legacy(k_scalar, "2")
            try:
                view.read_legacy(k_scalar, "3")
                observed["added_char"] = "unexpected"
            except KeyError:
                observed["added_char"] = "missing"
            held.append(view)
            return ()

        p.action("probe", start=start_probe)
        toy = _toy_module("legacy_outer_mutate")

        def pick_probe(who: str) -> core.Intercept[Action]:
            return core.Intercept(
                Action(who, "legacy_boundary_demo.probe", None, core.clock(), 5)
            )

        def outer_mutate(act: Action) -> tuple[Action]:
            w = core.world()
            w.set_table("1", k_scalar, 999)
            w.set_table(None, k_none, 888)
            w.set_struct_field("1", k_struct, "hit", 999)
            w.set_struct_field("1", k_struct_abs, "flag", 1)
            w.set_family_entry("1", k_family, "k", 999)
            w.set_table(None, k_bag, {"mutated": True})
            w.set_table("1", k_extra, "mutated")
            w.set_table("1", k_extra_none, "not_none")
            if w.has_character("2"):
                w.remove_character("2")
            if not w.has_character("3"):
                w.add_character(
                    "3",
                    Action(
                        "3",
                        core.idle.name,
                        None,
                        w.clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    ),
                )
                w.set_table("3", k_scalar, 333)
            return (act,)

        pick_probe.__module__ = toy.__name__
        outer_mutate.__module__ = toy.__name__
        core.input_hook(core.pick_next_action)(pick_probe)
        core.input_hook(core.start_action)(outer_mutate)

        core.load((toy,))
        contract.mount_plugins((p,), legacy_reads={p.id: all_keys})
        core.reset_state(_fresh_game(clock=20, chars=("1", "2")))
        w = core.world()
        w.set_table("1", k_scalar, 11)
        w.set_table("2", k_scalar, 22)
        w.set_table(None, k_none, None)
        w.set_table("1", k_struct, {"hit": 50, "mana": 60})
        w.set_family_entry("1", k_family, "k", 7)
        w.set_table(None, k_bag, {"ok": 1})
        w.set_table("1", k_extra, "orig")
        w.set_table("1", k_extra_none, None)

        b_frozen = _world_boundary.Boundary(w, w.to_game_state())
        v_frozen = contract.View(
            w, b_frozen, sub=0, plugin_id=p.id, legacy_reads=all_keys
        )
        self.assertIsNone(v_frozen.read_legacy(k_none, default=99))
        self.assertIsNone(v_frozen.read_legacy(k_extra_none, "1", default=77))
        self.assertEqual(
            v_frozen.read_legacy(k_struct_abs, "1", default="absent"), "absent"
        )

        core.step()
        self.assertEqual(observed["scalar"], 11)
        self.assertIsNone(observed["none_scalar"])
        self.assertEqual(
            observed["struct"], core.frozen_data({"hit": 50, "mana": 60})
        )
        self.assertEqual(observed["struct_abs"], "absent")
        self.assertEqual(observed["family"], core.frozen_data({"k": 7}))
        self.assertEqual(observed["bag"], core.frozen_data({"ok": 1}))
        self.assertEqual(observed["extra"], "orig")
        self.assertIsNone(observed["extra_none"])
        self.assertEqual(observed["removed_char"], 22)
        self.assertEqual(observed["added_char"], "missing")
        with self.assertRaises(contract.StaleViewError):
            held[0].read_legacy(k_scalar, "1")

    def test_runtime_enforces_legacy_reads_across_all_entrypoints(self) -> None:
        """运行时在 view、command、event、index、time_elapse 与 adopt 全入口隔离校验"""
        p1 = contract.Plugin("reader_a")
        p2 = contract.Plugin("reader_b")
        out = p1.global_field("out", contract.ValueKind.INT, 0)
        adopted = p1.global_field("adopted", contract.ValueKind.INT, 0)
        elapse_seen: list[Any] = []

        p1.command(
            "copy",
            lambda view, _args: (
                out.set(cast(int, view.read_legacy("legacy.a", default=0))),
            ),
        )
        idx = p1.index(
            "leg_idx",
            sources=("legacy.a",),
            build=lambda view: view.read_legacy("legacy.a", default=0),
        )

        def adopt(view: contract.BaseView) -> contract.Changes:
            return (adopted.set(view.read_legacy("legacy.a", default=0)),)

        p1.on_time_elapse(
            lambda view, _s, _e: (
                elapse_seen.append(view.read_legacy("legacy.a", default=0))
                or ()
            )
        )
        p1.event(
            "watch_leg",
            watch=(out, "legacy.a"),
            trigger=lambda tv: (
                "hit"
                if tv.read_legacy("legacy.a", default=0) == 5
                and tv.get(out) != 50
                else None
            ),
            handler=lambda view, _d: (
                out.set(
                    cast(int, view.read_legacy("legacy.a", default=0)) * 10
                ),
            ),
        )
        p2.event(
            "bad_watch",
            watch=("legacy.a",),
            trigger=lambda tv: tv.read_legacy("legacy.a", default=0),
            handler=lambda view, _d: (),
        )

        core.load(())
        contract.mount_plugins((p1,), legacy_reads={"reader_a": ("legacy.a",)})
        self.assertEqual(
            contract.legacy_reads_of("reader_a"), frozenset({"legacy.a"})
        )

        with self.assertRaises(ValueError):
            contract.mount_plugins((p1,), legacy_reads={"ghost": ("legacy.a",)})
        with self.assertRaises(TypeError):
            contract.mount_plugins((p1,), legacy_reads=cast(Any, ["legacy.a"]))
        with self.assertRaises(TypeError):
            contract.mount_plugins((p1,), legacy_reads={"reader_a": "legacy.a"})
        self.assertEqual(contract.active_plugins(), (p1,))
        self.assertEqual(
            contract.legacy_reads_of("reader_a"), frozenset({"legacy.a"})
        )

        core.reset_state(_fresh_game(clock=0, chars=("1",)))
        w = core.world()
        w.set_table(None, "legacy.a", 3)
        w.set_table(None, "legacy.b", 9)

        self.assertEqual(contract.view("reader_a").read_legacy("legacy.a"), 3)
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.view("reader_a").read_legacy("legacy.b")
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.view("").read_legacy("legacy.a")

        contract.run_command("reader_a.copy")
        self.assertEqual(w.get_table(None, out.key), 3)
        contract.refresh_indexes(w, force_rebuild=True)
        self.assertEqual(w.get_index(idx.key), 3)
        contract.verify_index_parity(w)
        saves.run_claim_and_adopt(w, {p1: saves.Migration(adopts=(adopt,))})
        self.assertEqual(w.get_table(None, adopted.key), 3)

        contract.set_strict_watch(True)
        w.set_table(None, "legacy.a", 5)
        core.step()
        self.assertEqual(w.get_table(None, out.key), 50)
        self.assertEqual(w.get_index(idx.key), 5)

        w.set_table(None, "legacy.a", 6)
        core.step()
        core.step()
        self.assertEqual(elapse_seen, [6])

        p_unwatched = contract.Plugin("unwatched_leg")
        p_unwatched.event(
            "miss_watch",
            watch=(contract.CLOCK,),
            trigger=lambda tv: tv.read_legacy("legacy.a", default=0),
            handler=lambda view, _d: (),
        )
        contract.mount_plugins(
            (p_unwatched,), legacy_reads={"unwatched_leg": ("legacy.a",)}
        )
        core.reset_state(_fresh_game())
        with self.assertRaises(contract.UndeclaredWatchError):
            core.step()

        contract.mount_plugins(
            (p1, p2), legacy_reads={"reader_a": ("legacy.a",)}
        )
        self.assertEqual(contract.legacy_reads_of("reader_b"), frozenset())
        core.reset_state(_fresh_game())
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.view("reader_b").read_legacy("legacy.a")
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            core.step()

        contract.unmount_plugins()
        self.assertEqual(contract.legacy_reads_of("reader_a"), frozenset())

    def test_plugin_session_wires_manifest_legacy_reads_and_preserves_rollback(
        self,
    ) -> None:
        """PluginSession 将清单 legacy_reads 透传至挂载运行时，并在切入失败回滚时保留"""
        base = Toy()
        mod_a = _toy_module("session_leg_a")
        mod_b = _toy_module("session_leg_b")
        mod_boom = Toy()
        plugin_a = contract.Plugin("sess_leg_a")
        plugin_b = contract.Plugin("sess_leg_b")
        cast(Any, mod_a).PLUGIN = plugin_a
        cast(Any, mod_b).PLUGIN = plugin_b

        def boom_load() -> None:
            raise RuntimeError("boom on load")

        mod_boom.on_load(boom_load)

        tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdir = tmpdir / "plugins"

        def write_manifest(pid: str, text: str) -> None:
            folder = pdir / pid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / MANIFEST_FILENAME).write_text(text, encoding="utf-8")

        write_manifest(
            "sess_leg_a",
            'id = "sess_leg_a"\nkind = "gameplay"\nversion = "0.1.0"\n'
            'display_name = "A"\ndefault_enabled = true\n'
            'legacy_reads = ["legacy.shared", "legacy.chara"]\n'
            f'[python]\npackage = "{mod_a.__name__}"\n'
            f'entry = "{mod_a.__name__}:PLUGIN"\n',
        )
        write_manifest(
            "sess_leg_b",
            'id = "sess_leg_b"\nkind = "gameplay"\nversion = "0.1.0"\n'
            'display_name = "B"\ndefault_enabled = true\n'
            f'[python]\npackage = "{mod_b.__name__}"\n'
            f'entry = "{mod_b.__name__}:PLUGIN"\n',
        )
        write_manifest(
            "sess_leg_boom",
            'id = "sess_leg_boom"\nkind = "gameplay"\nversion = "0.1.0"\n'
            'display_name = "Boom"\n'
            f'[python]\npackage = "{mod_boom.module.__name__}"\n'
            f'[python.optional]\nmodules = ["{mod_boom.module.__name__}"]\n'
            "default_enabled = false\n",
        )

        store = PluginStore(tmpdir / "plugins.json")
        reg = PluginRegistry()
        cat = ManifestCatalog()
        register_discovered_plugins(pdir, reg, catalog=cat, strict=True)
        session = PluginSession(registry=reg, store=store, catalog=cat)

        sel_on = PluginSelection(
            enabled={"sess_leg_a": True, "sess_leg_b": True}
        )
        session.enter_session((base.module,), selection=sel_on)
        self.assertEqual(
            contract.legacy_reads_of("sess_leg_a"),
            frozenset({"legacy.shared", "legacy.chara"}),
        )
        self.assertEqual(contract.legacy_reads_of("sess_leg_b"), frozenset())

        core.reset_state(_fresh_game(chars=("1",)))
        core.world().set_table(None, "legacy.shared", 42)
        core.world().set_table("1", "legacy.chara", 99)
        self.assertEqual(
            contract.view("sess_leg_a").read_legacy("legacy.shared"), 42
        )
        self.assertEqual(
            contract.view("sess_leg_a").read_legacy("legacy.chara", "1"), 99
        )
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.view("sess_leg_a").read_legacy("legacy.secret")
        with self.assertRaises(contract.UndeclaredLegacyReadError):
            contract.view("sess_leg_b").read_legacy("legacy.shared")

        sel_fail = PluginSelection(
            enabled={
                "sess_leg_a": True,
                "sess_leg_b": False,
                "sess_leg_boom": True,
            }
        )
        with self.assertRaisesRegex(RuntimeError, "boom on load"):
            session.enter_session((base.module,), selection=sel_fail)
        self.assertEqual(contract.active_plugins(), (plugin_a,))
        self.assertEqual(
            contract.legacy_reads_of("sess_leg_a"),
            frozenset({"legacy.shared", "legacy.chara"}),
        )
        self.assertEqual(
            contract.view("sess_leg_a").read_legacy("legacy.shared"), 42
        )

        session.leave_session((base.module,))
        self.assertEqual(contract.legacy_reads_of("sess_leg_a"), frozenset())
