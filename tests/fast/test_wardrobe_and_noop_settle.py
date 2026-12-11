"""
服装单字段更新、衣柜批量转移与二段无操作跳过测试
==============================================
- cloth_see._maintain_cloth_see：H 模式下可见性未变零写入；外层脱下或透视变化时准确更新一次，重复触发零写入。
- wardrobe：单字段写入保留完整存储结构并复用未改动字段对象，无变化零写入，越界/缺失报错与旧语义一致。
- default_cloth / clothing / dirty：进出浴场与宿舍衣柜合并为单次服装与污浊写入，干净角色洗浴重置零写入且有污浊时按比例保留。
- orgasm_judge / mark_effect：零快感与未达阈值时跳过 h_state 解码/编辑与空提示发射，常规绝顶、额外绝顶、饮精绝顶与各类刻印边界完全等价。
"""

from collections.abc import Mapping
from datetime import datetime
from enum import IntEnum
from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Core import game_type, num
from Script.Design import attr_calculation, second_behavior
from Script.Kernel import core
from Script.Kernel.state import same_map
from Script.Modules.domains import abilities, activity, dirty, flags
from Script.Modules.domains import h_state, player_ability, status, wardrobe
from Script.Modules.gameplay_resolution import cloth_see, narrative_hooks
from plugins import working_buffer as working
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.Settle import default as settle_default
from Script.Settle import default_cloth, orgasm_settle
from tests import kernel_data
from tests.fast.base import FastTestCase

NOW = datetime(2025, 1, 1, 12, 0)
""" 测试用固定结算时间 """


def _pick_cloth(part: int, *, accessory: bool = False) -> int:
    for cid, row in game_config.config_clothing_tem.items():
        if row.clothing_type == part and (row.tag == 6) is accessory:
            return cid
    raise LookupError(f"missing cloth for part {part}, accessory={accessory}")


