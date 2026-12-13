"""
Phase 3 Slice 2a 饥饿插件状态迁移与预言机投影快速测试
=====================================================
验证旧档 body.needs["hunger"] 到 hunger.level 的在编与离场单遍迁移与幂等边界收敛、
v36 命名空间编解码往返、step_oracle 键名投影位级一致，以及插件挂载后的 Schema 列重建。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Core import num
from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from Script.Modules.domains import _store, hunger, needs
from Script.Modules.save_load import (
    kernel_state,
    plugin_migrations,
    upgrade,
)
from plugins import hunger as hunger_plugin
from tests.fast.base import FastTestCase
from tests.step_oracle_digest import canonical_digest, diff_states


def _idle_action(who: str, clock: int = 0) -> Action:
    return Action(
        who,
        core.idle.name,
        None,
        clock,
        0,
        ActionStatus.FINISHED,
        None,
        True,
    )


class HungerPluginSlice2aTest(FastTestCase):
    """覆盖 plugins/hunger 的单遍旧档迁移、v36 存档命名空间与预言机投影"""

    def test_migration_clamps_stored_levels_and_preserves_absent_keys(
        self,
    ) -> None:
        w = core.World(schema.default_schema(), clock=0)
        for who in ("0", "1", "2"):
            w.add_character(who, _idle_action(who))
        w.set_table("0", hunger.KEY, -50_000)
        w.set_table("1", hunger.KEY, 1_200_000)
        w.set_table(
            None,
            _store.OFFSTAGE,
            {
                "3": {hunger.KEY: False},
                "4": {hunger.KEY: None, needs.KEY: {"hunger": 50_000}},
                "5": {needs.KEY: {"hunger": "bad"}},
                "6": {needs.KEY: {"mana": 30_000}},
            },
        )
        with mock.patch.object(
            core.World, "snapshot_with_index", side_effect=AssertionError
        ):
            plugin_migrations.run_claim_and_adopt(w)
        self.assertEqual(w.get_table("0", hunger.KEY), 0)
        self.assertEqual(w.get_table("1", hunger.KEY), 1_200_000)
        self.assertFalse(w.has_table("2", hunger.KEY))
        off = w.get_table(None, _store.OFFSTAGE)
        assert isinstance(off, Mapping)
        for who in ("3", "4", "5"):
            row = off[who]
            assert isinstance(row, Mapping)
            self.assertEqual(row, Map({hunger.KEY: 0}))
            self.assertIs(type(row[hunger.KEY]), int)
        self.assertEqual(off["6"], Map({needs.KEY: Map({"mana": 30_000})}))
        before = w.to_game_state()
        plugin_migrations.run_claim_and_adopt(w)
        self.assertEqual(w.to_game_state(), before)

    def test_claim_migrates_active_and_offstage_and_preserves_other_needs(
        self,
    ) -> None:
        """claim 迁移在编与离场旧档 body.needs['hunger']，保留其余 13 项并清理旧子键"""
        self.assertIs(contract.active_plugin("hunger"), hunger_plugin.PLUGIN)
        w = core.World(schema.default_schema(), clock=100)
        w.add_character("0", _idle_action("0", 100))
        w.add_character("1", _idle_action("1", 100))
        w.add_character("2", _idle_action("2", 100))
        w.add_character("3", _idle_action("3", 100))
        w.set_table("2", hunger.KEY, 25_000)
        w.set_table("3", hunger.KEY, 9_000_000)
        w.set_table("2", needs.KEY, {"hunger": 500_000, "tired": 40_000})
        w.set_table(
            "0",
            needs.KEY,
            {"tired": 10_000, "hunger": 800_000, "urine": 20_000},
        )
        w.set_table("1", needs.KEY, {"tired": 30_000, "hunger": -99_000})
        w.set_table(
            None,
            _store.OFFSTAGE,
            {
                "7": {
                    needs.KEY: {"tired": 50_000, "hunger": 3_000_000},
                },
                "8": {
                    needs.KEY: {"hunger": 450_000},
                },
                "9": {hunger.KEY: True, needs.KEY: {"hunger": 100_000}},
                "10": {hunger.KEY: 9_000_000},
            },
        )

        plugin_migrations.run_claim_and_adopt(w)

        self.assertEqual(w.get_table("0", hunger.KEY), 800_000)
        self.assertEqual(w.get_table("1", hunger.KEY), 0)
        self.assertEqual(w.get_table("2", hunger.KEY), 25_000)
        self.assertEqual(w.get_table("3", hunger.KEY), hunger_plugin.HUNGER_MAX)
        self.assertEqual(w.get_table("2", needs.KEY), Map({"tired": 40_000}))
        needs0 = cast(Mapping[str, Any], w.get_table("0", needs.KEY))
        self.assertNotIn("hunger", needs0)
        self.assertEqual(needs0["tired"], 10_000)
        self.assertEqual(needs0["urine"], 20_000)
        needs1 = cast(Mapping[str, Any], w.get_table("1", needs.KEY))
        self.assertNotIn("hunger", needs1)
        self.assertEqual(needs1["tired"], 30_000)

        off = cast(
            Mapping[str, Mapping[str, Any]], w.get_table(None, _store.OFFSTAGE)
        )
        self.assertEqual(off["7"][hunger.KEY], hunger_plugin.HUNGER_MAX)
        self.assertNotIn("hunger", off["7"][needs.KEY])
        self.assertEqual(off["7"][needs.KEY]["tired"], 50_000)
        self.assertEqual(off["8"][hunger.KEY], 450_000)
        self.assertNotIn(needs.KEY, off["8"])
        self.assertEqual(off["9"], Map({hunger.KEY: 0}))
        self.assertEqual(off["10"][hunger.KEY], hunger_plugin.HUNGER_MAX)

        before_second = w.to_game_state()
        plugin_migrations.run_claim_and_adopt(w)
        self.assertEqual(w.to_game_state(), before_second)

    def test_v36_plugin_namespace_encode_decode_roundtrip(self) -> None:
        """v36 存档把在编与离场 hunger.level 归入 plugins.hunger 且不泄漏到遗留字符表"""
        w = core.World(schema.default_schema(), clock=200)
        w.add_character("0", _idle_action("0", 200))
        w.set_table("0", hunger.KEY, 1_110_000)
        w.set_table(
            None,
            _store.OFFSTAGE,
            {"7": {hunger.KEY: 550_000, needs.KEY: {"tired": 10_000}}},
        )

        encoded = kernel_state.encode_world(w)
        self.assertEqual(encoded["version"], upgrade.CURRENT)
        self.assertEqual(upgrade.CURRENT, 36)
        self.assertNotIn(hunger.KEY, encoded["characters"]["0"]["data"])
        self.assertNotIn(hunger.KEY, encoded["data"][_store.OFFSTAGE]["7"])
        self.assertEqual(
            encoded["plugins"]["hunger"],
            {
                "version": 1,
                "data": {
                    "global": {},
                    "characters": {"0": {hunger.KEY: 1_110_000}},
                    "offstage": {"7": {hunger.KEY: 550_000}},
                },
            },
        )

        decoded = kernel_state.decode_world(encoded, tagged=True)
        self.assertEqual(decoded.get_table("0", hunger.KEY), 1_110_000)
        off = cast(
            Mapping[str, Mapping[str, Any]],
            decoded.get_table(None, _store.OFFSTAGE),
        )
        self.assertEqual(off["7"][hunger.KEY], 550_000)

    def test_step_oracle_projection_matches_legacy_digest(self) -> None:
        """迁移后的 hunger.level 与旧 14 键 body.needs['hunger'] 在编与离场均产出相同摘要"""
        base_needs = cast(dict[str, core.JSON], dict(needs.DEFAULT))
        legacy_needs_0 = core.frozen_data(
            {**base_needs, "tired": 10_000, "hunger": 900_000}
        )
        migrated_needs_0 = core.frozen_data({**base_needs, "tired": 10_000})
        legacy_needs_1 = core.frozen_data({**base_needs, "hunger": 2_400_000})
        migrated_needs_1 = core.frozen_data(base_needs)
        legacy_only_hunger = core.frozen_data({**base_needs, "hunger": 300_000})

        legacy_state = GameState(
            clock=50,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 50),
                        core.frozen_data({needs.KEY: legacy_needs_0}),
                    ),
                    "1": Character(
                        _idle_action("1", 50),
                        core.frozen_data({needs.KEY: legacy_needs_1}),
                    ),
                    "2": Character(
                        _idle_action("2", 50),
                        core.frozen_data({needs.KEY: legacy_only_hunger}),
                    ),
                }
            ),
            data=core.frozen_data(
                {
                    _store.OFFSTAGE: {
                        "7": {needs.KEY: {**base_needs, "hunger": 500_000}}
                    }
                }
            ),
        )
        migrated_state = GameState(
            clock=50,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 50),
                        core.frozen_data(
                            {
                                needs.KEY: migrated_needs_0,
                                hunger.KEY: 900_000,
                            }
                        ),
                    ),
                    "1": Character(
                        _idle_action("1", 50),
                        core.frozen_data({needs.KEY: migrated_needs_1}),
                    ),
                    "2": Character(
                        _idle_action("2", 50),
                        core.frozen_data({hunger.KEY: 300_000}),
                    ),
                }
            ),
            data=core.frozen_data(
                {
                    _store.OFFSTAGE: {
                        "7": {
                            needs.KEY: base_needs,
                            hunger.KEY: 500_000,
                        }
                    }
                }
            ),
        )
        self.assertEqual(
            canonical_digest(migrated_state), canonical_digest(legacy_state)
        )
        self.assertEqual(diff_states(migrated_state, legacy_state), [])
        self.assertEqual(hunger.get(0, migrated_state), num.from_int(90))
        self.assertEqual(hunger.get(1, migrated_state), num.from_int(240))

        mixed_state = GameState(
            clock=50,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 50),
                        core.frozen_data(
                            {
                                needs.KEY: legacy_needs_0,
                                hunger.KEY: 123_456,
                            }
                        ),
                    ),
                }
            ),
            data=core.EMPTY_DATA,
        )
        legacy_only_0 = GameState(
            clock=50,
            characters=Map(
                {
                    "0": Character(
                        _idle_action("0", 50),
                        core.frozen_data({needs.KEY: legacy_needs_0}),
                    ),
                }
            ),
            data=core.EMPTY_DATA,
        )
        self.assertNotEqual(
            canonical_digest(mixed_state), canonical_digest(legacy_only_0)
        )
        self.assertTrue(diff_states(mixed_state, legacy_only_0))

    def test_reset_world_rebuilds_stale_schema_layout_after_plugin_mount(
        self,
    ) -> None:
        """在挂载插件前构造的旧布局 World 经 core.reset_world 换入时自动重建为含 hunger.level 列的新布局"""
        prev = contract.active_plugins()
        prev_reads = {p.id: contract.legacy_reads_of(p.id) for p in prev}
        try:
            core.load(())
            contract.unmount_plugins()
            game = GameState(
                clock=10,
                characters=Map(
                    {
                        "1": Character(
                            _idle_action("1", 10),
                            core.frozen_data({hunger.KEY: 500_000}),
                        )
                    }
                ),
                data=core.EMPTY_DATA,
            )
            stale_world = core.World.from_game_state(
                game, schema.default_schema()
            )
            self.assertNotIn(
                (hunger.KEY, None), stale_world._layout.character.column_index
            )

            contract.mount_plugins(
                (hunger_plugin.PLUGIN,),
                legacy_reads={
                    hunger_plugin.PLUGIN.id: (hunger_plugin.NEEDS_LEGACY_KEY,)
                },
            )
            core.reset_world(stale_world)
            live = core.world()
            slot = live._layout.character.column_index.get((hunger.KEY, None))
            self.assertIsNotNone(slot)
            self.assertEqual(hunger.get(1), num.from_int(50))

            live.journal.clear_feed()
            with live.transaction():
                hunger.set(1, num.from_int(210))
            feed = live.journal.peek_feed()
            self.assertIn((1, live._key_to_row["1"], slot), feed)
        finally:
            if prev:
                contract.mount_plugins(prev, legacy_reads=prev_reads)
            else:
                contract.unmount_plugins()
