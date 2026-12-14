"""
领域读档复位修补集成测试
========================
验证原挂在静态检查系统下的全部 10 条保守读档修补已迁入对应领域模块，并在读档复位
（core.reset_state(..., {"cause": "load", ...})）中自动执行、幂等收敛，且修复后的状态
通过对应静态检查项；同时验证数值与群交自慰修补保留 debug 模式豁免，结构损坏修补无条件执行。
"""

from fractions import Fraction
from typing import Any, cast
from unittest import mock

from Script.Config import game_config
from Script.Core import num, save_handle
from Script.Design import character_behavior
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    chara_life,
    flags,
    modes,
    needs,
    power,
    wardrobe,
    work,
)
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import actions
from Script.Modules.save_load import reset
from Script.System.Dormitory_System import common as dormitory_common
from plugins.game_state_invariant_check.check_registry import get_all_checks
from tests import kernel_data
from tests.fast.base import FastTestCase


def _pick_cloth_ids() -> tuple[int, int, int, int, int]:
    valid_slots = set(wardrobe.clone_mutable_snapshot(0).cloth_wear)
    by_slot: dict[int, list[int]] = {}
    for cid, item in game_config.config_clothing_tem.items():
        slot = getattr(item, "clothing_type", None)
        if cid and isinstance(slot, int) and slot in valid_slots:
            by_slot.setdefault(slot, []).append(cid)
    slots = sorted(slot for slot, ids in by_slot.items() if len(ids) >= 2)
    first_slot, second_slot = slots[0], slots[1]
    return (
        first_slot,
        by_slot[first_slot][0],
        second_slot,
        by_slot[second_slot][0],
        by_slot[second_slot][1],
    )


