"""
PR #845 清理回归测试（#848-#855）
================================
- wardrobe（#848）：set_part / append / remove 遇未知字段抛出 AttributeError，不影响已有状态。
- dirty（#854）：set / clean_locker_semen / swap_cloth_and_locker_semen / adopt_old_save 写入的稀疏字典键序与 dirty_codec.encode 字节级一致。
- orgasm_judge（#850）：零快感配合负 orgasm_level 正常结算，饮精负差值与 10 级额外绝顶累计保真，无操作热路径零编辑零写入。
"""

from collections.abc import Mapping
import json
from typing import Any, cast
from unittest import mock

from Script.Config import game_config
from Script.Core import game_type
from Script.Design import attr_calculation
from Script.Kernel import core
from Script.Modules.domains import abilities, activity, dirty, dirty_codec
from Script.Modules.domains import h_state, wardrobe
from Script.Modules.gameplay_resolution import working
from Script.Modules.save_load.legacy_pickle import LegacyObject
from Script.Settle import orgasm_settle
from tests import kernel_data
from tests.fast.base import FastTestCase


def _pick_cloth(part: int, *, accessory: bool = False) -> int:
    for cid, row in game_config.config_clothing_tem.items():
        if row.clothing_type == part and (row.tag == 6) is accessory:
            return cid
    raise LookupError(f"missing cloth for part {part}, accessory={accessory}")


class WardrobeAndNoopSettleCleanupTest(FastTestCase):
    """覆盖 PR #845 清理项 #848-#855 的快速回归测试。"""

    def setUp(self) -> None:
        """创建博士（0）与测试干员（1），并初始化基础服装。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        cloth = attr_calculation.get_cloth_zero()
        for part in (5, 6, 8, 9, 10, 11):
            cloth.cloth_wear[part] = [_pick_cloth(part)]
        cloth.cloth_see = {6: False, 9: False}
        kernel_data.put(wardrobe.put, 1, cloth)

    def test_wardrobe_unknown_field_raises_attribute_error(self) -> None:
        """set_part / append / remove 对未知字段抛出 AttributeError 且不写入缓冲区（#848）。"""
        with working.based_on(core.state()):
            before = working.get("1", wardrobe.KEY)
            with self.assertRaises(AttributeError):
                wardrobe.set_part(1, "cloth_wear_typo", 5, [])
            with self.assertRaises(AttributeError):
                wardrobe.append(1, "cloth_wear_typo", 5, 501)
            with self.assertRaises(AttributeError):
                wardrobe.remove(1, "cloth_wear_typo", 5, 501)
            self.assertIs(working.get("1", wardrobe.KEY), before)

    def test_dirty_fast_writers_preserve_canonical_key_order(self) -> None:
        """dirty 快路径写入与旧档迁移均保持与 dirty_codec.encode 一致的 JSON 键序（#854）。"""

        def assert_canonical(cid: int) -> None:
            stored = cast(
                Mapping[str, core.JSON], working.get(str(cid), dirty.KEY)
            )
            encoded = dirty_codec.encode(dirty.view(cid))
            self.assertEqual(tuple(stored.keys()), tuple(encoded.keys()))
            self.assertEqual(
                json.dumps(dict(stored), sort_keys=False, default=dict),
                json.dumps(encoded, sort_keys=False, default=dict),
            )

        with working.based_on(core.state()):
            with dirty.editing(1) as d:
                d.cloth_semen[5][1] = 10
                d.cloth_semen[5][2] = 1
                d.cloth_semen[5][3] = 10
                d.penis_dirty_dict["semen"] = True
            assert_canonical(1)

            dirty.swap_cloth_and_locker_semen(1)
            assert_canonical(1)
            stored_after_swap = cast(
                Mapping[str, core.JSON], working.get("1", dirty.KEY)
            )
            self.assertEqual(
                tuple(stored_after_swap.keys()),
                ("cloth_locker_semen", "locker_init", "penis_dirty_dict"),
            )

            dirty.set(1, a_clean=2)
            assert_canonical(1)

            dirty.swap_cloth_and_locker_semen(1)
            assert_canonical(1)

            dirty.clean_locker_semen(1)
            assert_canonical(1)

            self.world.chara(2, "旧档干员")
            self.world.chara(3, "已迁移干员")
            with dirty.editing(3) as d3:
                d3.penis_dirty_dict["semen"] = True
            legacy_chara = LegacyObject()
            legacy_dirty = game_type.DIRTY()
            legacy_dirty.penis_dirty_dict = {"semen": True}
            legacy_chara.dirty = legacy_dirty
            migrated_chara = LegacyObject()
            dirty.adopt_old_save(
                {"character_data": {2: legacy_chara, 3: migrated_chara}}
            )
            assert_canonical(2)
            assert_canonical(3)
            self.assertEqual(
                tuple(
                    cast(Mapping[str, Any], working.get("2", dirty.KEY)).keys()
                ),
                ("locker_init", "penis_dirty_dict"),
            )
            self.assertEqual(
                tuple(
                    cast(Mapping[str, Any], working.get("3", dirty.KEY)).keys()
                ),
                ("locker_init", "penis_dirty_dict"),
            )

    def test_orgasm_judge_handles_negative_level_drink_semen_and_extra_feel(
        self,
    ) -> None:
        """零快感+负 orgasm_level、饮精负差值、10 级额外绝顶累计与无操作零编辑均保真（#850）。"""
        change = game_type.CharacterStatusChange()
        with working.based_on(core.state()):
            with (
                mock.patch.object(
                    h_state, "editing", wraps=h_state.editing
                ) as edit_spy,
                mock.patch.object(working, "put", wraps=working.put) as put_spy,
            ):
                orgasm_settle.orgasm_judge(1, change)
                self.assertEqual(edit_spy.call_count, 0)
                self.assertEqual(put_spy.call_count, 0)

            with h_state.editing(1) as hs:
                hs.orgasm_level[4] = -2
            orgasm_settle.orgasm_judge(1, change)
            self.assertEqual(h_state.orgasm_level(1, 4), 0)
            self.assertTrue(
                any(
                    bid.startswith("v_orgasm_")
                    for bid in activity.second_behaviors(1)
                )
            )
            self.assertEqual(
                sum(
                    1
                    for bid in activity.must_settle(1)
                    if bid.startswith("v_orgasm_")
                ),
                2,
            )

            with h_state.editing(1) as hs:
                hs.orgasm_level[21] = 3
            abilities.talent(1)[31] = 1
            h_state.set(1, shoot_position_body=2)
            orgasm_settle.orgasm_judge(1, change)
            self.assertEqual(h_state.orgasm_level(1, 21), 0)
            self.assertEqual(h_state.get(1, "shoot_position_body"), -1)

            with h_state.editing(1) as hs:
                hs.orgasm_level[4] = 10
            part_change = game_type.CharacterStatusChange()
            part_change.status_data[4] = 5000
            orgasm_settle.orgasm_judge(1, part_change)
            self.assertEqual(h_state.orgasm_level(1, 4), 10)
            self.assertEqual(h_state.view(1).extra_orgasm_feel[4], 5000)

            second_change = game_type.CharacterStatusChange()
            second_change.status_data[4] = 16000
            orgasm_settle.orgasm_judge(1, second_change)
            self.assertEqual(h_state.orgasm_level(1, 4), 11)
            self.assertEqual(h_state.get(1, "extra_orgasm_count"), 1)
            self.assertEqual(h_state.view(1).extra_orgasm_feel[4], 1000)
