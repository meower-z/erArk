"""
plugins/body_needs 平铺字段、旧档迁移与 save_load 迁移注册/校验测试
===================================================================
验证：
- plugins/body_needs 声明 13 项平铺角色标量表且描述符全部模块私有；
- 公开只读接口（hit/hit_max/mana/mana_max）与统一键映射（needs.KEYS is body_needs.KEYS）行为正确；
- 一次性 body.needs 拆平迁移覆盖在编与离场角色、支持与 hunger 共存或独立运行且幂等；
- #1860：plugin_migrations 无硬编码业务插件，通过显式映射与清单发现分发迁移；
- #1863：ClaimContext 对角色与全局字段执行完整描述符类型、作用域与数值上下界校验；
- Item 2：contract 与清单中已彻底移除 read_legacy、legacy_reads 与 UndeclaredLegacyReadError。
"""

from __future__ import annotations

import pathlib
from typing import Any, cast, get_args

from immutables import Map

from plugins import body_needs, hunger
from Script.Core import num
from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store, needs
from Script.Modules.plugins import manifest as plugin_manifest
from Script.Modules.save_load import plugin_migrations
from tests.fast.kernel_toys import KernelTestCase
from tests.world import ROOT


def _make_world(
    active: dict[str, dict[str, core.JSON]],
    offstage: dict[str, dict[str, core.JSON]] | None = None,
) -> core.World:
    world = core.World(schema.default_schema(), clock=0)
    for who, tables in active.items():
        world.add_character(who, core.Action(who, core.idle.name, None, 0, 0))
        for key, value in tables.items():
            world.set_table(who, key, value)
    if offstage:
        world.set_table(None, _store.OFFSTAGE, core.frozen_data(offstage))
    return world


