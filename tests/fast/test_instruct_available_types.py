"""
指令可用类型查询测试
====================
AvailableTypesUiFreeTest 在无界面子进程中以空过滤配置验证模块隔离、返回值与默认项。
AvailableTypesTest 验证 available_types 在各类状态与开关下的类型和指令筛选规则。
PanelListsAvailableTypesTest 验证面板绘制的指令按钮与 available_types 结果一致。
FilterDefaultsTest 验证空配置、部分配置与已保存偏好下默认项补写及偏好保留行为。
"""

from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, flow_handle
from Script.Design import attr_calculation
from Script.Modules.domains import abilities, activity, flags, inventory
from Script.Modules.domains import modes
from Script.Modules.gameplay_resolution import instruct_filter, ui_hooks
from Script.UI.Moudle import draw
from Script.UI.Panel import see_instruct_panel
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

NPC = 1
""" 测试使用的交互对象角色编号（1）。 """
T = constant.InstructType
""" constant.InstructType 枚举的简写别名。 """
PROBE = "probe_not_h"
""" 用于验证 not_h 前提放行的测试指令编号。 """
CHILD_RUN = """
from Script.Config import normal_config
from Script.Core import constant
from Script.Modules.domains import flags, identity
from Script.Modules.gameplay_resolution import instruct_filter, ui_hooks
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim
from tests.world import STANDARD_OUTFIT, start_time

kernel_data.reset_clock(start_time(), {})
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=1))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, STANDARD_OUTFIT)
aim(0, 1)
constant.instruct_type_data.update({0: {"s"}, 1: {"d", "n"}, 6: {"x"}})
constant.instruct_premise_data.update({"n": {"not_h"}, "x": {"is_h"}})
constant.instruct_sub_type_data["x"] = 0
ui_hooks.on_hidden_sex_show_non_h(lambda: toggle)
rows = []
for is_h, mode, toggle in ((0, 0, 0), (1, 0, 0), (1, 1, 1), (1, 3, 0)):
    kernel_data.put(flags.set, 0, is_h=bool(is_h), hidden_sex_mode=mode)
    found = instruct_filter.available_types()
    rows.append({str(k): sorted(v) for k, v in found.items()})
payload["rows"] = rows
setting = normal_config.system_setting
payload["kinds"] = {str(k): v for k, v in setting.instruct_type_filter.items()}
payload["subs"] = {str(k): v for k, v in setting.instruct_sex_type_filter.items()}
"""
""" 从空过滤配置调用 available_types 并收集四组状态结果与已存类型、子类过滤的子进程脚本。 """


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_instruct_type,
    game_config.load_instruct_sex_type,
    game_config.load_juel,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_body_manage_requirement,
    game_config.load_instruct_config,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class AvailableTypesUiFreeTest(FastTestCase):
    """无界面子进程中 available_types 的模块隔离与返回值测试。"""

    def test_runs_without_ui(self) -> None:
        """验证空过滤配置下无界面子进程不触碰受阻模块，返回四组结果并补齐默认过滤项。"""
        child = run_ui_free(CHILD_RUN, boot=CHILD_TABLES)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload["rows"],
            [
                {"0": ["s"], "1": ["d", "n"]},
                {"0": ["s"], "1": ["d"], "6": ["x"]},
                {"0": ["s"], "1": ["d", "n"]},
                {},
            ],
        )
        on = dict.fromkeys("01234", True)
        self.assertEqual(child.payload["kinds"], on | {"5": False, "6": True})
        subs = {str(sub): sub == 0 for sub in range(8)}
        self.assertEqual(child.payload["subs"], subs)


