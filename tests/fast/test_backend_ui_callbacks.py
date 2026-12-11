"""
后端界面回调登记测试
====================
验证设定表补齐提示与 Reset 前端步骤通过登记函数接入界面。
"""

from unittest import mock

from Script.Core import get_text, io_init, save_handle
from Script.Design import attr_calculation
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import playthrough
from Script.Modules.gameplay_resolution import new_round_inherit_service
from Script.Modules.save_load import reset
from Script.Protocol import (
    ScriptedUiPort,
    StoryPacket,
    TextOp,
    default_first_option,
)
from tests import kernel_data
from tests.fast.base import FastTestCase


class BackendUiCallbacksTest(FastTestCase):
    """验证 playthrough 提示回调与 reset 前端步骤的登记行为"""

    def setUp(self) -> None:
        """载入游戏模块，写满生殖方式表，并接入记录后端事件的 ScriptedUiPort"""
        super().setUp()
        core.load(load_order.LOAD_ORDER)
        self.default = attr_calculation.get_difficulty_setting_zero()
        self.missing = min(self.default)
        with kernel_data.writing():
            playthrough.set_settings(
                playthrough.BIRTH_TYPE,
                attr_calculation.get_birth_type_setting_zero(),
            )
        self.port = ScriptedUiPort(default_first_option())
        io_init.configure(self.port)
        self.text = get_text._("\n难度设置已更新，如有需要请手动修改\n")

    def adopt(self) -> int:
        """
        写入缺少一项的难度表，并以版本 12 的空存档字典调用 adopt_old_save
        Return arguments:
        int -- adopt_old_save 返回的项数
        """
        partial = dict(self.default)
        del partial[self.missing]
        with kernel_data.writing():
            playthrough.set_settings(playthrough.DIFFICULTY, partial)
        with kernel_data.writing():
            count = playthrough.adopt_old_save({}, 12)
        return count

    def test_fill_publishes_gold_notice(self) -> None:
        """验证补齐难度表时发出一个只含 gold_enrod 样式提示段的故事包，且齐全的生殖方式表不触发提示"""
        self.assertEqual(self.adopt(), 1)
        self.assertEqual(
            [
                (type(event), event.notice, event.story)
                for event in self.port.events
                if isinstance(event, StoryPacket)
            ],
            [(StoryPacket, (TextOp(self.text, ("gold_enrod",)),), ())],
        )
        self.assertEqual(len(self.port.events), 1)
        self.assertEqual(
            playthrough.settings(playthrough.DIFFICULTY), self.default
        )

    def test_fill_without_ui_and_with_handler(self) -> None:
        """
        验证未登记回调时能补齐设定表且不触发绘制。
        随后验证通过 on_filled 登记的函数会收到提示文本且不触发界面绘制。
        """
        with mock.patch.object(playthrough, "_notices", []):
            self.assertEqual(self.adopt(), 1)
            self.assertEqual(
                playthrough.settings(playthrough.DIFFICULTY), self.default
            )
            self.assertEqual(self.port.events, [])
            seen: list[str] = []
            playthrough.on_filled(seen.append)
            self.assertEqual(self.adopt(), 1)
            self.assertEqual(seen, [self.text])
            self.assertEqual(self.port.events, [])

    def test_frontend_registers_only_panel(self) -> None:
        """验证加载游戏模块后 reset 前端步骤注册表仅包含 panel"""
        self.assertEqual(set(reset._frontend), {"panel"})

    def test_frontend_step_missing_raises(self) -> None:
        """验证新周目 Reset 缺 panel 登记时在 build 前报 RuntimeError 且不改变内核状态"""
        before = core.world().snapshot_with_index()
        empty = core.GameState(before.clock)
        build = mock.MagicMock()
        with (
            mock.patch.object(new_round_inherit_service, "build", build),
            mock.patch.object(reset, "_frontend", {}),
            self.assertRaisesRegex(RuntimeError, "panel"),
        ):
            core.reset_state(empty, {"cause": "new_round", "inherit": {}})
        build.assert_not_called()
        self.assertEqual(core.world().snapshot_with_index(), before)

    def test_new_round_rejects_non_mapping_inherit(self) -> None:
        """验证新周目 inherit 非映射时在 build 前报 TypeError 且不改变内核状态"""
        before = core.world().snapshot_with_index()
        empty = core.GameState(before.clock)
        build = mock.MagicMock()
        with (
            mock.patch.object(new_round_inherit_service, "build", build),
            self.assertRaises(TypeError),
        ):
            core.reset_state(empty, {"cause": "new_round", "inherit": (1,)})
        build.assert_not_called()
        self.assertEqual(core.world().snapshot_with_index(), before)

    def test_missing_panel_stops_load_before_install(self) -> None:
        """验证读档 Reset 缺 panel 登记时在 install_save 前报 RuntimeError 且不改变内核状态"""
        before = core.world().snapshot_with_index()
        empty = core.GameState(before.clock)
        install = mock.MagicMock()
        with (
            mock.patch.object(save_handle, "install_save", install),
            mock.patch.object(reset, "_frontend", {}),
            self.assertRaisesRegex(RuntimeError, "panel"),
        ):
            core.reset_state(empty, {"cause": "load", "save": "1"})
        install.assert_not_called()
        self.assertEqual(core.world().snapshot_with_index(), before)
