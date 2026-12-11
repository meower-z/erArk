"""
存档列表面板（SeeSaveListPanel / SaveInfoDraw）拒绝处理与交互测试
==================================================================
使用 FastTestCase、临时存档目录与脚本化按钮应答驱动真实面板，覆盖：
- 含损坏手动槽位与 auto 槽位时打开列表、翻页、删除与覆盖的取消/确认及恢复后重绘；
- 标题界面（write_save=False）与 auto 槽位不提供覆盖入口，以及正常存档与读档流程；
- 存档头损坏但正文可读的 save.json 确认读档时不调用 input_load_save，直接展示记录的拒绝原因；
- 列表中显示正常但旧存档文件 "1" 损坏的槽位确认读档时展示拒绝提示且不崩溃、不改内核状态；
- 面板边界注入 TypeError / KeyError 时异常原样传播而不被吞掉。
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from Script.Config import normal_config
from Script.Core import constant, flow_handle, save_handle
from Script.Kernel import core
from Script.Modules.domains import country, playthrough
from Script.Modules.save_load import index
from Script.UI.Moudle import draw, view
from Script.UI.Panel import see_save_info_panel
from tests import kernel_data, legacy_save, npc_templates
from tests.fast.base import FastTestCase

WIDTH = 120
""" 传给存档列表面板的绘制宽度 """


class SavePanelDriver:
    """拦截按钮与 WaitDraw 绘制，按预设应答驱动存档列表面板并记录绘制文本。"""

    def __init__(self, case: unittest.TestCase) -> None:
        """
        绑定测试用例并初始化应答队列与页面、等待提示记录。
        Keyword arguments:
        case -- 用于断言的测试用例实例
        """
        self.case = case
        """ 用于执行断言的测试用例实例 """
        self.answers: list[str] = []
        """ 按消费顺序排列的预设按钮返回值队列 """
        self.drawn: list[str] = []
        """ 当前页面已绘制、尚未归档的按钮文本列表 """
        self.pages: list[list[str]] = []
        """ 每次应答前已绘制的各页按钮文本列表 """
        self.offers: list[list[str]] = []
        """ 每次应答时面板提供的按钮返回值列表副本 """
        self.waits: list[str] = []
        """ WaitDraw 绘制过的提示文本列表 """

    def bind(self, button: draw.Button | draw.CenterButton) -> None:
        """
        记录按钮文本，并经 flow_handle.bind_cmd 注册其回调与参数。
        Keyword arguments:
        button -- 正在绘制的按钮对象
        """
        self.drawn.append(button.text)
        flow_handle.bind_cmd(button.return_text, button.cmd_func, button.args)

    def wait(self, widget: draw.WaitDraw) -> None:
        """
        记录 WaitDraw 的提示文本而不阻塞等待输入。
        Keyword arguments:
        widget -- 正在绘制的 WaitDraw 对象
        """
        self.waits.append(widget.text)

    def answer(self, return_list: list[str], *args: object) -> str:
        """
        消费队首预设应答，归档当前页按钮并执行绑定的命令回调。
        Keyword arguments:
        return_list -- 面板本次提供的按钮返回值列表
        args -- 其余位置参数，本方法不使用
        Return arguments:
        str -- 本次消费的按钮返回值
        """
        self.case.assertTrue(
            self.answers, f"缺少预设应答，当前可选返回值为 {return_list}"
        )
        wanted = self.answers.pop(0)
        self.case.assertIn(wanted, return_list)
        self.pages.append(self.drawn)
        self.offers.append(list(return_list))
        self.drawn = []
        command = flow_handle.cmd_map.get(wanted, flow_handle.null_func)
        flow_handle.cmd_map.clear()
        command()
        return wanted


class SaveInfoPanelTest(FastTestCase):
    """存档列表面板与槽位拒绝行为测试。"""

    def setUp(self) -> None:
        """
        准备临时存档目录、独立 save_info.json、角色 0 与基础领域数据，
        并挂接按钮绘制与交互拦截驱动。
        """
        super().setUp()
        self.addCleanup(flow_handle.cmd_map.clear)
        self.enterContext(npc_templates.only(npc_templates.template()))
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        """ 本次测试使用的临时存档根目录 """
        self.enterContext(mock.patch.object(index, "SAVE_DIR", self.folder))
        self.enterContext(
            mock.patch.object(
                save_handle,
                "_get_save_info_path",
                lambda: os.path.join(self.folder, "save_info.json"),
            )
        )
        self.enterContext(mock.patch.object(core, "_events", []))
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "max_save", 6)
        )
        self.enterContext(
            mock.patch.object(normal_config.config_normal, "save_page", 3)
        )
        self.enterContext(mock.patch.object(view, "back_save_panel", False))
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.SAVE)
        )
        self.world.chara(0, "博士")
        kernel_data.written(country.fill)
        kernel_data.written(playthrough.reset_difficulty_and_birth)
        self.driver = SavePanelDriver(self)
        """ 驱动面板交互并记录按钮与提示文本的辅助对象 """
        for button_cls in (draw.Button, draw.CenterButton, draw.LeftButton):
            self.enterContext(
                mock.patch.object(
                    button_cls,
                    "draw",
                    autospec=True,
                    side_effect=self.driver.bind,
                )
            )
        self.enterContext(
            mock.patch.object(
                draw.WaitDraw,
                "draw",
                autospec=True,
                side_effect=self.driver.wait,
            )
        )
        self.enterContext(
            mock.patch.object(flow_handle, "askfor_all", self.driver.answer)
        )

    def write_corrupt_json(self, save_id: str, body: bytes = b"{bad") -> None:
        """
        向指定槽位写入损坏的 save.json。
        Keyword arguments:
        save_id -- 存档槽位 id
        body -- 写入 save.json 的原始字节
        """
        os.makedirs(index.path(save_id), exist_ok=True)
        with open(index.file(save_id, index.SAVE_FILE), "wb") as f:
            f.write(body)

    def write_corrupt_legacy(
        self, save_id: str, head_bytes: bytes = b""
    ) -> None:
        """
        向指定槽位写入含损坏文件 "0" 与占位文件 "1" 的旧存档。
        Keyword arguments:
        save_id -- 存档槽位 id
        head_bytes -- 写入文件 "0" 的原始字节
        """
        os.makedirs(index.path(save_id), exist_ok=True)
        with open(index.file(save_id, index.HEAD_FILE), "wb") as f:
            f.write(head_bytes)
        legacy_save.write_cache(save_id, legacy_save.old("Cache"))

    def run_panel(self, write_save: bool, *answers: str) -> None:
        """
        以给定读写模式和预设应答运行存档列表面板，结束后断言应答已全部消费。
        Keyword arguments:
        write_save -- 是否处于游戏内可写存档模式
        answers -- 按顺序执行的预设按钮返回值
        """
        self.driver.answers = list(answers)
        see_save_info_panel.SeeSaveListPanel(WIDTH, write_save).draw()
        self.assertEqual(self.driver.answers, [])

    def test_refused_manual_and_auto_slots_render_and_navigate_pages(
        self,
    ) -> None:
        """
        含损坏手动槽位、损坏 auto 槽位与第二页正常槽位时，列表可正常打开与翻页，
        auto 槽位菜单只含读取、删除与返回（不含覆盖），返回后切回主场景。
        """
        self.write_corrupt_json("0")
        self.write_corrupt_legacy("auto", b"cos\nsystem\n(Vecho bad\ntR.")
        save_handle.establish_save("3")

        self.run_panel(True, "4", "3", "auto", "2", "返回")

        page0_text = "\n".join(self.driver.pages[0])
        self.assertIn("No.auto 存档头无法读取", page0_text)
        self.assertIn("No.0 存档头无法读取", page0_text)

        page1_text = "\n".join(self.driver.pages[1])
        self.assertIn("No.auto 存档头无法读取", page1_text)
        self.assertIn("No.3", page1_text)
        self.assertIn("博士", page1_text)
        self.assertNotIn("No.3 存档头无法读取", page1_text)
        self.assertNotIn("No.0 存档头无法读取", page1_text)

        self.assertIn("No.0 存档头无法读取", "\n".join(self.driver.pages[2]))

        auto_menu = self.driver.pages[3]
        self.assertEqual(self.driver.offers[3], ["0", "1", "2"])
        self.assertTrue(any("读取" in item for item in auto_menu))
        self.assertTrue(any("删除" in item for item in auto_menu))
        self.assertTrue(any("返回" in item for item in auto_menu))
        self.assertFalse(any("覆盖" in item for item in auto_menu))
        self.assertEqual(view.now_panel_id, constant.Panel.IN_SCENE)

    def test_title_mode_hides_overwrite_on_refused_slot(self) -> None:
        """标题界面（write_save=False）下损坏槽位可选但菜单不含覆盖，退出不改主场景面板号。"""
        self.write_corrupt_json("0")

        self.run_panel(False, "0", "2", "返回")

        slot_menu = self.driver.pages[1]
        self.assertEqual(self.driver.offers[1], ["0", "1", "2"])
        self.assertTrue(any("读取" in item for item in slot_menu))
        self.assertTrue(any("删除" in item for item in slot_menu))
        self.assertTrue(any("返回" in item for item in slot_menu))
        self.assertFalse(any("覆盖" in item for item in slot_menu))
        self.assertEqual(view.now_panel_id, constant.Panel.SAVE)

    def test_refused_slot_delete_cancel_and_confirm_recovers_row(self) -> None:
        """损坏槽位取消删除后保持原状，确认删除后移除槽位并在重绘时恢复为空槽位。"""
        self.write_corrupt_json("0")
        self.write_corrupt_legacy("auto")

        self.run_panel(
            True,
            "0",
            "2",
            "1",
            "0",
            "2",
            "0",
            "auto",
            "1",
            "0",
            "返回",
        )

        self.assertIn("No.0 存档头无法读取", "\n".join(self.driver.pages[3]))
        self.assertFalse(save_handle.judge_save_file_exist("0"))
        self.assertFalse(save_handle.judge_save_file_exist("auto"))
        after_delete_page = "\n".join(self.driver.pages[6])
        self.assertNotIn("No.0 存档头无法读取", after_delete_page)
        self.assertIn("空槽位", after_delete_page)
        final_page = "\n".join(self.driver.pages[-1])
        self.assertNotIn("No.auto 存档头无法读取", final_page)

    def test_refused_slot_overwrite_cancel_and_confirm_recovers_row(
        self,
    ) -> None:
        """损坏槽位取消覆盖后保持拒绝展示，确认覆盖后写入新存档并在重绘时恢复正常摘要。"""
        self.write_corrupt_json("0")

        self.run_panel(True, "0", "1", "1", "0", "1", "0", "返回")

        self.assertIn("No.0 存档头无法读取", "\n".join(self.driver.pages[3]))
        recovered_page = "\n".join(self.driver.pages[-1])
        self.assertNotIn("No.0 存档头无法读取", recovered_page)
        self.assertIn("No.0", recovered_page)
        self.assertIn("博士", recovered_page)
        self.assertEqual(index.summary("0")["character_name"], "博士")

    def test_healthy_save_and_load_flow(self) -> None:
        """正常空槽位可直接新建存档并重绘最新标记，随后可在列表中确认读档并退出面板。"""
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 1, 3
        )
        self.run_panel(True, "1", "返回")

        saved_page = "\n".join(self.driver.pages[1])
        self.assertIn("No.1", saved_page)
        self.assertIn("博士", saved_page)
        self.assertIn("(新!)", saved_page)

        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 1, 1
        )
        self.driver.pages.clear()
        self.driver.offers.clear()
        self.run_panel(False, "1", "0", "0")

        self.assertEqual(self.driver.waits, [])
        self.assertFalse(view.back_save_panel)
        self.assertEqual(playthrough.setting(playthrough.DIFFICULTY, 1), 3)

    def test_refused_header_with_readable_json_body_skips_input_load_save(
        self,
    ) -> None:
        """
        save.json 仅存档头损坏（正文完整可读）时，确认读档不调用 input_load_save，
        直接通过 WaitDraw 显示已记录的拒绝原因并停留在列表。
        """
        save_handle.establish_save("0")
        path = index.file("0", index.SAVE_FILE)
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)

        for label, bad_field, bad_value in (
            ("bad save_time", "save_time", "not-a-time"),
            ("bad character_name", "character_name", 123),
        ):
            with self.subTest(label):
                mutated = json.loads(json.dumps(raw))
                mutated["head"][bad_field] = bad_value
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(mutated, f, ensure_ascii=False)
                self.driver.waits.clear()
                with mock.patch.object(
                    save_handle, "input_load_save"
                ) as load_spy:
                    self.run_panel(True, "0", "0", "1", "0", "0", "0", "返回")
                load_spy.assert_not_called()
                self.assertEqual(len(self.driver.waits), 1)
                self.assertIn("读档被拒绝", self.driver.waits[0])
                self.assertIn("存档 0 的存档头损坏", self.driver.waits[0])

    def test_healthy_row_with_corrupt_legacy_cache_refuses_on_load(
        self,
    ) -> None:
        """
        旧存档文件 "0" 正常而文件 "1" 损坏时，列表行先显示正常摘要，
        确认读档后以 WaitDraw 显示拒绝原因、保持内核状态不变且不崩溃退出。
        """
        save_handle.establish_save("0")
        legacy_save.to_legacy("0", legacy_save.old("Cache"))
        with open(index.file("0", index.CACHE_FILE), "wb") as f:
            f.write(b"cos\nsystem\n(Vecho bad\ntR.")

        before = core.world().snapshot_with_index()
        self.run_panel(False, "0", "0", "0", "返回")

        first_page = "\n".join(self.driver.pages[0])
        self.assertIn("No.0", first_page)
        self.assertIn("博士", first_page)
        self.assertNotIn("存档头无法读取", first_page)
        self.assertEqual(len(self.driver.waits), 1)
        self.assertIn("读档被拒绝", self.driver.waits[0])
        self.assertIn("0", self.driver.waits[0])
        self.assertIn(index.CACHE_FILE, self.driver.waits[0])
        self.assertEqual(core.world().snapshot_with_index(), before)

    def test_programming_errors_propagate_at_panel_boundary(self) -> None:
        """面板边界注入的 TypeError 与 KeyError 不会被拒绝捕获逻辑吞掉。"""
        save_handle.establish_save("0")

        with mock.patch.object(
            index, "summary", side_effect=TypeError("summary bug")
        ):
            with self.assertRaisesRegex(TypeError, "summary bug"):
                see_save_info_panel.SaveInfoDraw(
                    ["0", True], WIDTH, True, True, 0
                )

        with mock.patch.object(index, "summary", return_value={}):
            with self.assertRaises(KeyError):
                see_save_info_panel.SaveInfoDraw(
                    ["0", True], WIDTH, True, True, 0
                )

        for exc in (TypeError("load type bug"), KeyError("load key bug")):
            with self.subTest(exc=type(exc).__name__):
                self.driver.waits.clear()
                with mock.patch.object(
                    save_handle, "input_load_save", side_effect=exc
                ):
                    with self.assertRaises(type(exc)):
                        self.run_panel(False, "0", "0", "0")
                self.assertEqual(self.driver.waits, [])
