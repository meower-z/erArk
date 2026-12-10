# -*- coding: UTF-8 -*-
"""
完整世界状态模式完备性与一致性验证
==================================
在 FullWorld 中验证默认状态模式与 working_buffer 登记表及内核玩法键 100% 一致：
零遗漏、零多余、默认值与类型完全匹配、角色/全局作用域与实际状态分布一致，
且所有热点表均以准确的类型化 struct / family / scalar 声明。
"""

import importlib
from collections.abc import Mapping

from tests.slow.base import SlowTestCase


def _same_value(left: object, right: object, same_map: object) -> bool:
    if left is right:
        return True
    if callable(same_map) and same_map(left, right):
        return True
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return len(left) == len(right) and all(
            k in right and _same_value(v, right[k], same_map)
            for k, v in left.items()
        )
    if isinstance(left, tuple) and isinstance(right, tuple):
        return len(left) == len(right) and all(
            _same_value(a, b, same_map)
            for a, b in zip(left, right, strict=True)
        )
    return type(left) is type(right) and left == right


class SchemaCompletenessTest(SlowTestCase):
    """验证 FullWorld 中全部 151 张状态表均完整且准确声明"""

    def test_full_world_schema_completeness_and_accuracy(self) -> None:
        """验证键完备性、默认值匹配、作用域准确、热点表形态与列布局"""
        core = importlib.import_module("Script.Kernel.core")
        kernel_state = importlib.import_module("Script.Kernel.state")
        schema = importlib.import_module("Script.Kernel.schema")
        actions = importlib.import_module(
            "Script.Modules.gameplay_resolution.actions"
        )
        working = importlib.import_module("plugins.working_buffer")

        reg = schema.default_schema()
        kernel_gameplay_keys = {
            actions.TICKED,
            actions.SETTLED_DAY,
            actions.OPEN,
        }
        expected_keys = set(working._keys) | kernel_gameplay_keys
        missing, extra = reg.verify_keys(expected_keys)
        self.assertEqual(missing, (), f"missing schema keys: {missing}")
        self.assertEqual(extra, (), f"extra schema keys: {extra}")
        self.assertEqual(set(reg.tables()), expected_keys)

        for key, wk in working._keys.items():
            spec = reg.table(key)
            self.assertTrue(
                _same_value(spec.default, wk.default, kernel_state.same_map),
                f"{key}: schema default {spec.default!r} != working {wk.default!r}",
            )
            self.assertEqual(
                spec.fold,
                wk.fold is not None,
                f"{key}: fold flag mismatch",
            )

        self.assertIsNone(reg.table(actions.TICKED).default)
        self.assertIsNone(reg.table(actions.SETTLED_DAY).default)
        self.assertIs(reg.table(actions.OPEN).default, False)

        game = core.state()
        for who, char in game.characters.items():
            for key in char.data:
                self.assertEqual(
                    reg.table(key).scope,
                    "character",
                    f"active character {who} key {key!r} must have scope character",
                )
        offstage = game.data.get(working.OFFSTAGE)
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
            if key == working.OFFSTAGE:
                continue
            self.assertEqual(
                reg.table(key).scope,
                "global",
                f"global state key {key!r} must have scope global",
            )

        expected_shapes = {
            "chara.flags": "struct",
            "body.needs": "struct",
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

        self.assertEqual(len(reg.table("chara.flags").fields), 40)
        self.assertEqual(len(reg.table("body.needs").fields), 14)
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
