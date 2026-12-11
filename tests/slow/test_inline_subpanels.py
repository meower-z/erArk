# -*- coding: UTF-8 -*-
"""
场景里内嵌的子面板：点一下改了世界，就是一个 0 分钟的 Edit
============================================================
场景面板本身不开草稿（每次选择都读全部角色），它里面画的子面板的按钮自己开草稿：
- H 中的服装穿脱按钮（cloth_panel.SwitchClothButton）脱下交互对象的一件衣服：内核开始玩家的一个 0 分钟 Edit，
  时钟不动，玩家在同一分钟里再选；选择期间缓存的指纹不变；Edit 之后那件衣服在 cloth_off 里，
  下一次选择取消（player_pick.back）之后也还在。
- 立绘按钮（chara_image_list_panel.CharacterImageButton）与场景角色名按钮换交互对象：同样是一个 0 分钟 Edit。
"""

import importlib
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest import mock

from tests import kernel_data
from tests.chara_activity import aim
from tests.kernel_project import activity
from tests.slow.base import SlowTestCase
from tests.kernel_project import identity

if TYPE_CHECKING:
    from Script.Kernel import core


class InlineSubpanelTest(SlowTestCase):
    """场景内嵌子面板的点击"""

    def setUp(self) -> None:
        """开新游戏，让一名干员与玩家在同一处并作为交互对象，记下内核开始的每个行动"""
        super().setUp()
        self.core = importlib.import_module("Script.Kernel.core")
        self.edits = importlib.import_module(
            "Script.Modules.gameplay_resolution.edits"
        )
        self.pick_guard = importlib.import_module("tests.pick_guard")
        self.tests_world = importlib.import_module("tests.world")
        self.started: list[core.Action] = []
        saved = self.core._bodies["kernel.StartAction"]

        def spy(act: "core.Action") -> "core.Effects":
            self.started.append(act)
            return saved(act)

        self.core._bodies["kernel.StartAction"] = spy
        self.addCleanup(
            self.core._bodies.__setitem__, "kernel.StartAction", saved
        )
        self.npcs = sorted(kernel_data.domain("roster").active())[:2]
        for cid in self.npcs:
            self.world.move(cid, activity.position(0))
        aim(0, self.npcs[0])

    def run_pick(self, fn: "Callable[[], None]") -> tuple[int, int, bool]:
        """
        玩家这一次选择跑 fn
        Return arguments:
        tuple -- (选择前的分钟, 推进到玩家下一次选行动时的分钟, 选择期间指纹变了)
        """
        changed: list[bool] = []

        def pick() -> None:
            before = self.pick_guard.fingerprint()
            try:
                fn()
            finally:
                changed.append(self.pick_guard.fingerprint() != before)

        clock = self.core.world().clock
        self.started.clear()
        self.tests_world.act(pick)
        return clock, self.core.world().clock, changed[0]

    def player_starts(self) -> list[tuple[str, int]]:
        """这次选择以来玩家开始的行动：(action_id, 分钟数)"""
        return [(a.action_id, a.duration) for a in self.started if a.who == "0"]

    def test_cloth_switch_commits_edit_and_stays(self) -> None:
        """H 中脱下一件衣服：一个 0 分钟 Edit，之后衣服在 cloth_off；下一次选择取消也不会穿回去"""
        from Script.Modules.domains import wardrobe

        cloth_panel = importlib.import_module("Script.UI.Panel.cloth_panel")
        game_config = importlib.import_module("Script.Config.game_config")
        cloth_id = min(game_config.config_clothing_tem)
        clothing_type = game_config.config_clothing_tem[cloth_id].clothing_type
        target = identity.of(self.npcs[0])
        kernel_data.put(
            wardrobe.set_part,
            target.cid,
            "cloth_wear",
            clothing_type,
            [cloth_id],
        )
        kernel_data.put(
            wardrobe.set_part, target.cid, "cloth_off", clothing_type, []
        )

        def click() -> None:
            panel = cloth_panel.SwitchCharacterClothPanel(0, 120, 20, 0, False)
            cloth_panel.SwitchClothButton(
                cloth_id, clothing_type, True, panel
            ).switch_cloth()

        start, end, changed = self.run_pick(click)
        self.assertEqual(self.player_starts(), [(self.edits.EDIT, 0)])
        self.assertEqual(end, start)
        self.assertFalse(changed, "点击时缓存被写了")
        target = identity.of(self.npcs[0])
        self.assertIn(
            cloth_id, wardrobe.of(target.cid).cloth_off[clothing_type]
        )
        self.assertNotIn(
            cloth_id, wardrobe.of(target.cid).cloth_wear[clothing_type]
        )

        player_pick = importlib.import_module(
            "Script.Modules.tk_ui.player_pick"
        )

        self.run_pick(player_pick.back)
        target = identity.of(self.npcs[0])
        self.assertIn(
            cloth_id, wardrobe.of(target.cid).cloth_off[clothing_type]
        )

    def test_target_clicks_commit_edit(self) -> None:
        """立绘按钮与场景角色名按钮换交互对象：各是一个 0 分钟 Edit，之后交互对象已换"""
        image = importlib.import_module(
            "Script.UI.Panel.chara_image_list_panel"
        )
        info = importlib.import_module(
            "Script.UI.Panel.see_character_info_scene"
        )
        start, end, changed = self.run_pick(
            image.CharacterImageButton(self.npcs[1], 120).change_target
        )
        self.assertEqual(self.player_starts(), [(self.edits.EDIT, 0)])
        self.assertEqual(end, start)
        self.assertFalse(changed)
        self.assertEqual(activity.target(0), self.npcs[1])
        name_button = info.SeeCharacterInfoByNameDrawInScene(
            str(self.npcs[0]), 120, True, False, 0
        )
        start, end, changed = self.run_pick(name_button.see_character)
        self.assertEqual(self.player_starts(), [(self.edits.EDIT, 0)])
        self.assertEqual(end, start)
        self.assertFalse(changed)
        self.assertEqual(activity.target(0), self.npcs[0])

    def test_same_target_clicks_commit_no_edit(self) -> None:
        """点击已选中的立绘或场景角色名按钮时不触发 0 分钟 Edit，目标保持不变"""
        image = importlib.import_module(
            "Script.UI.Panel.chara_image_list_panel"
        )
        info = importlib.import_module(
            "Script.UI.Panel.see_character_info_scene"
        )
        player_pick = importlib.import_module(
            "Script.Modules.tk_ui.player_pick"
        )
        current = self.npcs[0]
        self.assertEqual(activity.target(0), current)
        with player_pick.picking():
            before = self.core.world().snapshot_with_index()
            image.CharacterImageButton(current, 120).change_target()
            image.CharacterImageButton(0, 120).change_target()
            name_button = info.SeeCharacterInfoByNameDrawInScene(
                str(current), 120, True, False, 0
            )
            name_button.see_character()
            self.assertEqual(self.core.world().snapshot_with_index(), before)
        self.assertEqual(activity.target(0), current)

    def test_in_scene_status_panel_only_builds_target(self) -> None:
        """主场景面板展开状态栏时仅构造当前交互对象的状态栏并按序绘制全部项"""
        from Script.Config import normal_config
        from Script.Core import constant, flow_handle, py_cmd
        from Script.UI.Moudle import view
        from Script.UI.Panel import (
            in_scene_panel,
            see_character_info_panel as see_info,
            see_instruct_panel as see_instruct,
        )

        orig_show = list(normal_config.system_setting.scene_panel_show)
        orig_panel = view.now_panel_id

        def restore() -> None:
            normal_config.system_setting.scene_panel_show[:] = orig_show
            view.now_panel_id = orig_panel

        self.addCleanup(restore)
        for idx in range(len(orig_show)):
            normal_config.system_setting.scene_panel_show[idx] = False
        normal_config.system_setting.scene_panel_show[0] = True
        view.now_panel_id = constant.Panel.IN_SCENE

        built: list[tuple[int, int, list[object]]] = []
        drawn_items: list[object] = []
        real_cls = see_info.SeeCharacterStatusPanel

        def spy_status_panel(
            character_id: int,
            width: int,
            column: int,
            type_number: int,
            center_status: bool = True,
        ) -> see_info.SeeCharacterStatusPanel:
            panel_obj = real_cls(
                character_id, width, column, type_number, center_status
            )
            wrapped_ids: set[int] = set()
            for item in panel_obj.draw_list:
                if id(item) in wrapped_ids:
                    continue
                wrapped_ids.add(id(item))
                orig_draw = item.draw
                self.addCleanup(setattr, item, "draw", orig_draw)

                def record_draw(
                    obj: object = item, fn: object = orig_draw
                ) -> None:
                    drawn_items.append(obj)
                    assert callable(fn)
                    fn()

                item.draw = record_draw
            built.append((character_id, width, list(panel_obj.draw_list)))
            return panel_obj

        class StubInstructPanel:
            """替代主场景指令面板的空桩"""

            def __init__(self, width: int) -> None:
                self.width = width
                self.return_list: list[str] = []

            def draw(self) -> None:
                return

        def stop_after_one(_ask_list: list[str]) -> str:
            view.now_panel_id = -1
            return ""

        with (
            mock.patch.object(
                see_info,
                "SeeCharacterStatusPanel",
                side_effect=spy_status_panel,
            ),
            mock.patch.object(
                see_instruct, "SeeInstructPanel", StubInstructPanel
            ),
            mock.patch.object(
                flow_handle, "askfor_all", side_effect=stop_after_one
            ),
            mock.patch.object(py_cmd, "clr_cmd"),
        ):
            in_scene_panel.InScenePanel(120).draw()

        self.assertEqual(
            [(cid, w) for cid, w, _ in built], [(self.npcs[0], 120)]
        )
        self.assertEqual(drawn_items, built[0][2])
