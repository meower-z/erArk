"""
主场景服务冗余计算清理测试
==========================
验证状态条分区单次构建只解码一次角色身体 H 状态，
以及身体污浊报告在无透视下按暴露集合筛选、开启透视时跳过暴露部位列表查询。
"""

from unittest import mock

from Script.Config import normal_config
from Script.Core import num
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    dirty,
    h_state,
    h_state_codec,
    player_ability,
    status,
    wardrobe,
)
from Script.Modules.gameplay_resolution import body_dirty_service as dirty_svc
from Script.Modules.gameplay_resolution import (
    character_info_service as info_svc,
)
from plugins import working_buffer as working
from tests.fast.base import FastTestCase

NPC = 1
""" 测试用干员编号。 """


class InSceneServiceCleanupTest(FastTestCase):
    """主场景状态条与身体污浊服务冗余清理测试。"""

    def setUp(self) -> None:
        """创建主角与干员 1、设置同场景交互目标并开启写缓冲。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(NPC, "干员甲")
        self.enterContext(working.based_on(core.state()))
        self._orig_full_dirty = normal_config.system_setting.draw_setting[10]
        self.addCleanup(self._restore_draw_setting)
        normal_config.system_setting.draw_setting[10] = 0
        activity.set_position(0, ["0", "0", "0"])
        activity.set_position(NPC, ["0", "0", "0"])
        activity.set_target(0, NPC)

    def _restore_draw_setting(self) -> None:
        """恢复详细污浊文本开关。"""
        normal_config.system_setting.draw_setting[10] = self._orig_full_dirty

    def test_status_sections_decodes_h_state_once(self) -> None:
        """验证单次构建状态条分区只解码一次角色身体 H 状态并保持展示结果不变。"""
        status.set(NPC, 0, num.from_int(250))
        with h_state.editing(NPC) as hs:
            hs.orgasm_edge_count = {0: 2, 1: 4}
            hs.time_stop_orgasm_count = {0: 1}
        with mock.patch.object(
            h_state_codec, "decode", wraps=h_state_codec.decode
        ) as decode_spy:
            sections = info_svc.status_sections(NPC)
        self.assertEqual(decode_spy.call_count, 1)
        first_bars = sections[0][1]
        self.assertEqual(first_bars[0].value, 250)
        self.assertEqual(first_bars[0].style, "red")
        self.assertTrue(first_bars[0].tooltip.endswith("(绝顶寸止3次)"))
        self.assertEqual(first_bars[1].style, "levelex")

    def test_visual_mode_skips_exposed_part_lookup_with_same_output(
        self,
    ) -> None:
        """验证无透视按暴露部位筛选、开启透视时跳过暴露部位列表查询并保持输出一致。"""
        for cloth_part in wardrobe.of(NPC).cloth_wear:
            wardrobe.set_part(NPC, "cloth_wear", cloth_part, [])
        wardrobe.set_part(NPC, "cloth_wear", 0, [1])
        with dirty.editing(NPC) as d:
            d.body_semen[0][2] = 1
            d.body_semen[1][2] = 1
            d.body_semen[7][2] = 1

        player_ability.set(0, visual=False)
        report_v0 = dirty_svc.build_body_dirty_report(NPC)
        self.assertFalse(any("头发" in line for line in report_v0.part_lines))
        self.assertTrue(any("脸部" in line for line in report_v0.part_lines))
        self.assertFalse(any("子宫" in line for line in report_v0.part_lines))

        player_ability.set(0, visual=True)
        with mock.patch.object(
            dirty_svc,
            "get_exposed_body_parts",
            wraps=dirty_svc.get_exposed_body_parts,
        ) as exposed_spy:
            report_v1 = dirty_svc.build_body_dirty_report(NPC)
        self.assertEqual(exposed_spy.call_count, 0)
        self.assertTrue(any("头发" in line for line in report_v1.part_lines))
        self.assertTrue(any("脸部" in line for line in report_v1.part_lines))
        self.assertFalse(any("子宫" in line for line in report_v1.part_lines))