class BodyNeedsPluginAndMigrationsTest(KernelTestCase):
    """body_needs 平铺插件、迁移注册解耦（#1860）、ClaimContext 校验（#1863）与旧读接口移除测试"""

    def setUp(self) -> None:
        super().setUp()
        contract.mount_plugins(())
        self.addCleanup(contract.mount_plugins, ())

    def test_body_needs_schema_and_public_api(self) -> None:
        """body_needs 声明 13 项平铺标量表、与 domains.needs 共享键映射且只导出实际在用接口"""
        contract.mount_plugins((body_needs.PLUGIN,))
        reg = schema.default_schema()
        num_stats = set(get_args(needs.NumField))
        self.assertIs(needs.KEYS, body_needs.KEYS)
        self.assertEqual(needs.LEGACY_KEY, body_needs.LEGACY_TABLE_KEY)
        self.assertEqual(len(body_needs.KEYS), 13)
        self.assertEqual(set(body_needs.KEYS), set(needs.DEFAULT))
        self.assertFalse(reg.has(needs.LEGACY_KEY))
        self.assertEqual(
            set(body_needs.__all__),
            {
                "KEYS",
                "LEGACY_TABLE_KEY",
                "PLUGIN",
                "hit",
                "hit_max",
                "mana",
                "mana_max",
                "migrate_legacy_save",
            },
        )
        for removed in (
            "STAT_NAMES",
            "NUM_STATS",
            "INT_STATS",
            "tired",
            "set_hit",
            "set_tired",
        ):
            self.assertFalse(hasattr(body_needs, removed))
        for stat, table_key in body_needs.KEYS.items():
            spec = reg.table(table_key)
            self.assertEqual(spec.scope, "character")
            self.assertEqual(spec.shape, "scalar")
            expected_kind = (
                schema.ColumnKind.NUM
                if stat in num_stats
                else schema.ColumnKind.INT
            )
            assert spec.column is not None
            self.assertIs(spec.column.kind, expected_kind)

        world = _make_world({"0": {}, "1": {}})
        handle = contract.WriteHandle(world)
        self.assertEqual(body_needs.hit(handle, "1"), 0)
        self.assertEqual(body_needs.hit_max(handle, "1"), 0)
        self.assertEqual(body_needs.mana(handle, "1"), 0)
        self.assertEqual(body_needs.mana_max(handle, "1"), 0)

        world.set_table("1", body_needs.KEYS["hit"], num.from_int(900))
        world.set_table("1", body_needs.KEYS["hit_max"], 1500)
        world.set_table("1", body_needs.KEYS["mana"], num.from_int(400))
        world.set_table("1", body_needs.KEYS["mana_max"], 800)

        view = contract.ReadView(world)
        self.assertEqual(body_needs.hit(view, "1"), num.from_int(900))
        self.assertEqual(body_needs.hit_max(view, "1"), 1500)
        self.assertEqual(body_needs.mana(view, "1"), num.from_int(400))
        self.assertEqual(body_needs.mana_max(view, "1"), 800)

    def test_one_shot_body_needs_flattening_with_and_without_hunger(
        self,
    ) -> None:
        """一次性拆平迁移按插件顺序清理 body.needs；hunger 未挂载时安全保留其遗留子键"""
        legacy_active: dict[str, core.JSON] = {
            "tired": 15_000,
            "urine": 0,
            "hit_max": 1200,
            "angry": 2,
            "hunger": 90_000,
            "drunk": "corrupt",
        }
        legacy_offstage: dict[str, core.JSON] = {
            "milk": 40_000,
            "hunger": 50_000,
        }

        contract.mount_plugins((body_needs.PLUGIN,))
        w_only = _make_world(
            {"0": {needs.LEGACY_KEY: core.frozen_data(legacy_active)}},
            {"7": {needs.LEGACY_KEY: core.frozen_data(legacy_offstage)}},
        )
        plugin_migrations.run_claim_and_adopt(w_only)
        self.assertEqual(
            w_only.get_table("0", body_needs.KEYS["tired"]), 15_000
        )
        self.assertEqual(
            w_only.get_table("0", body_needs.KEYS["hit_max"]), 1200
        )
        self.assertEqual(w_only.get_table("0", body_needs.KEYS["angry"]), 2)
        self.assertFalse(w_only.has_table("0", body_needs.KEYS["urine"]))
        self.assertFalse(w_only.has_table("0", body_needs.KEYS["drunk"]))
        self.assertEqual(
            w_only.get_table("0", needs.LEGACY_KEY), Map({"hunger": 90_000})
        )
        off_only = cast(dict[str, Any], w_only.get_table(None, _store.OFFSTAGE))
        self.assertEqual(off_only["7"][body_needs.KEYS["milk"]], 40_000)
        self.assertEqual(
            off_only["7"][needs.LEGACY_KEY], Map({"hunger": 50_000})
        )

        contract.mount_plugins((body_needs.PLUGIN, hunger.PLUGIN))
        w_both = _make_world(
            {"0": {needs.LEGACY_KEY: core.frozen_data(legacy_active)}},
            {"7": {needs.LEGACY_KEY: core.frozen_data(legacy_offstage)}},
        )
        plugin_migrations.run_claim_and_adopt(w_both)
        self.assertFalse(w_both.has_table("0", needs.LEGACY_KEY))
        self.assertEqual(
            w_both.get_table("0", body_needs.KEYS["tired"]), 15_000
        )
        self.assertEqual(w_both.get_table("0", "hunger.level"), 90_000)
        off_both = cast(dict[str, Any], w_both.get_table(None, _store.OFFSTAGE))
        self.assertNotIn(needs.LEGACY_KEY, off_both["7"])
        self.assertEqual(off_both["7"][body_needs.KEYS["milk"]], 40_000)
        self.assertEqual(off_both["7"]["hunger.level"], 50_000)

        w_both.set_table("0", body_needs.KEYS["tired"], 77_000)
        w_both.set_table("0", needs.LEGACY_KEY, core.frozen_data({"tired": 1}))
        plugin_migrations.run_claim_and_adopt(w_both)
        self.assertEqual(
            w_both.get_table("0", body_needs.KEYS["tired"]), 77_000
        )
        self.assertFalse(w_both.has_table("0", needs.LEGACY_KEY))

    def test_issue_1860_generic_migration_dispatch_and_no_hardcoding(
        self,
    ) -> None:
        """#1860：plugin_migrations 通过显式映射与清单发现分发迁移，且不硬编码任何业务插件"""
        self.assertFalse(
            (
                pathlib.Path(ROOT)
                / "Script/Modules/save_load/migrate_hunger.py"
            ).exists()
        )
        self.assertNotIn("migrate_hunger", vars(plugin_migrations))
        self.assertNotIn("body_needs", vars(plugin_migrations))
        self.assertNotIn("hunger", vars(plugin_migrations))

        demo = contract.Plugin("demo_migration_1860")
        score = demo.character_field(
            "score", contract.ValueKind.INT, 0, min_value=0, max_value=100
        )
        seen: list[tuple[str, ...]] = []

        def migrate_demo(ctx: plugin_migrations.ClaimContext) -> None:
            seen.append(ctx.characters())
            for who in ctx.characters():
                raw = ctx.get_legacy("legacy.demo", who)
                if type(raw) is int:
                    ctx.set_field(score, raw, who)
                    ctx.delete_legacy("legacy.demo", who)

        world = _make_world(
            {"0": {"legacy.demo": 42}}, {"8": {"legacy.demo": 7}}
        )
        plugin_migrations.run_claim_and_adopt(
            world, migrations={demo.id: migrate_demo}
        )
        self.assertEqual(seen, [])

        contract.mount_plugins((demo,))
        plugin_migrations.run_claim_and_adopt(
            world, migrations={demo.id: migrate_demo}
        )
        self.assertEqual(seen, [("0", "8")])
        self.assertEqual(world.get_table("0", score.key), 42)
        self.assertFalse(world.has_table("0", "legacy.demo"))
        off = cast(dict[str, Any], world.get_table(None, _store.OFFSTAGE))
        self.assertEqual(off["8"][score.key], 7)
        self.assertNotIn("legacy.demo", off["8"])

    def test_plugin_claim_pre_detects_duplicate_legacy_key_in_offstage(
        self,
    ) -> None:
        """同一角色在 characters 与 roster.offstage 同含 body.needs 时，plugin_claim_pre 报错而非静默丢弃"""
        from Script.Modules.save_load import reset

        contract.mount_plugins((body_needs.PLUGIN,))
        world = _make_world(
            {"1": {needs.LEGACY_KEY: core.frozen_data({"tired": 10_000})}},
            {"1": {needs.LEGACY_KEY: core.frozen_data({"tired": 20_000})}},
        )
        with self.assertRaisesRegex(RuntimeError, "1's data is in two places"):
            reset._plugin_claim_pre(world, {"cause": "load"})

    def test_issue_1863_claim_context_validates_fields_bounds_and_scopes(
        self,
    ) -> None:
        """#1863：ClaimContext 对在编、离场与全局字段均校验描述符类型、作用域、值类型与上下界"""
        demo = contract.Plugin("demo_claim_1863")
        bounded = demo.character_field(
            "bounded",
            contract.ValueKind.INT,
            10,
            min_value=0,
            max_value=50,
        )
        global_cap = demo.global_field(
            "cap",
            contract.ValueKind.INT,
            1,
            min_value=1,
            max_value=5,
        )
        contract.mount_plugins((demo,))
        world = _make_world({"0": {}}, {"9": {}})
        ctx = plugin_migrations.ClaimContext(world)

        with self.assertRaises(TypeError):
            ctx.set_field(cast(Any, "demo_claim_1863.bounded"), 10, "0")
        with self.assertRaises(TypeError):
            ctx.get_field(cast(Any, "demo_claim_1863.bounded"), "0")
        with self.assertRaises(TypeError):
            ctx.has_field(cast(Any, "demo_claim_1863.bounded"), "0")

        with self.assertRaises(TypeError):
            ctx.set_field(bounded, 10)
        with self.assertRaises(TypeError):
            ctx.set_field(global_cap, 2, "0")

        for who in ("0", "9"):
            with self.assertRaises(TypeError):
                ctx.set_field(bounded, True, who)
            with self.assertRaises(TypeError):
                ctx.set_field(bounded, "bad", who)
            with self.assertRaises(ValueError):
                ctx.set_field(bounded, -1, who)
            with self.assertRaises(ValueError):
                ctx.set_field(bounded, 51, who)
            ctx.set_field(bounded, 25, who)
            self.assertTrue(ctx.has_field(bounded, who))
            self.assertEqual(ctx.get_field(bounded, who), 25)

        with self.assertRaises(TypeError):
            ctx.set_field(global_cap, False)
        with self.assertRaises(ValueError):
            ctx.set_field(global_cap, 0)
        with self.assertRaises(ValueError):
            ctx.set_field(global_cap, 6)
        ctx.set_field(global_cap, 4)
        self.assertTrue(ctx.has_field(global_cap))
        self.assertEqual(ctx.get_field(global_cap), 4)

    def test_claim_context_put_entry_writes_global_map(self) -> None:
        """ClaimContext.put_entry 校验 GlobalMap 与值类型并写入单条映射记录。"""
        demo = contract.Plugin("demo_claim_map")
        shelf = demo.global_map("shelf", contract.ValueKind.INT, 0)
        per_char = demo.character_map("per", contract.ValueKind.INT, 0)
        contract.mount_plugins((demo,))
        world = _make_world({"0": {}})
        ctx = plugin_migrations.ClaimContext(world)

        self.assertFalse(ctx.has_field(shelf))
        self.assertFalse(ctx.has_field(per_char, "0"))
        with self.assertRaises(TypeError):
            ctx.has_field(shelf, "0")
        with self.assertRaises(TypeError):
            ctx.has_field(per_char)

        ctx.put_entry(shelf, "a", 3)
        self.assertTrue(ctx.has_field(shelf))
        contract.WriteHandle(world).put(per_char, "k", 1, "0")
        self.assertTrue(ctx.has_field(per_char, "0"))
        self.assertEqual(dict(cast(Any, ctx.get_legacy(shelf.key))), {"a": 3})
        with self.assertRaises(TypeError):
            ctx.put_entry(shelf, "b", "bad")
        with self.assertRaises(TypeError):
            ctx.put_entry(cast(Any, per_char), "a", 1)
        with self.assertRaises(TypeError):
            ctx.put_entry(cast(Any, "demo_claim_map.shelf"), "a", 1)
        self.assertEqual(dict(cast(Any, ctx.get_legacy(shelf.key))), {"a": 3})

    def test_item_2_legacy_read_surface_deleted(self) -> None:
        """Item 2：View.read_legacy、UndeclaredLegacyReadError、legacy_reads_of 与 manifest.legacy_reads 已删除"""
        self.assertFalse(hasattr(contract, "UndeclaredLegacyReadError"))
        self.assertFalse(hasattr(contract, "legacy_reads_of"))
        for view_cls in (
            contract.ReadView,
            contract.WriteHandle,
            contract.TriggerView,
            contract.SyntheticView,
        ):
            self.assertFalse(hasattr(view_cls, "read_legacy"))
        self.assertNotIn(
            "legacy_reads", plugin_manifest.PluginManifest.__dataclass_fields__
        )
