# -*- coding: UTF-8 -*-
"""
完整世界状态模式完备性与一致性验证
==================================
在 FullWorld 中验证默认状态模式与实际状态分布及内核玩法键 100% 一致：
零遗漏、角色/全局作用域与实际状态分布一致，
且所有热点表均以准确的类型化 struct / family / scalar 声明。
"""

import importlib
from collections.abc import Mapping

from tests.slow.base import SlowTestCase


class SchemaCompletenessTest(SlowTestCase):
    """验证 FullWorld 中全部状态表均完整且准确声明"""

    def test_full_world_schema_completeness_and_accuracy(self) -> None:
        """验证键完备性、作用域准确、热点表形态与列布局"""
        core = importlib.import_module("Script.Kernel.core")
        schema = importlib.import_module("Script.Kernel.schema")
        actions = importlib.import_module(
            "Script.Modules.gameplay_resolution.actions"
        )
        _store = importlib.import_module("Script.Modules.domains._store")

        reg = schema.default_schema()
        self.assertGreaterEqual(len(reg.tables()), 150)

        self.assertIsNone(reg.table(actions.TICKED).default)
        self.assertIsNone(reg.table(actions.SETTLED_DAY).default)
        self.assertIs(reg.table(actions.OPEN).default, False)

        game = core.world().snapshot_with_index()
        for who, char in game.characters.items():
            for key in char.data:
                self.assertEqual(
                    reg.table(key).scope,
                    "character",
                    f"active character {who} key {key!r} must have scope character",
                )
        offstage = game.data.get(_store.OFFSTAGE)
        if isinstance(offstage, Mapping):
            for who, char_data in offstage.items():
                if isinstance(char_data, Mapping):
                    for key in char_data:
                        self.assertEqual(
                            reg.table(key).scope,
                            "character",
                            f"offstage character {who} key {key!r} must have scope character",
                        )
        for key in game.data:
            if key == _store.OFFSTAGE:
                continue
            self.assertEqual(
                reg.table(key).scope,
                "global",
                f"global state key {key!r} must have scope global",
            )

        expected_shapes = {
            "chara.flags": "struct",
            "activity.behavior": "struct",
            "activity.event": "struct",
            "chara.action_info": "struct",
            "h.state": "struct",
            "h.meters": "struct",
            "body.dirty": "struct",
            "history.first_record": "struct",
            "abilities.talent": "family",
            "abilities.experience": "family",
            "abilities.ability": "family",
            "abilities.juel": "family",
            "body.status": "family",
            "inventory.items": "family",
            "base.tallies": "family",
            "base.stock": "family",
            "mode.time_stop": "scalar",
            "mode.group_sex": "scalar",
            "mode.sex_class": "scalar",
            "mode.debug": "scalar",
            "activity.state": "scalar",
            "activity.position": "scalar",
            "activity.target": "scalar",
            "activity.dead": "scalar",
        }
        for key, shape in expected_shapes.items():
            spec = reg.table(key)
            self.assertEqual(
                spec.shape, shape, f"hot table {key!r} must be {shape}"
            )
            self.assertNotEqual(
                spec.shape, "bag", f"hot table {key!r} must not be bag"
            )

        self.assertEqual(len(reg.table("chara.flags").fields), 39)
        for stat in (
            "tired",
            "urine",
            "milk",
            "hit",
            "hit_max",
            "mana",
            "mana_max",
            "sanity",
            "sanity_max",
            "angry",
            "sleep",
            "desire",
            "drunk",
        ):
            self.assertEqual(reg.table(f"body_needs.{stat}").shape, "scalar")
        self.assertEqual(reg.table("hunger.level").shape, "scalar")
        self.assertEqual(reg.table("hunger.eat_phase").shape, "scalar")
        self.assertEqual(len(reg.table("chara.action_info").fields), 30)
        self.assertEqual(len(reg.table("activity.behavior").fields), 21)
        self.assertEqual(len(reg.table("h.meters").fields), 5)

        layout = reg.column_layout()
        self.assertEqual(
            [c.id for c in layout.character.columns],
            list(range(len(layout.character.columns))),
        )
        self.assertEqual(
            [c.id for c in layout.global_.columns],
            list(range(len(layout.global_.columns))),
        )
        self.assertGreater(len(layout.character.columns), 150)
        self.assertGreater(len(layout.global_.columns), 50)