class AvailableTypesTest(FastTestCase):
    """instruct_filter.available_types 各类筛选规则测试。"""

    def setUp(self) -> None:
        """
        隔离指令过滤配置，挂接隐奸显示非H开关回调，并初始化交互双方角色。
        Return arguments:
        None -- 无返回值
        """
        super().setUp()
        setting = normal_config.system_setting
        sub_types = game_config.config_instruct_sex_type
        self.enterContext(
            mock.patch.dict(
                setting.instruct_type_filter,
                dict.fromkeys(range(T.SYSTEM, T.SEX + 1), True),
                clear=True,
            )
        )
        self.enterContext(
            mock.patch.dict(
                setting.instruct_sex_type_filter,
                {sub: sub == 0 for sub in sub_types},
                clear=True,
            )
        )
        self.enterContext(
            mock.patch.dict(setting.instruct_index_filter, clear=True)
        )
        self.toggle = False
        """ 控制 ui_hooks 隐奸显示非H查询返回值的测试开关。 """
        self.enterContext(
            mock.patch.object(
                ui_hooks, "_show_non_h_queries", [lambda: self.toggle]
            )
        )
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        for cid in (0, NPC):
            kernel_data.put(
                inventory.replace_items, cid, attr_calculation.get_item_zero({})
            )
        aim(0, NPC)

    def shown(self) -> dict[int, set[str]]:
        """
        调用 available_types 并将各类型结果转为指令编号集合。
        Return arguments:
        dict[int, set[str]] -- 指令类型到可用指令编号集合的映射
        """
        found = instruct_filter.available_types()
        return {kind: set(ids) for kind, ids in found.items()}

    def mode(self, cid: int, **values: int) -> None:
        """
        批量设置指定角色的状态标志。
        Keyword arguments:
        cid -- int，角色编号
        values -- int，待写入的状态标志键值对
        Return arguments:
        None -- 无返回值
        """
        kernel_data.put(flags.set, cid, **values)

    def test_sex_type_needs_h(self) -> None:
        """验证非H状态不列出 SEX 类型但列出 wait，H状态列出 SEX 类型且不列出 wait。"""
        idle = self.shown()
        self.assertNotIn(T.SEX, idle)
        self.assertIn("wait", idle[T.DAILY])
        self.assertIn(T.SYSTEM, idle)
        self.mode(0, is_h=True)
        in_h = self.shown()
        self.assertTrue(in_h[T.SEX])
        self.assertNotIn("wait", in_h[T.DAILY])

    def test_type_filter_hides_its_type(self) -> None:
        """验证关闭 PLAY 类型过滤开关会隐藏该类型，且不影响 DAILY 类型显示。"""
        self.assertIn("singing", self.shown()[T.PLAY])
        normal_config.system_setting.instruct_type_filter[T.PLAY] = False
        hidden = self.shown()
        self.assertNotIn(T.PLAY, hidden)
        self.assertIn(T.DAILY, hidden)

    def test_child_target_hides_adult_types(self) -> None:
        """验证交互对象具有幼年阶段素质 101 时隐藏 ARTS、OBSCENITY 与 SEX 类型。"""
        self.mode(0, is_h=True)
        adult = set(self.shown())
        self.assertLessEqual({T.ARTS, T.OBSCENITY, T.SEX}, adult)
        with kernel_data.writing():
            abilities.talent(NPC)[101] = 1
        child = set(self.shown())
        self.assertEqual(child, adult - {T.ARTS, T.OBSCENITY, T.SEX})

    def test_male_or_double_hidden_mode_blocks_outside_target(self) -> None:
        """验证隐奸模式 0-4 与目标模式 0/1 组合中，恰有模式 3、4 对目标 0 返回空字典。"""
        for mode in (0, 1, 2, 3, 4):
            for target_mode in (0, 1):
                with self.subTest(mode=mode, target_mode=target_mode):
                    self.mode(0, hidden_sex_mode=mode)
                    self.mode(NPC, hidden_sex_mode=target_mode)
                    blocked = mode >= 3 and target_mode == 0
                    self.assertEqual(self.shown() == {}, blocked)

    def test_hidden_mode_without_target_is_not_blocked(self) -> None:
        """验证玩家处于隐奸模式 3 且无交互对象时不清空结果，DAILY 中仍含 wait。"""
        kernel_data.put(activity.set_target, 0, 0)
        self.mode(0, hidden_sex_mode=3)
        self.assertIn("wait", self.shown()[T.DAILY])

    def test_show_non_h_toggle_in_hidden_sex(self) -> None:
        """验证隐奸显示非H开关开启时隐藏 SEX 并放行 PROBE，关闭时列出 SEX 且过滤 PROBE。"""
        data = constant.instruct_type_data
        self.enterContext(
            mock.patch.dict(data, {T.DAILY: data[T.DAILY] | {PROBE}})
        )
        self.enterContext(
            mock.patch.dict(constant.instruct_premise_data, {PROBE: {"not_h"}})
        )
        self.mode(0, is_h=True, hidden_sex_mode=1)
        self.toggle = True
        non_h = self.shown()
        self.assertNotIn(T.SEX, non_h)
        self.assertIn(PROBE, non_h[T.DAILY])
        self.toggle = False
        in_h = self.shown()
        self.assertIn(T.SEX, in_h)
        self.assertNotIn(PROBE, in_h[T.DAILY])

    def test_debug_lists_every_instruct_of_shown_types(self) -> None:
        """验证调试模式列出 DAILY 全部已登记指令，仍遵守 SEX 与隐奸模式 3 的类型过滤。"""
        kernel_data.put(modes.set_debug, True)
        shown = self.shown()
        self.assertEqual(shown[T.DAILY], constant.instruct_type_data[T.DAILY])
        self.assertNotIn(T.SEX, shown)
        self.mode(0, hidden_sex_mode=3)
        self.assertEqual(self.shown(), {})