class LoadResetRepairsTest(FastTestCase):
    """验证 10 条迁移后的领域读档修补经读档复位运行、幂等并满足静态检查契约"""

    def setUp(self) -> None:
        """建立基础测试角色并配置无界面读档复位管线"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.enterContext(
            mock.patch.dict(reset._frontend, {"panel": lambda new, _why: new})
        )
        for mod, attr, fn in (
            (save_handle, "install_save", lambda *_a: None),
            (save_handle, "exact_stats", lambda *_a: None),
            (actions, "project", lambda new: new),
            (character_behavior, "settle_player_target", lambda: None),
        ):
            self.enterContext(mock.patch.object(mod, attr, fn))
        core.load(backend_load_order.BACKEND_LOAD_ORDER)

    def run_load_reset(self) -> core.GameState:
        """执行一次真实读档复位（cause='load'）并返回复位后的 GameState"""
        core.reset_state(
            core.world().snapshot_with_index(), {"cause": "load", "save": "1"}
        )
        return core.world().snapshot_with_index()

    def failures(self, check_id: str) -> list[Any]:
        """在当前 GameState 上运行指定静态检查项并返回全部失败记录"""
        _name, run = get_all_checks()[check_id]
        with kernel_data.scratch():
            return run()

    def test_load_migrates_legacy_body_needs_before_repairs(self) -> None:
        with kernel_data.writing():
            core.world().set_table(
                "1",
                needs.LEGACY_KEY,
                {"hunger": 520_000, "tired": num.from_int(180), "angry": -4},
            )
            core.world().delete_table("1", needs.KEYS["tired"])
            core.world().delete_table("1", needs.KEYS["angry"])
        loaded = self.run_load_reset()
        self.assertEqual(hunger.get(1, loaded), 520_000)
        self.assertEqual(needs.of(1, loaded)["tired"], num.from_int(160))
        self.assertEqual(needs.of(1, loaded)["angry"], 0)
        self.assertNotIn(needs.LEGACY_KEY, loaded.characters["1"].data)

    def test_needs_bounds_and_angry_repair_via_load_reset(self) -> None:
        """NUM-27 与 SUPP-05：读档复位钳制越界需求与负愤怒，保留合法分数，幂等且 debug 豁免"""
        kernel_data.put(
            needs.set,
            1,
            tired=num.exact(Fraction(321, 2)),
            sleep=cast(Any, True),
            drunk=num.exact(Fraction(7, 3)),
            angry=-4,
        )
        kernel_data.put(hunger.set, 1, num.from_int(-5))
        self.assertTrue(self.failures("NUM-27"))
        self.assertTrue(self.failures("SUPP-05"))

        repaired = self.run_load_reset()
        stats = needs.of(1, repaired)
        self.assertEqual(stats["tired"], num.from_int(160))
        self.assertEqual(hunger.get(1, repaired), 0)
        self.assertEqual(stats["sleep"], 0)
        self.assertEqual(stats["drunk"], num.exact(Fraction(7, 3)))
        self.assertEqual(stats["angry"], 0)
        self.assertEqual(self.failures("NUM-27"), [])
        self.assertEqual(self.failures("SUPP-05"), [])

        again = self.run_load_reset()
        self.assertEqual(again.characters, repaired.characters)

        kernel_data.put(modes.set_debug, True)
        kernel_data.put(needs.set, 1, tired=num.from_int(999), angry=-9)
        in_debug = self.run_load_reset()
        self.assertEqual(needs.of(1, in_debug)["tired"], num.from_int(999))
        self.assertEqual(needs.of(1, in_debug)["angry"], -9)

    def test_wardrobe_repairs_via_load_reset(self) -> None:
        """BODY-02/03/35：读档复位清理非法服装、归正错位、去重槽位并过滤模板，debug 下仍生效"""
        slot_a, id_a, slot_b, id_b1, id_b2 = _pick_cloth_ids()
        missing_id = max(game_config.config_clothing_tem) + 999

        with kernel_data.writing():
            cloth = wardrobe.clone_mutable_snapshot(1)
            cloth.cloth_wear[slot_a] = [
                0,
                missing_id,
                id_b1,
                id_b2,
                id_a,
                id_a,
            ]
            cloth.cloth_wear[slot_b] = [id_b1]
            cloth.cloth_off[slot_a] = [id_a, id_a]
            cloth.clothing_tem = [id_a, missing_id, id_b1]
            wardrobe.put(1, cloth)

        self.assertTrue(self.failures("BODY-02"))
        self.assertTrue(self.failures("BODY-03"))
        self.assertTrue(self.failures("BODY-35"))

        kernel_data.put(modes.set_debug, True)
        repaired = self.run_load_reset()
        view = wardrobe.of(1, repaired)
        self.assertEqual(view.cloth_wear[slot_a], (id_a,))
        self.assertEqual(view.cloth_wear[slot_b], (id_b1, id_b2))
        self.assertEqual(view.cloth_off[slot_a], (id_a,))
        self.assertEqual(view.clothing_tem, (id_a, id_b1))
        self.assertEqual(self.failures("BODY-02"), [])
        self.assertEqual(self.failures("BODY-03"), [])
        self.assertEqual(self.failures("BODY-35"), [])

        again = self.run_load_reset()
        self.assertEqual(again.characters, repaired.characters)

    def test_power_main_operators_repair_via_load_reset(self) -> None:
        """ISLAND-28：读档复位清空不存在、非调控员与重复的主调控员槽位并幂等收敛"""
        self.world.chara(2, "干员乙")
        kernel_data.put(chara_life.work_type.set, 1, power.OPERATOR_WORK)
        kernel_data.put(chara_life.work_type.set, 2, 0)
        kernel_data.put(power.set_plant, main_operators=(1, 9999, 2, 1))
        self.assertTrue(self.failures("ISLAND-28"))

        repaired = self.run_load_reset()
        self.assertEqual(power.plant(repaired)["main_operators"], (1, 0, 0, 0))
        self.assertEqual(self.failures("ISLAND-28"), [])

        again = self.run_load_reset()
        self.assertEqual(again.data, repaired.data)

    def test_permanent_dormitory_repair_via_load_reset(self) -> None:
        """PLACE-28：读档复位清空与当前宿舍相同的登记宿舍，保留不同路径的登记宿舍"""
        self.world.chara(2, "干员乙")
        rooms = [
            path
            for _, path in dormitory_common.get_open_dormitory_rooms_by_layer()[
                1
            ]
        ]
        room_a, room_b = rooms[0], rooms[1]
        kernel_data.put(chara_life.dormitory.set, 1, room_a)
        kernel_data.put(chara_life.permanent_dormitory.set, 1, room_a)
        kernel_data.put(chara_life.dormitory.set, 2, room_b)
        kernel_data.put(chara_life.permanent_dormitory.set, 2, room_a)
        self.assertTrue(self.failures("PLACE-28"))

        repaired = self.run_load_reset()
        self.assertEqual(chara_life.permanent_dormitory(1, repaired), "")
        self.assertEqual(chara_life.permanent_dormitory(2, repaired), room_a)
        self.assertEqual(self.failures("PLACE-28"), [])

        again = self.run_load_reset()
        self.assertEqual(again.characters, repaired.characters)

    def test_warden_reference_repair_via_load_reset(self) -> None:
        """ISLAND-29：读档复位将悬空监狱长改指唯一 191 岗位干员，无唯一候选时归零"""
        self.world.chara(2, "干员乙")
        self.world.chara(3, "干员丙")
        kernel_data.put(chara_life.work_type.set, 2, work.WARDEN_WORK)
        kernel_data.put(work.set_warden, 1)
        self.assertTrue(self.failures("ISLAND-29"))

        repaired = self.run_load_reset()
        self.assertEqual(work.warden(repaired), 2)
        self.assertEqual(self.failures("ISLAND-29"), [])

        again = self.run_load_reset()
        self.assertEqual(again.data, repaired.data)

        kernel_data.put(chara_life.work_type.set, 3, work.WARDEN_WORK)
        kernel_data.put(work.set_warden, 9999)
        cleared = self.run_load_reset()
        self.assertEqual(work.warden(cleared), 0)

    def test_stale_group_masturbate_repair_via_load_reset(self) -> None:
        """HGROUP-12：非群交非 H 残留的 masturebate=3 在读档复位归零；H 中、群交中与 debug 豁免"""
        self.world.chara(2, "干员乙")
        kernel_data.put(flags.set, 1, masturebate=3, is_h=False)
        self.assertTrue(self.failures("HGROUP-12"))

        repaired = self.run_load_reset()
        self.assertEqual(flags.get(1, "masturebate", repaired), 0)
        self.assertEqual(self.failures("HGROUP-12"), [])

        again = self.run_load_reset()
        self.assertEqual(again.characters, repaired.characters)

        kernel_data.put(flags.set, 2, masturebate=3, is_h=True)
        still_h = self.run_load_reset()
        self.assertEqual(flags.get(2, "masturebate", still_h), 3)

        kernel_data.put(modes.set_group_sex, True)
        kernel_data.put(flags.set, 1, masturebate=3, is_h=False)
        in_group = self.run_load_reset()
        self.assertEqual(flags.get(1, "masturebate", in_group), 3)

        kernel_data.put(modes.set_group_sex, False)
        kernel_data.put(modes.set_debug, True)
        in_debug = self.run_load_reset()
        self.assertEqual(flags.get(1, "masturebate", in_debug), 3)

    def test_overcrowded_dormitory_repair_via_load_reset(self) -> None:
        """ISLAND-20：读档复位重分配超员普通宿舍的第 3 名常规住户，不改动特殊住宿角色"""
        self.world.chara(2, "干员乙")
        self.world.chara(3, "干员丙")
        self.world.chara(4, "访客丁")
        rooms = [
            path
            for _, path in dormitory_common.get_open_dormitory_rooms_by_layer()[
                1
            ]
        ]
        room_a = rooms[0]
        for cid in (1, 2, 3, 4):
            kernel_data.put(chara_life.dormitory.set, cid, room_a)
        kernel_data.put(flags.set, 4, vistor=1)
        self.assertTrue(self.failures("ISLAND-20"))

        repaired = self.run_load_reset()
        self.assertEqual(chara_life.dormitory(1, repaired), room_a)
        self.assertEqual(chara_life.dormitory(2, repaired), room_a)
        moved_room = chara_life.dormitory(3, repaired)
        self.assertNotEqual(moved_room, room_a)
        self.assertIn(moved_room, rooms)
        self.assertEqual(chara_life.dormitory(4, repaired), room_a)

        kernel_data.put(chara_life.dormitory.set, 4, "")
        self.assertEqual(self.failures("ISLAND-20"), [])

        again = self.run_load_reset()
        self.assertEqual(
            chara_life.dormitory(3, again), chara_life.dormitory(3, repaired)
        )