class WardrobeAndNoopSettleTest(FastTestCase):
    """验证服装单字段更新、衣柜批量结算及高潮/刻印无操作跳过的等价性与零冗余写入。"""

    def setUp(self) -> None:
        """创建博士（0）与测试干员（1），初始化基础服装并拦截提示回调。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        self.stories: list[StoryPayload] = []
        self.enterContext(
            mock.patch.object(
                narrative_hooks, "_stories", [self.stories.append]
            )
        )
        cloth = attr_calculation.get_cloth_zero()
        for part in (5, 6, 8, 9, 10, 11):
            cloth.cloth_wear[part] = [_pick_cloth(part)]
        cloth.cloth_see = {6: False, 9: False}
        kernel_data.put(wardrobe.put, 1, cloth)

    def test_cloth_see_skips_unchanged_and_updates_on_visibility_change(
        self,
    ) -> None:
        """H 模式下内衣可见性不变时零写入；外层脱下或开启透视后仅更新一次，重复触发零写入。"""
        with working.based_on(core.state()):
            working.add_character("0")
            activity.set_target(0, 1)
            flags.set(0, is_h=1)
            flags.set(1, is_h=1)
            state = working.snapshot()
        w = core.World.from_game_state(state)
        with (
            mock.patch.object(
                core.World,
                "set_struct_field",
                autospec=True,
                side_effect=core.World.set_struct_field,
            ) as write_spy,
            mock.patch.object(
                core.World,
                "set_table",
                autospec=True,
                side_effect=core.World.set_table,
            ) as table_spy,
        ):
            cloth_see._maintain_cloth_see(w, (), frozenset(), "action_start")
            self.assertEqual(write_spy.call_count, 0)
            self.assertEqual(table_spy.call_count, 0)
            self.assertEqual(w.journal.pending_feed_count, 0)

            with working.based_on(state):
                wardrobe.set_part(1, "cloth_wear", 5, [])
                stripped = working.snapshot()
            w_strip = core.World.from_game_state(stripped)
            write_spy.reset_mock()
            table_spy.reset_mock()
            cloth_see._maintain_cloth_see(
                w_strip, (), frozenset(), "action_start"
            )
            self.assertEqual(write_spy.call_count, 1)
            self.assertEqual(table_spy.call_count, 0)
            self.assertEqual(
                dict(wardrobe.of(1, w_strip.snapshot()).cloth_see),
                {6: True, 9: False},
            )
            w_strip.journal.clear_feed()
            cloth_see._maintain_cloth_see(
                w_strip, (), frozenset(), "action_start"
            )
            self.assertEqual(write_spy.call_count, 1)
            self.assertEqual(table_spy.call_count, 0)
            self.assertEqual(w_strip.journal.pending_feed_count, 0)

            with working.based_on(w_strip.snapshot()):
                player_ability.set(0, visual=1)
                abilities.talent(0)[307] = 1
                xray_state = working.snapshot()
            w_xray = core.World.from_game_state(xray_state)
            write_spy.reset_mock()
            table_spy.reset_mock()
            cloth_see._maintain_cloth_see(
                w_xray, (), frozenset(), "action_start"
            )
            self.assertEqual(write_spy.call_count, 1)
            self.assertEqual(table_spy.call_count, 0)
            self.assertEqual(
                dict(wardrobe.of(1, w_xray.snapshot()).cloth_see),
                {6: True, 9: True},
            )
            w_xray.journal.clear_feed()
            cloth_see._maintain_cloth_see(
                w_xray, (), frozenset(), "action_start"
            )
            self.assertEqual(write_spy.call_count, 1)
            self.assertEqual(table_spy.call_count, 0)
            self.assertEqual(w_xray.journal.pending_feed_count, 0)

    def test_wardrobe_single_field_updates_share_untouched_fields_and_skip_noop(
        self,
    ) -> None:
        """单字段更新复用其余 8 个冻结字段且不调用整表克隆；重复同值零写入，缺失部位与元素报错不变。"""
        top_extra = [
            cid
            for cid, row in game_config.config_clothing_tem.items()
            if row.clothing_type == 5 and row.tag != 6
        ][1]
        with working.based_on(core.state()):
            before = cast(
                Mapping[str, core.JSON], working.get("1", wardrobe.KEY)
            )
            with (
                mock.patch.object(
                    wardrobe,
                    "clone_mutable_snapshot",
                    side_effect=AssertionError("unexpected full clone"),
                ),
                mock.patch.object(working, "put", wraps=working.put) as put_spy,
            ):
                wardrobe.set(1, "cloth_see", {6: False, 9: False})
                wardrobe.set_part(1, "cloth_see", 6, False)
                wardrobe.set_fields(1, equipment_condition=0)
                self.assertEqual(put_spy.call_count, 0)

                wardrobe.set_part(1, "cloth_see", 6, True)
                self.assertEqual(put_spy.call_count, 1)
                after = cast(
                    Mapping[str, core.JSON], working.get("1", wardrobe.KEY)
                )
                self.assertEqual(set(after.keys()), set(wardrobe.FIELDS))
                for field in wardrobe.FIELDS:
                    if field != "cloth_see":
                        self.assertTrue(same_map(after[field], before[field]))

                wardrobe.append(1, "cloth_wear", 5, top_extra)
                self.assertIn(top_extra, wardrobe.of(1).cloth_wear[5])
                wardrobe.remove(1, "cloth_wear", 5, top_extra)
                self.assertNotIn(top_extra, wardrobe.of(1).cloth_wear[5])
                self.assertEqual(put_spy.call_count, 3)

                with self.assertRaises(KeyError):
                    wardrobe.append(1, "cloth_wear", 999, top_extra)
                with self.assertRaises(ValueError):
                    wardrobe.remove(1, "cloth_wear", 5, top_extra)

                class ClothId(IntEnum):
                    EXTRA = top_extra

                wardrobe.append(1, "cloth_wear", 5, ClothId.EXTRA)
                self.assertIs(type(wardrobe.of(1).cloth_wear[5][-1]), int)
                wardrobe.remove(1, "cloth_wear", 5, top_extra)
                with self.assertRaises(TypeError):
                    wardrobe.set(1, "equipment_condition", object())

    def test_shower_and_locker_restoration_batches_writes_and_keeps_semantics(
        self,
    ) -> None:
        """浴场衣柜转移、穿回、转存宿舍衣柜及干净洗浴重置均批量单次写入并保留首饰与必穿项。"""
        change = game_type.CharacterStatusChange()
        accessory_id = _pick_cloth(0, accessory=True)
        with working.based_on(core.state()):
            abilities.talent(1)[150] = 1
            wardrobe.append(1, "cloth_wear", 0, accessory_id)
            dirty.clean_locker_semen(1)
            original_wear = {
                ct: list(items)
                for ct, items in wardrobe.of(1).cloth_wear.items()
            }
            with mock.patch.object(
                working, "put", wraps=working.put
            ) as put_spy:
                default_cloth.handle_wear_to_shower_locker(1, 5, change, NOW)
                cloth_puts = [
                    c
                    for c in put_spy.call_args_list
                    if c.args[1] == wardrobe.KEY
                ]
                dirty_puts = [
                    c for c in put_spy.call_args_list if c.args[1] == dirty.KEY
                ]
                self.assertLessEqual(len(cloth_puts), 2)
                self.assertEqual(len(dirty_puts), 0)

                wear_after = wardrobe.of(1).cloth_wear
                locker_after = wardrobe.of(1).cloth_locker_in_shower
                self.assertEqual(wear_after[0], (accessory_id,))
                self.assertEqual(wear_after[13], (1301,))
                for part in (5, 6, 8, 9, 10, 11):
                    self.assertEqual(wear_after[part], ())
                    self.assertEqual(
                        list(locker_after[part]), original_wear[part]
                    )

                put_spy.reset_mock()
                default_cloth.handle_get_shower_cloth(1, 5, change, NOW)
                self.assertEqual(put_spy.call_count, 1)
                self.assertIn(51, wardrobe.of(1).cloth_wear[0])
                self.assertEqual(wardrobe.of(1).cloth_wear[5], (551,))
                self.assertEqual(wardrobe.of(1).cloth_wear[8], (851,))
                self.assertEqual(wardrobe.of(1).cloth_wear[13], (1301,))

                put_spy.reset_mock()
                settle_default.handle_dirty_reset_in_shower(1, 5, change, NOW)
                default_cloth.handle_clean_locker_cloth_semen(1, 5, change, NOW)
                self.assertEqual(put_spy.call_count, 0)

                default_cloth.handle_wear_cloth_off_most(1, 5, change, NOW)
                put_spy.reset_mock()
                default_cloth.handle_shower_locker_to_wear(1, 5, change, NOW)
                self.assertEqual(put_spy.call_count, 1)
                for part in (5, 6, 8, 9, 10, 11):
                    self.assertEqual(
                        list(wardrobe.of(1).cloth_wear[part]),
                        original_wear[part],
                    )
                    self.assertEqual(
                        wardrobe.of(1).cloth_locker_in_shower[part], ()
                    )

                default_cloth.handle_wear_to_shower_locker(1, 5, change, NOW)
                put_spy.reset_mock()
                default_cloth.handle_shower_locker_to_dormitory_locker(
                    1, 5, change, NOW
                )
                self.assertEqual(put_spy.call_count, 1)
                self.assertEqual(
                    list(wardrobe.of(1).cloth_locker_in_dormitory[5]),
                    original_wear[5],
                )
                self.assertEqual(wardrobe.of(1).cloth_locker_in_shower[5], ())

    def test_dirty_reset_in_shower_preserves_partial_semen_retention(
        self,
    ) -> None:
        """存在身体污浊时，洗浴重置仍按比例保留特定部位精液并清零其余部位。"""
        change = game_type.CharacterStatusChange()
        with working.based_on(core.state()):
            with dirty.editing(1) as d:
                d.body_semen[0][1] = num.from_int(100)
                d.body_semen[0][2] = 3
                d.body_semen[6][1] = num.from_int(100)
                d.body_semen[6][2] = 3
                d.body_semen[15][1] = num.from_int(80)
                d.body_semen[15][2] = 2
            settle_default.handle_dirty_reset_in_shower(1, 5, change, NOW)
            self.assertEqual(dirty.body_semen_amount(1, 0), 0)
            self.assertEqual(dirty.body_semen_amount(1, 6), num.from_int(20))
            self.assertEqual(dirty.body_semen_amount(1, 15), num.from_int(80))

    def test_orgasm_judge_skips_editing_on_zero_pleasure_and_handles_edge_cases(
        self,
    ) -> None:
        """零快感非 H 跳过 h_state.editing；跨级快感、10 级额外绝顶与饮精绝顶均准确结算。"""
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

            status.set(1, 4, num.from_int(500))
            orgasm_settle.orgasm_judge(1, change)
            self.assertEqual(h_state.orgasm_level(1, 4), 2)

            abilities.talent(1)[31] = 1
            h_state.set(1, shoot_position_body=2)
            orgasm_settle.orgasm_judge(1, change)
            self.assertEqual(h_state.get(1, "shoot_position_body"), -1)
            self.assertTrue(
                any(
                    bid.startswith("m_orgasm_")
                    for bid in activity.second_behaviors(1)
                )
            )

            with h_state.editing(1) as hs:
                hs.orgasm_level[4] = 10
            extra_change = game_type.CharacterStatusChange()
            extra_change.status_data[4] = num.from_int(25000)
            orgasm_settle.orgasm_judge(1, extra_change)
            self.assertEqual(h_state.orgasm_level(1, 4), 11)
            self.assertEqual(h_state.get(1, "extra_orgasm_count"), 1)
            self.assertEqual(activity.second_behavior(1, "extra_orgasm"), 1)

    def test_mark_effect_skips_empty_notice_and_preserves_all_mark_triggers(
        self,
    ) -> None:
        """未达刻印阈值时跳过 h_state.view 且不发空提示；恐怖与无意识刻印边界均准确触发。"""
        change = game_type.CharacterStatusChange()
        with working.based_on(core.state()):
            with mock.patch.object(
                h_state, "view", wraps=h_state.view
            ) as view_spy:
                self.assertEqual(second_behavior.mark_effect(1, change), {})
                self.assertEqual(view_spy.call_count, 0)
                self.assertEqual(self.stories, [])

            terror_change = game_type.CharacterStatusChange()
            terror_change.status_data[18] = num.from_int(5000)
            self.assertEqual(second_behavior.mark_effect(1, terror_change), {})
            self.assertEqual(abilities.ability(1)[17], 1)
            self.assertEqual(activity.second_behavior(1, "terror_mark_1"), 1)
            self.assertEqual(self.stories, [])

            flags.set(1, unconscious_h=1)
            abilities.experience(1)[78] = 100
            notices = second_behavior.mark_effect(1, change)
            self.assertEqual(abilities.ability(1)[19], 4)
            self.assertEqual(abilities.ability(1)[33], 6)
            self.assertEqual(self.stories, [])
            self.assertEqual(list(notices), ["unconscious_mark_4"])
            self.assertEqual(len(notices["unconscious_mark_4"]), 1)
            piece = notices["unconscious_mark_4"][0]
            self.assertIsInstance(piece, Text)
            assert isinstance(piece, Text)
            self.assertTrue(piece.text.endswith("\n\n"))

    def test_repeated_noop_settle_and_wardrobe_updates_avoid_redundant_work(
        self,
    ) -> None:
        """批量重复调用 cloth_see、单字段服装写入、非 H 高潮与刻印检测时零多余写入与全表克隆。"""
        change = game_type.CharacterStatusChange()
        with working.based_on(core.state()):
            working.add_character("0")
            activity.set_target(0, 1)
            flags.set(0, is_h=1)
            flags.set(1, is_h=1)
            h_world = core.World.from_game_state(working.snapshot())
            cloth_see._maintain_cloth_see(
                h_world, (), frozenset(), "action_start"
            )
            h_world.journal.clear_feed()
            with (
                mock.patch.object(
                    wardrobe,
                    "clone_mutable_snapshot",
                    side_effect=AssertionError("unexpected full clone"),
                ),
                mock.patch.object(
                    h_state, "editing", wraps=h_state.editing
                ) as edit_spy,
                mock.patch.object(
                    h_state, "view", wraps=h_state.view
                ) as view_spy,
                mock.patch.object(working, "put", wraps=working.put) as put_spy,
                mock.patch.object(
                    core.World,
                    "set_struct_field",
                    autospec=True,
                    side_effect=core.World.set_struct_field,
                ) as write_spy,
                mock.patch.object(
                    core.World,
                    "set_table",
                    autospec=True,
                    side_effect=core.World.set_table,
                ) as table_spy,
            ):
                for _ in range(200):
                    cloth_see._maintain_cloth_see(
                        h_world, (), frozenset(), "action_start"
                    )
                self.assertEqual(write_spy.call_count, 0)
                self.assertEqual(table_spy.call_count, 0)
                self.assertEqual(h_world.journal.pending_feed_count, 0)
                self.assertEqual(core.world().journal.pending_feed_count, 0)
                self.assertEqual(put_spy.call_count, 0)

                for step in range(200):
                    visible = bool(step & 1)
                    wardrobe.set_part(1, "cloth_see", 6, visible)
                    wardrobe.set_part(1, "cloth_see", 6, visible)
                self.assertEqual(put_spy.call_count, 199)

                put_spy.reset_mock()
                for _ in range(200):
                    orgasm_settle.orgasm_judge(1, change)
                    second_behavior.mark_effect(1, change)
                self.assertEqual(edit_spy.call_count, 0)
                self.assertEqual(view_spy.call_count, 0)
                self.assertEqual(put_spy.call_count, 0)
                self.assertEqual(self.stories, [])