class PanelListsAvailableTypesTest(FastTestCase):
    """SeeInstructPanel.draw 指令按钮与 available_types 结果一致性测试。"""

    def setUp(self) -> None:
        """
        隔离过滤配置与按钮绘制，初始化交互双方角色并创建 SeeInstructPanel 实例。
        Return arguments:
        None -- 无返回值
        """
        super().setUp()
        self.addCleanup(flow_handle.cmd_map.clear)
        setting = normal_config.system_setting
        for name in (
            "instruct_type_filter",
            "instruct_sex_type_filter",
            "instruct_index_filter",
        ):
            self.enterContext(mock.patch.dict(getattr(setting, name)))
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        for cid in (0, NPC):
            kernel_data.put(
                inventory.replace_items, cid, attr_calculation.get_item_zero({})
            )
        aim(0, NPC)
        for button in (draw.CenterButton, draw.LeftButton):
            self.enterContext(mock.patch.object(button, "draw", autospec=True))
        self.panel = see_instruct_panel.SeeInstructPanel(100)
        """ 测试使用的宽度 100 的 SeeInstructPanel 面板实例。 """

    def test_buttons_follow_available_types(self) -> None:
        """验证非H与H状态下，面板按钮与 available_types 按 cid 排序后的结果一致。"""
        for is_h in (False, True):
            with self.subTest(is_h=is_h):
                kernel_data.put(flags.set, 0, is_h=is_h)
                self.panel.draw()
                drawn = [t for t in self.panel.return_list if t.isdigit()]
                found = instruct_filter.available_types().values()
                expected = sorted(
                    constant.instruct_id_to_cid[i] for ids in found for i in ids
                )
                self.assertTrue(expected)
                self.assertEqual(drawn, [str(cid) for cid in expected])


class FilterDefaultsTest(FastTestCase):
    """instruct_filter.available_types 过滤默认项补全与已保存偏好保留测试。"""

    def setUp(self) -> None:
        """
        清空并隔离三项指令过滤字典，固定隐奸显示非H查询返回 False，并初始化交互双方角色。
        Return arguments:
        None -- 无返回值
        """
        super().setUp()
        self.setting = normal_config.system_setting
        """ 指向当前全局系统配置 normal_config.system_setting 的引用。 """
        for name in (
            "instruct_type_filter",
            "instruct_sex_type_filter",
            "instruct_index_filter",
        ):
            self.enterContext(
                mock.patch.dict(getattr(self.setting, name), clear=True)
            )
        self.enterContext(
            mock.patch.object(ui_hooks, "_show_non_h_queries", [lambda: False])
        )
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员")
        for cid in (0, NPC):
            kernel_data.put(
                inventory.replace_items, cid, attr_calculation.get_item_zero({})
            )
        aim(0, NPC)

    def stored(self) -> tuple[dict, dict, dict]:
        """
        复制并返回当前三项指令过滤字典的快照。
        Return arguments:
        tuple[dict, dict, dict] -- 依次为类型、性爱子类与单指令过滤字典的浅拷贝
        """
        setting = self.setting
        return (
            dict(setting.instruct_type_filter),
            dict(setting.instruct_sex_type_filter),
            dict(setting.instruct_index_filter),
        )

    def test_fresh_settings_match_panel_defaults(self) -> None:
        """验证空配置下 available_types 补全默认项，结果与写出的三项字典同面板初始化一致。"""
        found = instruct_filter.available_types()
        self.assertIn("wait", found[T.DAILY])
        self.assertIn(T.PLAY, found)
        self.assertNotIn(T.OBSCENITY, found)
        stored = self.stored()
        for name in (
            "instruct_type_filter",
            "instruct_sex_type_filter",
            "instruct_index_filter",
        ):
            getattr(self.setting, name).clear()
        see_instruct_panel.SeeInstructPanel(100)
        self.assertEqual(self.stored(), stored)
        self.assertEqual(instruct_filter.available_types(), found)

    def test_partial_settings_fill_missing_sub_types(self) -> None:
        """验证仅含部分类型且子类过滤为空时，H 状态下返回 SEX、保留 DAILY 并补齐子类默认项。"""
        self.setting.instruct_type_filter.update({T.DAILY: True, T.SEX: True})
        kernel_data.put(flags.set, 0, is_h=True)
        found = instruct_filter.available_types()
        self.assertIn(T.SEX, found)
        self.assertTrue(self.setting.instruct_type_filter[T.DAILY])
        subs = game_config.config_instruct_sex_type
        expected = {sub: sub == 0 for sub in subs}
        self.assertEqual(self.setting.instruct_sex_type_filter, expected)

    def test_saved_preferences_are_kept(self) -> None:
        """验证调用 available_types 时保留已保存的类型、子类与单指令偏好并按其生效。"""
        kinds = dict.fromkeys(range(T.SYSTEM, T.SEX + 1), True)
        self.setting.instruct_type_filter.update(kinds | {T.PLAY: False})
        subs = game_config.config_instruct_sex_type
        self.setting.instruct_sex_type_filter.update(
            {sub: sub != 0 for sub in subs}
        )
        self.setting.instruct_index_filter["wait"] = False
        saved = self.stored()
        idle = instruct_filter.available_types()
        self.assertNotIn(T.PLAY, idle)
        self.assertNotIn("wait", idle[T.DAILY])
        kernel_data.put(flags.set, 0, is_h=True)
        sub_of = constant.instruct_sub_type_data
        in_h = instruct_filter.available_types()[T.SEX]
        self.assertNotIn(0, {sub_of[i] for i in in_h})
        kinds_now, subs_now, index_now = self.stored()
        self.assertEqual((kinds_now, subs_now), saved[:2])
        self.assertFalse(index_now["wait"])
        self.setting.instruct_sex_type_filter[0] = True
        in_h = instruct_filter.available_types()[T.SEX]
        self.assertIn(0, {sub_of[i] for i in in_h})
