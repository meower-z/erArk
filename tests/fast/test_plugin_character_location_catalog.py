"""
静态地点目录子模块（plugins.character_location._catalog）核心契约测试
====================================================================
覆盖 LocationSpec/LocationMeta 不可变校验与哈希、LocationCatalog 登记/原子批量/冻结/快照、
O(1) 正向与区域/标签反向索引、显式快照配对容量与区域纯函数查询，
以及零图拓扑/零 working_buffer/零 expr_symbols 强依赖契约。
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import FrozenInstanceError
from pathlib import Path
import subprocess
import sys
from typing import Any
from unittest import mock

from Script.Kernel import core
from Script.Modules.plugins import discover_plugins
from plugins import character_location
from plugins.character_location import (
    EMPTY_CATALOG,
    LOCATION_KEY,
    CatalogFrozenError,
    DuplicateLocationError,
    LocationCatalog,
    LocationCatalogError,
    LocationMeta,
    LocationSpec,
)
from plugins.character_location import _index as index_mod
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def build_sample_catalog(*, frozen: bool = True) -> LocationCatalog:
    """构造覆盖区域、多标签、有限/无限/零容量与嵌套属性的通用测试地点目录。"""
    specs = (
        LocationSpec(
            "dorm_101",
            "west_wing",
            frozenset(("dorm", "indoor", "private")),
            2,
            {"floor": 1, "flags": {"quiet": True}},
        ),
        LocationSpec("dorm_102", "west_wing", frozenset(("dorm", "indoor")), 1),
        LocationSpec(
            "canteen", "central", frozenset(("canteen", "indoor", "public"))
        ),
        LocationSpec(
            "restroom_a", "central", frozenset(("restroom", "indoor")), 1
        ),
        LocationSpec("locked_vault", "basement", frozenset(("restricted",)), 0),
        LocationSpec("courtyard", None, frozenset(("outdoor", "public"))),
    )
    return LocationCatalog(specs, frozen=frozen)


class CharacterLocationCatalogTest(KernelTestCase):
    """验证静态地点目录元数据、反向索引、纯快照配对查询与零依赖解耦契约。"""

    def test_location_spec_immutability_normalization_and_validation(
        self,
    ) -> None:
        """验证 LocationSpec/LocationMeta 归一化、深层不可变、可哈希与边界参数校验。"""
        self.assertIs(LocationMeta, LocationSpec)

        class _StrSub(str):
            pass

        class _IntSub(int):
            pass

        raw_attrs: dict[str, Any] = {
            "floor": 2,
            "nested": {"quiet": True, "slots": [1, 2]},
        }
        spec = LocationSpec(
            location_id=_StrSub("dorm_201"),
            region=_StrSub("north_wing"),
            tags=frozenset((_StrSub("dorm"), "indoor")),
            capacity=_IntSub(3),
            attributes=raw_attrs,
        )
        raw_attrs["floor"] = 999
        raw_attrs["nested"]["quiet"] = False
        raw_attrs["nested"]["slots"].append(3)

        self.assertIs(type(spec.location_id), str)
        self.assertEqual(spec.location_id, "dorm_201")
        self.assertIs(type(spec.region), str)
        self.assertEqual(spec.region, "north_wing")
        self.assertEqual(spec.tags, frozenset(("dorm", "indoor")))
        self.assertTrue(all(type(t) is str for t in spec.tags))
        self.assertIs(type(spec.capacity), int)
        self.assertEqual(spec.capacity, 3)
        self.assertEqual(spec.attr("floor"), 2)
        nested = spec.attr("nested")
        self.assertIsInstance(nested, Mapping)
        assert isinstance(nested, Mapping)
        self.assertEqual(dict(nested), {"quiet": True, "slots": (1, 2)})
        self.assertEqual(spec.attr("missing", "fallback"), "fallback")
        self.assertTrue(spec.has_tag("dorm"))
        self.assertFalse(spec.has_tag("canteen"))

        self.assertIn(spec, {spec})
        same_spec = LocationMeta(
            "dorm_201",
            "north_wing",
            frozenset(("indoor", "dorm")),
            3,
            {"floor": 2, "nested": {"quiet": True, "slots": (1, 2)}},
        )
        self.assertEqual(hash(spec), hash(same_spec))

        mut_spec: Any = spec
        with self.assertRaises(FrozenInstanceError):
            mut_spec.capacity = 9
        bad_attrs: Any = spec.attributes
        with self.assertRaises(TypeError):
            bad_attrs["floor"] = 5

        bad_any: Any = 123
        bad_tag_str: Any = "dorm"
        invalid_specs: tuple[tuple[type[Exception], dict[str, Any]], ...] = (
            (ValueError, {"location_id": ""}),
            (TypeError, {"location_id": bad_any}),
            (ValueError, {"location_id": "room", "region": ""}),
            (TypeError, {"location_id": "room", "region": bad_any}),
            (TypeError, {"location_id": "room", "tags": bad_any}),
            (TypeError, {"location_id": "room", "tags": bad_tag_str}),
            (ValueError, {"location_id": "room", "tags": frozenset(("",))}),
            (TypeError, {"location_id": "room", "capacity": True}),
            (TypeError, {"location_id": "room", "capacity": bad_tag_str}),
            (ValueError, {"location_id": "room", "capacity": -1}),
            (TypeError, {"location_id": "room", "attributes": bad_any}),
            (ValueError, {"location_id": "room", "attributes": {"": 1}}),
            (TypeError, {"location_id": "room", "attributes": {"k": object()}}),
        )
        for exc_type, kwargs in invalid_specs:
            with self.assertRaises(exc_type):
                LocationSpec(**kwargs)

    def test_catalog_registration_atomicity_freeze_snapshot_and_reverse_indexes(
        self,
    ) -> None:
        """验证登记原子性、freeze/snapshot/copy 生命周期及 O(1) 正反向索引检索。"""
        cat = build_sample_catalog(frozen=False)
        self.assertFalse(cat.is_frozen)
        self.assertEqual(len(cat), 6)
        self.assertTrue(bool(cat))
        self.assertFalse(bool(EMPTY_CATALOG))
        self.assertTrue(EMPTY_CATALOG.is_frozen)

        with self.assertRaises(DuplicateLocationError):
            cat.register("dorm_101", region="other")
        self.assertTrue(
            issubclass(DuplicateLocationError, LocationCatalogError)
        )
        self.assertTrue(issubclass(CatalogFrozenError, LocationCatalogError))

        for bad_batch in (
            (LocationSpec("new_a"), LocationSpec("dorm_101")),
            (LocationSpec("dup_local"), LocationSpec("dup_local")),
        ):
            with self.assertRaises(DuplicateLocationError):
                cat.register_many(bad_batch)
        self.assertNotIn("new_a", cat)
        self.assertNotIn("dup_local", cat)

        snap = cat.snapshot()
        self.assertTrue(snap.is_frozen)
        self.assertIs(snap.snapshot(), snap)
        self.assertFalse(cat.is_frozen)
        cat.register("garden", region="outdoor_zone", tags=("outdoor", "quiet"))
        self.assertIn("garden", cat)
        self.assertNotIn("garden", snap)
        self.assertEqual(
            cat.locations_with_tag("outdoor"), ("courtyard", "garden")
        )
        self.assertEqual(snap.locations_with_tag("outdoor"), ("courtyard",))

        self.assertIs(cat.freeze(), cat)
        self.assertIs(cat.freeze(), cat)
        self.assertTrue(cat.is_frozen)
        with self.assertRaises(CatalogFrozenError):
            cat.register("after_freeze")
        with self.assertRaises(CatalogFrozenError):
            cat.register_spec(LocationSpec("after_freeze"))
        with self.assertRaises(CatalogFrozenError):
            cat.register_many((LocationSpec("after_freeze"),))

        cloned = cat.copy()
        self.assertFalse(cloned.is_frozen)
        self.assertEqual(cloned, cat)
        cloned.register("annex", region="west_wing", tags=("indoor",))
        self.assertNotEqual(cloned, cat)

        from_specs = LocationCatalog.from_specs(reversed(snap.specs()))
        self.assertTrue(from_specs.is_frozen)
        self.assertEqual(from_specs, snap)
        expected_ids = (
            "canteen",
            "courtyard",
            "dorm_101",
            "dorm_102",
            "locked_vault",
            "restroom_a",
        )
        self.assertEqual(tuple(from_specs), expected_ids)
        self.assertEqual(
            from_specs.regions(), ("basement", "central", "west_wing")
        )
        expected_tags = (
            "canteen",
            "dorm",
            "indoor",
            "outdoor",
            "private",
            "public",
            "restricted",
            "restroom",
        )
        self.assertEqual(from_specs.tags(), expected_tags)
        for reg, exp in (
            ("west_wing", ("dorm_101", "dorm_102")),
            ("central", ("canteen", "restroom_a")),
            ("unknown", ()),
            ("", ()),
        ):
            self.assertEqual(from_specs.locations_in_region(reg), exp)
        self.assertEqual(
            from_specs.locations_with_tag("dorm"), ("dorm_101", "dorm_102")
        )
        for req_tags, exp in (
            (("indoor", "dorm"), ("dorm_101", "dorm_102")),
            (("indoor", "private"), ("dorm_101",)),
            (("indoor", "outdoor"), ()),
            ((), expected_ids),
        ):
            self.assertEqual(from_specs.locations_with_all_tags(req_tags), exp)
        self.assertEqual(
            from_specs.locations_with_any_tag(("restroom", "restricted")),
            ("locked_vault", "restroom_a"),
        )
        self.assertEqual(from_specs.locations_with_any_tag(()), ())
        for loc, exp_reg in (
            ("dorm_101", "west_wing"),
            ("courtyard", None),
            ("missing", None),
            (None, None),
        ):
            self.assertEqual(from_specs.region_of(loc), exp_reg)
        for loc, tag, exp in (
            ("canteen", "canteen", True),
            ("canteen", "dorm", False),
            ("missing", "dorm", False),
            (None, "dorm", False),
        ):
            self.assertEqual(from_specs.has_tag(loc, tag), exp)
        self.assertEqual(from_specs.tags_of("missing"), frozenset())
        self.assertEqual(
            from_specs.sorted_tags_of("dorm_101"), ("dorm", "indoor", "private")
        )
        self.assertIsNone(from_specs.capacity_of("canteen"))
        self.assertEqual(from_specs.capacity_of("dorm_101"), 2)
        self.assertEqual(from_specs.attributes_of("dorm_101")["floor"], 1)
        self.assertEqual(dict(from_specs.attributes_of("missing")), {})
        with self.assertRaises(KeyError):
            _ = from_specs["missing"]

    def test_snapshot_paired_capacity_and_region_helpers_stay_pure(
        self,
    ) -> None:
        """验证容量满员、剩余容量与区域在场查询在纯快照、relocate、preview 及双后端下一致。"""
        cat = build_sample_catalog(frozen=True)

        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(index_mod, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                raw = game(
                    0,
                    {"alice": 10, "bob": 10, "carol": 0, "dave": 10},
                    {
                        "alice": {LOCATION_KEY: "dorm_101"},
                        "bob": {LOCATION_KEY: "dorm_102"},
                        "carol": {LOCATION_KEY: "canteen"},
                        "dave": {},
                    },
                )
                self.assertEqual(dict(raw.data), {})
                for loc, exp_full, exp_rem in (
                    ("dorm_101", False, 1),
                    ("dorm_102", True, 0),
                    ("canteen", False, None),
                    ("locked_vault", True, 0),
                    ("unknown_loc", False, None),
                    (None, False, None),
                ):
                    self.assertEqual(cat.is_full(raw, loc), exp_full)
                    self.assertEqual(cat.remaining_capacity(raw, loc), exp_rem)

                self.assertEqual(
                    cat.occupants_in_region(raw, "west_wing"), ("alice", "bob")
                )
                self.assertEqual(cat.headcount_in_region(raw, "west_wing"), 2)
                self.assertEqual(
                    cat.occupants_in_region(raw, "central"), ("carol",)
                )
                self.assertEqual(cat.headcount_in_region(raw, "basement"), 0)
                self.assertEqual(
                    cat.character_region(raw, "alice"), "west_wing"
                )
                self.assertIsNone(cat.character_region(raw, "dave"))
                self.assertTrue(cat.character_has_tag(raw, "carol", "canteen"))
                self.assertFalse(cat.character_has_tag(raw, "dave", "canteen"))

                toy = Toy()

                @toy.action("MoveCarol")
                def move_carol(_act: core.Action) -> core.Effects:
                    return character_location.relocate(
                        core.state(), "carol", "dorm_101"
                    )

                @toy.input_hook(core.pick_next_action)
                def pick(who: str) -> core.Intercept[core.Action]:
                    return core.Intercept(core.new_action(move_carol, who, 1))

                core.load((character_location, toy.module))
                core.reset_state(raw)
                s0 = core.state()
                self.assertEqual(dict(s0.data), {})
                self.assertEqual(cat.remaining_capacity(s0, "dorm_101"), 1)

                overfilled = core.preview(
                    s0,
                    (
                        *character_location.relocate(s0, "carol", "dorm_101"),
                        *character_location.relocate(s0, "dave", "dorm_101"),
                    ),
                )
                self.assertEqual(
                    character_location.headcount(overfilled, "dorm_101"), 3
                )
                self.assertTrue(cat.is_full(overfilled, "dorm_101"))
                self.assertEqual(
                    cat.remaining_capacity(overfilled, "dorm_101"), 0
                )
                self.assertEqual(cat.remaining_capacity(s0, "dorm_101"), 1)

                core.step()
                s1 = core.state()
                self.assertEqual(dict(s1.data), {})
                self.assertTrue(cat.is_full(s1, "dorm_101"))
                self.assertEqual(cat.remaining_capacity(s1, "dorm_101"), 0)
                self.assertEqual(
                    cat.occupants_in_region(s1, "west_wing"),
                    ("alice", "bob", "carol"),
                )
                self.assertEqual(cat.headcount_in_region(s1, "central"), 0)

    def test_zero_graph_working_buffer_and_expr_symbols_coupling(self) -> None:
        """验证插件零 graph/walking_movement/working_buffer 依赖及独立导入零 expr_symbols 耦合。"""
        plugin_dir = Path(character_location.__file__).resolve().parent
        banned = ("graph", "walking_movement", "working_buffer")
        for py_file in sorted(plugin_dir.glob("*.py")):
            for node in ast.walk(ast.parse(py_file.read_text("utf-8"))):
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or ""]
                else:
                    continue
                for mod in mods:
                    for forbidden in banned:
                        self.assertNotIn(forbidden, mod)

        snippet = (
            "import sys, plugins.character_location as cl; "
            "c = cl.LocationCatalog.from_specs([cl.LocationSpec('r1', 'z1', "
            "frozenset(('dorm',)), 1)]); assert c.has_tag('r1', 'dorm'); "
            "assert 'plugins.expr_symbols' not in sys.modules"
        )
        proc = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=str(Path(__file__).resolve().parents[2]),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0)
        discovered = {m.id: m for m in discover_plugins()}
        self.assertEqual(discovered["character_location"].dependencies, ())
