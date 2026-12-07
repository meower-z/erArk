# -*- coding: UTF-8 -*-
"""
主场景面板静态自检门控测试
==========================
验证 InScenePanel 在开启系统设置 14（游戏状态自检）时：
- 初次进入主场景运行一次 run_turn_check()，关闭开关时不运行；
- 纯 UI 重绘（头像/姓名切换目标、展开/收起面板栏、指令分类过滤、场景角色翻页）跳过自检；
- 推进游戏时间、执行玩家指令或角色自定义指令（含时停与 0 分钟指令）后重新运行自检；
- 离开主场景进入其他面板再返回，或读档重置状态（core.reset_state）后重新运行自检。
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, flow_handle, io_init
from Script.Design import attr_calculation, character_behavior, update
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import activity, identity, inventory, modes
from Script.Modules.gameplay_resolution import actions, time_hooks
from Script.Modules.tk_ui import player_pick
from Script.Protocol import Choose, Pause, ScriptedUiPort, UiRequest, reply
from Script.Test import Static_Check
from Script.UI.Moudle import draw, view
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase

LOADED_FIRST = update
""" 先于 Script.Modules 导入的 update，避免循环导入。 """
WIDTH = 100
""" 测试中传给 InScenePanel 的绘制宽度。 """
NPC_A = 1
""" 同场景一号测试干员编号。 """
NPC_B = 2
""" 同场景二号测试干员编号。 """
FILTERS = (
    "instruct_type_filter",
    "instruct_sex_type_filter",
    "instruct_index_filter",
)
""" 测试前后经 mock.patch.dict 保护的指令过滤字典属性名。 """


class _StopDrive(BaseException):
    """预设输入消费完毕后用于退出面板或内核循环的测试控制异常。"""


def _import_in_scene_panel() -> tuple[ModuleType, list[str]]:
    """
    在快速层注入轻量 image_catalog 替身后导入 in_scene_panel。
    Return arguments:
    tuple[ModuleType, list[str]] -- (in_scene_panel 模块, 本次新增的模块名列表)
    """
    before = set(sys.modules)
    if "Script.Core.image_catalog" not in sys.modules:
        stub = ModuleType("Script.Core.image_catalog")
        stub.__dict__["image_path_data"] = {}
        stub.__dict__["image_data_index_by_chara"] = {}
        sys.modules["Script.Core.image_catalog"] = stub
    mod = importlib.import_module("Script.UI.Panel.in_scene_panel")
    return mod, sorted(set(sys.modules) - before)


class InSceneStaticCheckGateTest(FastTestCase):
    """验证 InScenePanel 仅在进入主场景或实际行动后触发 run_turn_check()。"""

    in_scene_panel: ModuleType
    """ 本测试类导入的 Script.UI.Panel.in_scene_panel 模块。 """
    _added_modules: list[str]
    """ 导入 in_scene_panel 时向 sys.modules 新增的模块名列表。 """

    @classmethod
    def setUpClass(cls) -> None:
        """在快速层注入 image_catalog 替身后导入 in_scene_panel。"""
        super().setUpClass()
        cls.in_scene_panel, cls._added_modules = _import_in_scene_panel()

    @classmethod
    def tearDownClass(cls) -> None:
        """清理 setUpClass 期间向 sys.modules 注入的模块。"""
        for name in cls._added_modules:
            sys.modules.pop(name, None)
        super().tearDownClass()

    def setUp(self) -> None:
        """初始化玩家与同场景干员、开启设置 14 并挂载自检计数桩。"""
        super().setUp()
        self.addCleanup(flow_handle.cmd_map.clear)
        for name in ("base_setting", "draw_setting", *FILTERS):
            self.enterContext(
                mock.patch.dict(getattr(normal_config.system_setting, name))
            )
        self.enterContext(
            mock.patch.object(
                normal_config.system_setting,
                "scene_panel_show",
                list(normal_config.system_setting.scene_panel_show),
            )
        )
        patches: list[tuple[object, str, object]] = [
            (view, "now_panel_id", constant.Panel.IN_SCENE),
            (view, "npc_image_index", 0),
            (view, "show_non_h_in_hidden_sex", False),
            (player_pick, "chooser", player_pick._round),
            (character_behavior, "player_after_end", lambda: None),
            (time_hooks, "tick_one", lambda _who: None),
            (self.in_scene_panel, "_last_checked_instant", None),
        ]
        for obj, attr, value in patches:
            self.enterContext(mock.patch.object(obj, attr, value))
        for btn_cls in (draw.CenterButton, draw.LeftButton, draw.ImageButton):
            self.enterContext(
                mock.patch.object(
                    btn_cls, "draw", autospec=True, side_effect=self._bind
                )
            )
        normal_config.system_setting.base_setting[14] = 1
        normal_config.system_setting.scene_panel_show[4] = True
        self.world.chara(0, "博士")
        self.world.chara(NPC_A, "阿米娅")
        self.world.chara(NPC_B, "凯尔希")
        for cid in (0, NPC_A, NPC_B):
            kernel_data.put(
                inventory.replace_items, cid, attr_calculation.get_item_zero({})
            )
        aim(0, NPC_A)
        self._prepare_kernel_for_steps()
        self.enterContext(
            mock.patch.dict(
                constant.panel_data,
                {constant.Panel.IN_SCENE: self._run_in_scene},
                clear=False,
            )
        )
        self.check_calls = 0
        """ 本用例期间 Static_Check.run_turn_check 被调用的总次数。 """
        self.enterContext(
            mock.patch.object(
                Static_Check, "run_turn_check", side_effect=self._record_check
            )
        )

    def _prepare_kernel_for_steps(self) -> None:
        """载入内核插件并重投影状态，令玩家就绪、干员保持 Idle。"""
        core.load(load_order.LOAD_ORDER)
        projected = kernel_data.reprojected(core.state())
        clock = projected.clock
        chars = projected.characters.mutate()
        for who, chara in projected.characters.items():
            duration = 0 if who == actions.PLAYER else 60
            chars[who] = core.Character(
                core.Action(who, core.idle.name, None, clock, duration),
                chara.data,
            )
        core.reset_state(
            core.GameState(
                clock, chars.finish(), projected.data, projected.index
            )
        )

    def _bind(self, button: Any) -> None:
        """
        将按钮回调写入 flow_handle.cmd_map，抵消 FastWorld 静音绘制。
        Keyword arguments:
        button -- Any，调用 draw() 的按钮实例
        """
        flow_handle.bind_cmd(button.return_text, button.cmd_func, button.args)

    def _run_in_scene(self) -> None:
        """供 constant.panel_data[IN_SCENE] 调度的主场景面板入口。"""
        self.in_scene_panel.InScenePanel(WIDTH).draw()

    def _record_check(self) -> bool:
        """记录一次 run_turn_check 调用并返回 False。"""
        self.check_calls += 1
        return False

    def _drive(
        self,
        choices: Sequence[str],
        *,
        use_kernel: bool = True,
        on_prompt: Callable[[int, tuple[str, ...]], None] | None = None,
    ) -> list[int]:
        """
        按预设选项序列驱动主场景，返回每次 Choose 提示时的累计自检次数。
        Keyword arguments:
        choices -- Sequence[str]，依次选中的按钮返回值序列
        use_kernel -- bool，True 经 core.step() 驱动，False 直接调 InScenePanel.draw()
        on_prompt -- Callable | None，每次提示时可选的额外采样回调
        Return arguments:
        list[int] -- 每次到达 Choose 提示时刻的累计 check_calls 快照
        """
        snapshots: list[int] = []
        idx = 0

        def responder(req: UiRequest) -> Any:
            nonlocal idx
            if isinstance(req, Pause):
                return reply(req)
            if isinstance(req, Choose):
                opts = tuple(req.valid_ids)
                snapshots.append(self.check_calls)
                if on_prompt is not None:
                    on_prompt(idx, opts)
                if idx >= len(choices):
                    raise _StopDrive
                choice = choices[idx]
                idx += 1
                self.assertIn(choice, opts)
                return reply(req, choice)
            raise AssertionError(f"未预期的请求类型: {req!r}")

        io_init.configure(ScriptedUiPort(responder))
        try:
            if use_kernel:
                while True:
                    core.step()
            else:
                self.in_scene_panel.InScenePanel(WIDTH).draw()
        except _StopDrive:
            pass
        return snapshots

    def test_setting_14_off_never_runs_turn_check(self) -> None:
        """关闭系统设置 14 时，进入主场景及纯 UI 操作均不调用自检。"""
        normal_config.system_setting.base_setting[14] = 0
        snapshots = self._drive(["凯尔希头像", "收起状态栏"])
        self.assertEqual(snapshots, [0, 0, 0])

    def test_initial_entry_runs_once_and_in_loop_ui_redraws_skip_check(
        self,
    ) -> None:
        """初次进入运行一次自检；折叠栏、分类过滤与场景列表翻页均跳过。"""
        for cid in range(3, 23):
            self.world.chara(cid, f"干员{cid}")
        self._prepare_kernel_for_steps()
        play_filter = game_config.config_instruct_type[
            constant.InstructType.PLAY
        ].name
        snapshots = self._drive(
            [
                "收起状态栏",
                "展开状态栏",
                play_filter,
                play_filter,
                "1000",
                "999",
                "下一页",
            ]
        )
        self.assertEqual(snapshots, [1, 1, 1, 1, 1, 1, 1, 1])

    def test_avatar_and_name_target_switch_skip_check_via_kernel_step(
        self,
    ) -> None:
        """经真实 core.step() 点击头像与姓名切换目标，目标切换生效且跳过自检。"""
        targets: list[int] = []
        snapshots = self._drive(
            ["凯尔希头像", "阿米娅", "收起状态栏", "凯尔希头像"],
            on_prompt=lambda _i, _o: targets.append(activity.target(0)),
        )
        self.assertEqual(targets, [NPC_A, NPC_B, NPC_A, NPC_A, NPC_B])
        self.assertEqual(snapshots, [1, 1, 1, 1, 1])

    def test_time_advancing_instruction_triggers_check_again(self) -> None:
        """切换目标不触发自检，执行推进时间的 wait 指令后重新触发自检。"""
        wait_cid = str(constant.instruct_id_to_cid[constant.Instruct.WAIT])
        clocks: list[int] = []
        snapshots = self._drive(
            ["凯尔希头像", wait_cid],
            on_prompt=lambda _i, _o: clocks.append(core.state().clock),
        )
        self.assertEqual(clocks[0], clocks[1])
        self.assertGreater(clocks[2], clocks[1])
        self.assertEqual(snapshots, [1, 1, 2])

    def test_zero_minute_time_stop_instruction_triggers_check_again(
        self,
    ) -> None:
        """时停模式下执行 0 分钟玩家指令（时钟不变）后仍重新触发自检。"""
        kernel_data.set_needs(0, sanity=100, sanity_max=100)
        kernel_data.set_world(modes.set_time_stop, True)
        self._prepare_kernel_for_steps()
        wait_cid = str(constant.instruct_id_to_cid[constant.Instruct.WAIT])
        clocks: list[int] = []
        snapshots = self._drive(
            ["凯尔希头像", wait_cid],
            on_prompt=lambda _i, _o: clocks.append(core.state().clock),
        )
        self.assertEqual(clocks[0], clocks[1])
        self.assertEqual(clocks[1], clocks[2])
        self.assertEqual(snapshots, [1, 1, 2])

    def test_in_loop_zero_minute_and_diy_instructions_trigger_check(
        self,
    ) -> None:
        """循环内 0 分钟指令与角色自定义 DIY 指令均在下一轮重新触发自检。"""
        wait_cid = str(constant.instruct_id_to_cid[constant.Instruct.WAIT])
        diy_id = "test_diy_event_gate"
        diy_return = f"{identity.of(NPC_A).adv}_1"
        with (
            mock.patch.dict(
                game_config.config_event,
                {diy_id: SimpleNamespace(text="测试自定义指令|0")},
                clear=False,
            ),
            mock.patch(
                "Script.Modules.gameplay_resolution.diy_instruct_service.get_target_chara_diy_instruct",
                return_value=(1, [diy_id]),
            ),
            mock.patch(
                "Script.UI.Panel.see_instruct_panel.dispatch_instruct",
                return_value=None,
            ),
            mock.patch(
                "Script.System.Instruct_System.handle_instruct.handle_chara_diy_instruct",
                return_value=None,
            ),
        ):
            snapshots = self._drive(
                ["收起状态栏", wait_cid, "展开状态栏", diy_return],
                use_kernel=False,
            )
        self.assertEqual(snapshots, [1, 1, 2, 2, 3])

    def test_clock_advance_during_in_loop_redraw_triggers_check(self) -> None:
        """回调期间内核时钟前进时，即使命中纯 UI 按钮也会在下一轮重新自检。"""
        orig_toggle = self.in_scene_panel.InScenePanel.show_and_hide_panel

        def toggle_and_advance(panel_self: Any, index: int) -> None:
            orig_toggle(panel_self, index)
            core.reset_state(
                replace(core.state(), clock=core.state().clock + 5)
            )

        with mock.patch.object(
            self.in_scene_panel.InScenePanel,
            "show_and_hide_panel",
            toggle_and_advance,
        ):
            snapshots = self._drive(["收起状态栏"], use_kernel=False)
        self.assertEqual(snapshots, [1, 2])

    def test_returning_from_another_panel_triggers_check_again(self) -> None:
        """离开主场景进入其他面板再返回主场景，即使未改状态也重新触发自检。"""
        other_id = constant.Panel.ALL_NPC_POSITION
        entered = 0

        def fake_other_panel() -> None:
            nonlocal entered
            entered += 1
            view.now_panel_id = constant.Panel.IN_SCENE

        pos_cid = str(
            constant.instruct_id_to_cid[constant.Instruct.ALL_NPC_POSITION]
        )
        with mock.patch.dict(
            constant.panel_data, {other_id: fake_other_panel}, clear=False
        ):
            snapshots = self._drive(["凯尔希头像", pos_cid])
        self.assertEqual(entered, 1)
        self.assertEqual(snapshots, [1, 1, 2])

    def test_save_load_reset_state_triggers_check_again(self) -> None:
        """读档触发 core.reset_state 后重入主场景会重新触发自检。"""
        snapshots_before = self._drive(["凯尔希头像"])
        self.assertEqual(snapshots_before, [1, 1])
        core.reset_state(core.state())
        self.assertEqual(self._drive([]), [2])
