"""
PR #845 清理回归测试（#848-#855）
================================
- wardrobe（#848）：set_part / append / remove 遇未知字段抛出 AttributeError，不影响已有状态。
- dirty（#854）：set / clean_locker_semen / swap_cloth_and_locker_semen / adopt_old_save 写入的稀疏字典键序与 dirty_codec.encode 字节级一致。
- orgasm_judge（#850）：零快感配合负 orgasm_level 正常结算，饮精负差值与 10 级额外绝顶累计保真，无操作热路径零编辑零写入。
- mod 覆盖与非递增刻印阈值（#851/#852/#853/#855）：模块命名空间替换在 mark_effect、clothing、cloth_see 均生效，非递增阈值配置不漏升级。
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from Script.Config import game_config
from Script.Core import game_type, num
from Script.Design import attr_calculation, clothing, second_behavior
from Script.Kernel import core
from Script.Kernel.state import same_map
from Script.Modules.domains import abilities, activity, dirty, dirty_codec
from Script.Modules.domains import flags, h_state, status, wardrobe
from Script.Modules.gameplay_resolution import cloth_see
from plugins import working_buffer as working
from Script.Modules.save_load.legacy_pickle import LegacyObject
from Script.Settle import orgasm_settle
from tests import kernel_data
from tests.fast.base import FastTestCase


def _pick_cloth(part: int, *, accessory: bool = False) -> int:
    for cid, row in game_config.config_clothing_tem.items():
        if row.clothing_type == part and (row.tag == 6) is accessory:
            return cid
    raise LookupError(f"missing cloth for part {part}, accessory={accessory}")


@contextmanager
def _mod_replace(module: Any, name: str, replacement: Any) -> Generator[None]:
    """模拟 mod_manager 的 replace 方式替换模块命名空间中的函数并在退出时还原。"""
    orig = getattr(module, name)
    setattr(module, name, replacement)
    try:
        yield
    finally:
        setattr(module, name, orig)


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
            self.assertTrue(same_map(working.get("1", wardrobe.KEY), before))

    def test_dirty_fast_writers_preserve_canonical_payload(self) -> None:
        """dirty 快路径写入与旧档迁移均保持与 dirty_codec.encode 等价的稀疏持久化载荷（#854）。"""

        def assert_canonical(cid: int) -> None:
            stored = cast(
                Mapping[str, core.JSON], working.get(str(cid), dirty.KEY)
            )
            encoded = dirty_codec.encode(dirty.view(cid))
            self.assertEqual(set(stored.keys()), set(encoded.keys()))
            self.assertTrue(working.same(stored, encoded))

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
                set(stored_after_swap.keys()),
                {"cloth_locker_semen", "locker_init", "penis_dirty_dict"},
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
            vars(legacy_chara)["dirty"] = legacy_dirty
            migrated_chara = LegacyObject()
            dirty.adopt_old_save(
                {"character_data": {2: legacy_chara, 3: migrated_chara}}
            )
            assert_canonical(2)
            assert_canonical(3)
            self.assertEqual(
                set(
                    cast(Mapping[str, Any], working.get("2", dirty.KEY)).keys()
                ),
                {"locker_init", "penis_dirty_dict"},
            )
            self.assertEqual(
                set(
                    cast(Mapping[str, Any], working.get("3", dirty.KEY)).keys()
                ),
                {"locker_init", "penis_dirty_dict"},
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
            part_change.status_data[4] = num.from_int(5000)
            orgasm_settle.orgasm_judge(1, part_change)
            self.assertEqual(h_state.orgasm_level(1, 4), 10)
            self.assertEqual(h_state.view(1).extra_orgasm_feel[4], 5000)

            second_change = game_type.CharacterStatusChange()
            second_change.status_data[4] = num.from_int(16000)
            orgasm_settle.orgasm_judge(1, second_change)
            self.assertEqual(h_state.orgasm_level(1, 4), 11)
            self.assertEqual(h_state.get(1, "extra_orgasm_count"), 1)
            self.assertEqual(h_state.view(1).extra_orgasm_feel[4], 1000)

    def test_mark_effect_honors_module_override_for_mark_up_state(self) -> None:
        """mark_effect 响应 patch.object 与 mod 风格 setattr 对刻印状态计算函数的替换（#851）。"""
        change = game_type.CharacterStatusChange()
        with working.based_on(core.state()):
            with mock.patch.object(
                second_behavior,
                "get_now_state_all_value_and_text_from_mark_up_data",
                side_effect=lambda mid, cid: (
                    (100000, "") if mid == 10 else (0, "")
                ),
            ) as patched:
                second_behavior.mark_effect(1, change)
                self.assertEqual(patched.call_count, 4)
                self.assertEqual(abilities.ability(1)[14], 3)
                self.assertEqual(activity.second_behavior(1, "yield_mark_3"), 1)

            calls: list[int] = []

            def mod_mark_up(mid: int, cid: int) -> tuple[int, str]:
                calls.append(mid)
                return (100000, "") if mid == 41 else (0, "")

            with _mod_replace(
                second_behavior,
                "get_now_state_all_value_and_text_from_mark_up_data",
                mod_mark_up,
            ):
                second_behavior.mark_effect(1, change)
            self.assertEqual(calls, [10, 21, 41, 51])
            self.assertEqual(abilities.ability(1)[17], 3)
            self.assertEqual(activity.second_behavior(1, "terror_mark_3"), 1)

    def test_clothing_strip_honors_special_wear_override_pre_and_post(
        self,
    ) -> None:
        """chara_special_wear_cloth 被替换时兼顾脱衣前保护与脱衣后补穿，未替换保持单次写入（#852）。"""
        protected_top = wardrobe.of(1).cloth_wear[5][0]
        post_equip_id = 1302
        with working.based_on(core.state()):
            calls: list[int] = []

            def mod_special_wear(cid: int) -> list[int]:
                calls.append(cid)
                wear = wardrobe.of(cid).cloth_wear
                if not wear[8] and post_equip_id not in wear[13]:
                    wardrobe.append(cid, "cloth_wear", 13, post_equip_id)
                return [protected_top, post_equip_id]

            with mock.patch.object(
                clothing,
                "chara_special_wear_cloth",
                side_effect=mod_special_wear,
            ):
                clothing.get_cloth_wear_zero_except_need(1)
            self.assertEqual(len(calls), 2)
            self.assertIn(protected_top, wardrobe.of(1).cloth_wear[5])
            self.assertEqual(wardrobe.of(1).cloth_wear[8], ())
            self.assertIn(post_equip_id, wardrobe.of(1).cloth_wear[13])

            wardrobe.set_part(1, "cloth_wear", 8, [_pick_cloth(8)])
            wardrobe.set_part(1, "cloth_wear", 13, [])
            with _mod_replace(
                clothing, "chara_special_wear_cloth", mod_special_wear
            ):
                clothing.get_cloth_wear_zero_except_need(1)
            self.assertIn(protected_top, wardrobe.of(1).cloth_wear[5])
            self.assertIn(post_equip_id, wardrobe.of(1).cloth_wear[13])

            with mock.patch.object(
                working, "put", wraps=working.put
            ) as put_spy:
                clothing.get_shower_cloth(1)
            cloth_puts = [
                c for c in put_spy.call_args_list if c.args[1] == wardrobe.KEY
            ]
            self.assertEqual(len(cloth_puts), 1)

    def test_cloth_see_maintain_honors_seen_override(self) -> None:
        """cloth_see.seen 被 patch.object 或 setattr 替换时，提交期维护器使用替换结果更新 cloth_see（#853）。"""
        with working.based_on(core.state()):
            working.add_character("0")
            activity.set_target(0, 1)
            flags.set(0, is_h=1)
            flags.set(1, is_h=1)
            w = core.World.from_game_state(working.snapshot())
        with mock.patch.object(
            cloth_see, "seen", return_value={6: True, 9: False}
        ) as seen_mock:
            cloth_see._maintain_cloth_see(w, (), frozenset(), "action_start")
            seen_mock.assert_called_once_with(1)
        self.assertEqual(
            dict(wardrobe.of(1, w.snapshot()).cloth_see), {6: True, 9: False}
        )

        with _mod_replace(cloth_see, "seen", lambda cid: {6: True, 9: True}):
            cloth_see._maintain_cloth_see(w, (), frozenset(), "action_start")
        self.assertEqual(
            dict(wardrobe.of(1, w.snapshot()).cloth_see), {6: True, 9: True}
        )

        w.journal.clear_feed()
        with (
            mock.patch.object(cloth_see, "seen", return_value={}),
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
            self.assertEqual(core.world().journal.pending_feed_count, 0)

    def test_mark_effect_handles_non_monotonic_mark_thresholds(self) -> None:
        """自定义非递增刻印阈值下，高于低阈值高阶刻印的进度不被 1 级预检拦截（#855）。"""
        custom_cfg: dict[int, Any] = dict(game_config.config_mark_up_data)
        for mid, val in (
            (10, 50000),
            (11, 5000),
            (12, 80000),
            (21, 50000),
            (22, 60000),
            (23, 4000),
            (41, 50000),
            (42, 4000),
            (43, 80000),
            (51, 50000),
            (52, 60000),
            (53, 4000),
        ):
            custom_cfg[mid] = SimpleNamespace(need_state_all_value=val)

        with (
            working.based_on(core.state()),
            mock.patch.object(game_config, "config_mark_up_data", custom_cfg),
        ):
            self.world.chara(2, "屈服零级")
            status.set(1, 10, num.from_int(6000))
            abilities.ability(1)[14] = 1
            abilities.ability(1)[15] = 2
            abilities.ability(1)[17] = 1
            abilities.ability(1)[18] = 2
            change = game_type.CharacterStatusChange()
            change.status_data[17] = num.from_int(1000)
            change.status_data[18] = num.from_int(1000)
            change.status_data[20] = num.from_int(1000)
            second_behavior.mark_effect(1, change)
            self.assertEqual(abilities.ability(1)[14], 2)
            self.assertEqual(activity.second_behavior(1, "yield_mark_2"), 1)
            self.assertEqual(abilities.ability(1)[15], 3)
            self.assertEqual(activity.second_behavior(1, "pain_mark_3"), 1)
            self.assertEqual(abilities.ability(1)[17], 2)
            self.assertEqual(activity.second_behavior(1, "terror_mark_2"), 1)
            self.assertEqual(abilities.ability(1)[18], 3)
            self.assertEqual(activity.second_behavior(1, "hate_mark_3"), 1)

            status.set(2, 10, num.from_int(6000))
            second_behavior.mark_effect(2, game_type.CharacterStatusChange())
            self.assertEqual(abilities.ability(2)[14], 2)
            self.assertEqual(activity.second_behavior(2, "yield_mark_2"), 1)
