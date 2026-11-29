# -*- coding: UTF-8 -*-
"""
基地的岗位名册与监狱长（work 与 base.warden）
=============================================
- 岗位名册由在编干员与各自岗位即时派生，跳过 0 号玩家并按角色id升序排列。招聘专员名单即
  岗位 71 的名册，在岗人数不含无岗位干员。刷新时将监狱长更新为 191 岗位干员，
  无 191 岗位时保持监狱长不变。
- 玩家选择里的刷新不写入名册，换岗后再刷新同样零写入，且岗位 71 名册即时反映新成员。
- 读档：旧存档的罗德岛对象带有 V5_WORK 属性时，只保留监狱长并删除这组属性，岗位名册仍由
  角色状态派生。当前存档的对象没有这组属性时，状态不变。
- 自检：ISLAND-07 在岗位合法时不报、角色岗位为非法值时报。
  ISLAND-29 修复将悬空监狱长修正为 4 号。
"""

from Script.Design import basement
from Script.Modules.domains import chara_life, roster, work
from Script.Modules.gameplay_resolution import working
from Script.Modules.save_load import upgrade
from Script.Modules.save_load.legacy_pickle import LegacyObject
from Script.Test.Static_Check import repair
from Script.Test.Static_Check.check_registry import get_all_checks
from tests import kernel_data
from tests.fast.base import FastTestCase

JOBS = {1: 71, 2: 0, 3: 71, 4: 191, 5: 22, 6: 71}
""" 角色id到岗位id：三名招聘专员、一名无岗位、一名监狱长、一名检修 """
ROSTERS = {0: (2,), 22: (5,), 71: (1, 3, 6), 191: (4,)}
""" JOBS 中六名在编干员按岗位id与角色id升序派生出的预期岗位名册 """


class WorkRostersTest(FastTestCase):
    """岗位名册派生、监狱长刷新、选择刷新零写入、旧档导入与自检测试"""

    def setUp(self) -> None:
        """博士与 JOBS 里的六名干员，各自的岗位按 JOBS 设好，都在编"""
        super().setUp()
        self.world.chara(0, "博士")
        for cid, job in JOBS.items():
            kernel_data.put(
                chara_life.work_type.set,
                self.world.chara(cid, f"干员{cid}").cid,
                job,
            )

    def flagged(self, check_id: str) -> bool:
        """
        跑一项自检
        Keyword arguments:
        check_id -- 检查编号
        Return arguments:
        bool -- 这项检查报了问题时为 True
        """
        _name, run = get_all_checks()[check_id]
        return bool(run())

    def test_rosters_derive_from_jobs(self) -> None:
        """岗位名册按id升序，无人岗为空，在岗 5 人，刷新后监狱长是 4 号。0 号玩家在编且岗位为 71 时不入任何名册"""
        kernel_data.put(roster.add, 0)
        kernel_data.put(chara_life.work_type.set, 0, work.HR_WORK)
        self.assertEqual(work.rosters(), ROSTERS)
        self.assertEqual(work.roster(work.HR_WORK), (1, 3, 6))
        self.assertEqual(work.roster(131), ())
        self.assertEqual(work.people_now(), 5)
        kernel_data.written(basement.update_work_people)
        self.assertEqual(work.warden(), 4)

    def test_warden_kept_without_191(self) -> None:
        """监狱长换了岗位后再刷新，没有别人是 191，监狱长仍是她"""
        kernel_data.written(basement.update_work_people)
        kernel_data.put(chara_life.work_type.set, 4, 0)
        kernel_data.written(basement.update_work_people)
        self.assertEqual(work.warden(), 4)
        self.assertEqual(work.roster(191), ())

    def test_pick_refresh_writes_nothing(self) -> None:
        """玩家选择中调用刷新无论是否换岗均不产生写入，且岗位 71 名册即时包含新指派的 2 号干员"""
        kernel_data.written(basement.update_work_people)
        pick = working.open_pick()
        basement.update_work_people()
        self.assertEqual(working.close_pick(pick), ())
        kernel_data.put(chara_life.work_type.set, 2, 71)
        pick = working.open_pick()
        basement.update_work_people()
        self.assertEqual(working.close_pick(pick), ())
        self.assertEqual(work.roster(71), (1, 2, 3, 6))

    def test_old_island_keeps_only_warden(self) -> None:
        """旧存档对象带 V5_WORK 属性时，导入只写入监狱长 4 号并删去全部旧属性，名册由角色岗位派生"""
        island = LegacyObject()
        vars(island).update(
            all_work_npc_set={0: set(), 71: {6, 3, 8}, 22: {8, 5}},
            work_people_now=6,
            hr_operator_ids_list=[3, 8, 6],
            current_warden_id=4,
        )
        with kernel_data.writing():
            upgrade.adopt_work({"rhodes_island": island})
        self.assertEqual(work.rosters(), ROSTERS)
        self.assertEqual(work.warden(), 4)
        self.assertEqual(set(upgrade.V5_WORK) & set(vars(island)), set())

    def test_current_island_keeps_state(self) -> None:
        """当前存档的罗德岛对象没有名册属性。GameState 里的名册与监狱长不变"""
        kernel_data.written(basement.update_work_people)
        before = (work.rosters(), work.warden())
        with kernel_data.writing():
            upgrade.adopt_work({"rhodes_island": LegacyObject()})
        self.assertEqual((work.rosters(), work.warden()), before)

    def test_island_checks_and_repair(self) -> None:
        """
        ISLAND-07 在岗位合法时不报、角色岗位设为非法值 99999 时报。
        ISLAND-29 修复将悬空监狱长修正为 4 号
        """
        self.assertFalse(self.flagged("ISLAND-07"))
        kernel_data.put(chara_life.work_type.set, 5, 99999)
        self.assertTrue(self.flagged("ISLAND-07"))
        with kernel_data.writing():
            work.set_warden(1)
        self.assertTrue(self.flagged("ISLAND-29"))
        with kernel_data.writing():
            repair.repair_warden_reference()
        self.assertEqual(work.warden(), 4)
