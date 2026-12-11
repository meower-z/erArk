"""
界面视图打开与绘制不写游戏状态
==============================
- 动力系统管理的概览、发电设施管理与蓄电池管理绘制到按下「返回」，
  缓冲区里没有写入。储能超限且动力区 1 级配 5 台副源石反应炉时同样如此。
- 体检报告绘制到按下「返回」，缓冲区里没有写入。
- 玩家查看体检报告时，交互对象记入出具过体检报告的干员名单。
- 身体管理页绘制到按下「返回」，缓冲区里没有写入且已有管理项保持开启。
- 群交模板编辑页在首次等待输入前没有写入，按下「返回」后清理半选槽位。
"""

from unittest import mock

from Script.Core import flow_handle
from Script.Design import attr_calculation
from Script.Modules.domains import achievement, body_manage, h_state
from Script.Modules.domains import inventory, power
from Script.UI.Panel import group_sex_panel, manage_power_system_panel
from Script.UI.Panel import physical_check_and_manage
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

NPC = 1
""" 玩家的交互对象编号 """
WIDTH = 100
""" 面板宽度 """
CORSET = 3
"""测试用的身体管理项目编号（编号 3）。"""


def _back(return_list: list[str], *args: object) -> str:
    """
    模拟玩家按下「返回」按钮
    Keyword arguments:
    return_list -- 面板按钮的返回值列表，必须包含「返回」
    Return arguments:
    str -- 字符串「返回」
    """
    if "返回" not in return_list:
        raise AssertionError(f"按钮里没有「返回」：{return_list}")
    return "返回"


class PanelViewsWriteNothing(FastTestCase):
    """验证动力系统、体检报告、身体管理页与群交编辑页打开绘制不写游戏状态。"""

    def setUp(self) -> None:
        """建立博士与一名作为交互对象的干员，并将面板选项输入固定为按下「返回」"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        aim(0, NPC)
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", _back))

    def test_power_panels(self) -> None:
        """储能超限且动力区 1 级配 5 台副源石反应炉时，动力系统三个界面绘制结束均无缓冲区写入"""
        kernel_data.set_facility_level(1, 1)
        kernel_data.put(power.set_plant, aux_reactors=5, batteries=(1, 0, 0))
        top = power.storage_levels("电池容量", int, 0)[0]
        kernel_data.put(power.set_storage, top + 7)
        panel = manage_power_system_panel.Manage_Power_System_Panel(WIDTH)
        for view in (panel.draw, panel._panel_facilities, panel._panel_battery):
            with self.subTest(view.__name__):
                with kernel_data.scratch() as w:
                    before_writes = w.journal.pending_feed_count
                    view()
                    self.assertEqual(
                        w.journal.pending_feed_count, before_writes
                    )

    def test_physical_report(self) -> None:
        """draw_report 绘制体检报告不产生缓冲区写入。check_physcial_report 将交互对象记入体检报告干员名单"""
        panel = physical_check_and_manage.Physical_Check_And_Manage_Panel(WIDTH)
        with kernel_data.scratch() as w:
            before_writes = w.journal.pending_feed_count
            panel.draw_report(NPC)
            self.assertEqual(w.journal.pending_feed_count, before_writes)
        with kernel_data.scratch():
            panel.check_physcial_report()
            self.assertIn(NPC, achievement.get("body_report_chara_count_list"))

    def test_body_manage_page(self) -> None:
        """验证打开身体管理页并直接返回时无缓冲区写入，且已有开启项不变。"""
        for cid in (0, NPC):
            kernel_data.put(
                inventory.replace_items,
                cid,
                attr_calculation.get_item_zero({}),
            )
        kernel_data.put(body_manage.set, NPC, CORSET, 1)
        panel = physical_check_and_manage.Physical_Check_And_Manage_Panel(WIDTH)
        with kernel_data.scratch() as w:
            before_writes = w.journal.pending_feed_count
            panel.manage_target_physical(NPC)
            self.assertEqual(w.journal.pending_feed_count, before_writes)
        self.assertEqual(body_manage.of(NPC)[CORSET], 1)

    def test_group_sex_editor(self) -> None:
        """验证群交编辑页首次等待输入前无写入，按下「返回」后清理半选槽位。"""
        with kernel_data.writing(), h_state.editing(0) as hs:
            hs.group_sex_body_template_dict["A"][0]["mouth"] = [NPC, -1]
        seen: list[int] = []

        def look_then_back(return_list: list[str], *args: object) -> str:
            """记录当前投机块内新增写入次数，再模拟玩家按下「返回」。"""
            seen.append(w.journal.pending_feed_count - before_writes)
            return _back(return_list)

        with kernel_data.scratch() as w:
            before_writes = w.journal.pending_feed_count
            with mock.patch.object(flow_handle, "askfor_all", look_then_back):
                group_sex_panel.Edit_Group_Sex_Temple_Panel(WIDTH).draw()
            template = h_state.view(0).group_sex_body_template_dict["A"]
        self.assertEqual(seen, [0])
        self.assertEqual(template[0]["mouth"], [-1, -1])
