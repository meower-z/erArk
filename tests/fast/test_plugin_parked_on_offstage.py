"""
禁用插件停放存档在角色在编/离场迁移后的无损还原测试
======================================================
验证可选契约插件在 ON -> OFF -> 角色在编与离场互转 -> 存档 -> ON 后：
1. 在编迁离场的角色停放数据归入 roster.offstage 并在重返在编时完整取回；
2. 离场迁在编的角色停放数据直接还原到 World 在编角色；
3. 仅含插件数据但保留身份记录的角色迁离场后仍重建 roster.offstage；
4. 已彻底删除且无身份记录的角色不复活；
5. 同插件 characters 与 offstage 对同一角色重复声明同名键时拒绝解码。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus
from Script.Modules.domains import _store, identity, roster
from Script.Modules.save_load import kernel_state, upgrade
from tests.fast.base import FastTestCase


def _idle(who: str, clock: int = 100) -> Action:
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


class PluginParkedOnOffstageTest(FastTestCase):
    """覆盖禁用期角色在编/离场迁移后的插件停放数据还原与冲突拦截"""

    def tearDown(self) -> None:
        contract.unmount_plugins()
        super().tearDown()

    def test_onstage_offstage_swap_while_disabled_preserves_parked_data(
        self,
    ) -> None:
        """禁用期间在编角色离场、离场角色上场后存读档并重开插件，双方数据无损复原"""
        p1 = contract.Plugin("park_swap_a", schema_version=1)
        lvl = p1.character_field("lvl", contract.ValueKind.INT, 0)
        p2 = contract.Plugin("park_swap_b", schema_version=1)
        mood = p2.character_field("mood", contract.ValueKind.INT, 0)

        core.load(())
        contract.mount_plugins((p1, p2))
        w_on = core.World(schema.default_schema(), clock=100)
        w_on.add_character("1", _idle("1"))
        w_on.set_table("1", lvl.key, 88)
        w_on.set_table("1", mood.key, 7)
        w_on.set_table("1", "legacy.keep", "on_1")
        w_on.set_table(
            None,
            _store.OFFSTAGE,
            {
                "2": {
                    lvl.key: 60,
                    mood.key: 9,
                    "legacy.keep": "off_2",
                }
            },
        )
        doc_on = kernel_state.encode_world(w_on)

        contract.unmount_plugins()
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        _store.park_character(w_off, "1", keep_data=True)
        _store.unpark_character(w_off, "2")
        self.assertFalse(w_off.has_character("1"))
        self.assertTrue(w_off.has_character("2"))
        doc_off = kernel_state.encode_world(w_off)

        contract.mount_plugins((p1, p2))
        w_re = kernel_state.decode_world(doc_off, tagged=True)
        self.assertTrue(w_re.has_character("2"))
        self.assertEqual(w_re.get_table("2", lvl.key), 60)
        self.assertEqual(w_re.get_table("2", mood.key), 9)
        self.assertEqual(w_re.get_table("2", "legacy.keep"), "off_2")

        off_re = cast(
            Mapping[str, Mapping[str, Any]],
            w_re.get_table(None, _store.OFFSTAGE),
        )
        self.assertNotIn("2", off_re)
        self.assertEqual(off_re["1"][lvl.key], 88)
        self.assertEqual(off_re["1"][mood.key], 7)
        self.assertEqual(off_re["1"]["legacy.keep"], "on_1")

        _store.unpark_character(w_re, "1")
        self.assertEqual(w_re.get_table("1", lvl.key), 88)
        self.assertEqual(w_re.get_table("1", mood.key), 7)
        self.assertEqual(w_re.get_table("1", "legacy.keep"), "on_1")

        doc_final = kernel_state.encode_world(w_re)
        self.assertEqual(
            doc_final["plugins"]["park_swap_a"]["data"]["characters"]["1"][
                lvl.key
            ],
            88,
        )
        self.assertEqual(
            doc_final["plugins"]["park_swap_a"]["data"]["characters"]["2"][
                lvl.key
            ],
            60,
        )
        self.assertNotIn(
            "offstage", doc_final["plugins"]["park_swap_a"]["data"]
        )

    def test_plugin_only_character_parked_with_identity_and_deleted_dropped(
        self,
    ) -> None:
        """仅有插件数据的在编角色带身份离场后复原到 offstage；无身份已删角色不复活"""
        p = contract.Plugin("park_id_only", schema_version=1)
        lvl = p.character_field("lvl", contract.ValueKind.INT, 0)

        core.load(())
        contract.mount_plugins((p,))
        w_on = core.World(schema.default_schema(), clock=50)
        w_on.add_character("1", _idle("1", 50))
        w_on.add_character("2", _idle("2", 50))
        w_on.set_table("1", lvl.key, 77)
        w_on.set_table("2", lvl.key, 33)
        w_on.set_table(
            None,
            identity.KEY,
            {"1": {"name": "keep_me"}},
        )
        doc_on = kernel_state.encode_world(w_on)

        contract.unmount_plugins()
        w_off = kernel_state.decode_world(doc_on, tagged=True)
        _store.park_character(w_off, "1", keep_data=True)
        _store.park_character(w_off, "2", keep_data=False)
        self.assertFalse(w_off.has_table(None, _store.OFFSTAGE))
        doc_off = kernel_state.encode_world(w_off)

        contract.mount_plugins((p,))
        w_re = kernel_state.decode_world(doc_off, tagged=True)
        roster.reconcile(w_re)
        off_re = cast(
            Mapping[str, Mapping[str, Any]],
            w_re.get_table(None, _store.OFFSTAGE),
        )
        self.assertEqual(off_re["1"][lvl.key], 77)
        self.assertNotIn("2", off_re)

    def test_duplicate_key_in_characters_and_offstage_rejected(self) -> None:
        """同插件 characters 与 offstage 对同一角色重复声明同名键时拒绝解码"""
        p = contract.Plugin("park_dup_key", schema_version=1)
        lvl = p.character_field("lvl", contract.ValueKind.INT, 0)
        core.load(())
        contract.mount_plugins((p,))

        doc = {
            "version": upgrade.CURRENT,
            "clock": 0,
            "characters": {
                "1": {
                    "action": {
                        "action_id": core.idle.name,
                        "action_data": None,
                        "start": 0,
                        "duration": 0,
                        "status": "finished",
                        "interrupted_at": None,
                        "end_settled": True,
                    },
                    "data": {},
                }
            },
            "data": {},
            "plugins": {
                "park_dup_key": {
                    "version": 1,
                    "data": {
                        "global": {},
                        "characters": {"1": {lvl.key: 10}},
                        "offstage": {"1": {lvl.key: 20}},
                    },
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            kernel_state.decode_world(doc, tagged=True)
