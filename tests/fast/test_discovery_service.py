"""
旁人目睹H的发现行动测试
=======================
验证发现行动的排队、开始时调用 hidden_sex_discovered.resolve，以及拦截面板导入时的运行。
"""

from collections.abc import Callable, Mapping
from unittest import mock

from Script.Config import game_config
from Script.Core import constant
from Script.Kernel import core
from Script.Modules.gameplay_resolution import hidden_sex_discovered
from Script.Modules.gameplay_resolution import hidden_sex_service, intent
from Script.Modules.gameplay_resolution import npc_reactions, npc_starters
from Script.Modules.gameplay_resolution import working
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

FINDER = 2
""" 发现者的测试角色编号。 """
SEEN = intent.Intent(behavior_id=constant.Behavior.SHARE_BLANKLY, minutes=1)
""" 传给开始函数的占位行动意图，被测函数不读取其字段。 """
BLOCKED_RUN = """
from Script.Config import map_config
from Script.Kernel import core
from Script.Modules.domains import identity, roster
from Script.Modules.gameplay_resolution import hidden_sex_discovered
from Script.Modules.gameplay_resolution import hidden_sex_service as service
from Script.Modules.gameplay_resolution import intent, npc_reactions, npc_starters
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import place
from tests.world import DEFAULT_SCENE, STANDARD_OUTFIT, start_time
map_config.init_map_data(edges=False)
kernel_data.reset_clock(start_time(), {})
for cid in (0, 2):
    kernel_data.put(identity.put, identity.Identity(cid, name=str(cid), sex=1))
    chara_abilities.zero_tables(cid)
    place(cid, DEFAULT_SCENE)
    chara_data.seed(cid, STANDARD_OUTFIT)
    if cid:
        kernel_data.put(roster.add, cid)
seen = []
hidden_sex_discovered.resolve = lambda cid, flag: seen.append((cid, flag))
kernel_data.written(npc_starters.see_h, 2, intent.Intent(behavior_id="wait", minutes=1))
act = npc_reactions.action_for(2)
service.start_discovery(2, intent.Intent(**act.action_data))
payload["started"] = [act.action_id, act.action_id in core._actions, seen]
"""
""" 在拦截面板模块导入的子进程中运行目睹H排队与发现行动开始的测试脚本。 """
PANEL_PACKAGE = frozenset({"Script.UI.Panel"})
""" 子进程拦截的面板包 """
CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_body_manage_requirement,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_font_data,
    game_config.load_juel,
    game_config.load_talent_type_data,
}
""" 子进程载入的配置表：片段读到的表 """


class PlanDiscoveryTest(FastTestCase):
    """验证发现行动能排入发现者的计划队列并打断其当前行动。"""

    def setUp(self) -> None:
        """初始化测试环境，创建角色 0 与发现者角色。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(FINDER, "发现者")

    def assert_discovery_planned(self, plan: Callable[[], None]) -> None:
        """
        断言调用 plan 后，发现者被打断，且其计划队列队首为 1 分钟的 DISCOVERY 等待行动。
        Keyword arguments:
        plan -- Callable[[], None]，用于排入发现行动的无参函数
        Return arguments:
        None -- 无返回值
        """
        with kernel_data.writing():
            plan()
            interrupted = working.pending_interrupts()
        self.assertEqual(interrupted, (str(FINDER),))
        head = npc_reactions.pick_constraint(str(FINDER))
        assert isinstance(head, core.Intercept)
        act = head.value
        self.assertEqual(
            act.action_id, intent.KIND_PREFIX + hidden_sex_service.DISCOVERY
        )
        self.assertEqual(act.duration, 1)
        data = act.action_data
        assert isinstance(data, Mapping)
        self.assertEqual(data["behavior_id"], constant.Behavior.WAIT)
        self.assertEqual(data["state"], constant.CharacterStatus.STATUS_WAIT)

    def test_plan_discovery(self) -> None:
        """验证 hidden_sex_service.plan_discovery 会按预期排入发现行动。"""
        self.assert_discovery_planned(
            lambda: hidden_sex_service.plan_discovery(FINDER)
        )

    def test_see_h_plans_discovery(self) -> None:
        """验证 npc_starters.see_h 会排入相同的发现行动。"""
        self.assert_discovery_planned(lambda: npc_starters.see_h(FINDER, SEEN))


class StartDiscoveryTest(FastTestCase):
    """验证发现行动登记、开始时调用发现选择结算以及拦截面板导入时的运行。"""

    def test_kind_is_registered(self) -> None:
        """验证发现行动种类已在内核中登记开始函数与结束函数。"""
        action_id = intent.KIND_PREFIX + hidden_sex_service.DISCOVERY
        self.assertIn(action_id, core._actions)
        self.assertTrue(
            core.has_end(core.Action(str(FINDER), action_id, None, 0, 1))
        )

    def test_start_resolves_discovery(self) -> None:
        """验证 start_discovery 会以发现者编号与 False 调用 hidden_sex_discovered.resolve。"""
        seen: list[tuple[int, bool]] = []
        with mock.patch.object(
            hidden_sex_discovered,
            "resolve",
            lambda cid, flag: seen.append((cid, flag)),
        ):
            hidden_sex_service.start_discovery(FINDER, SEEN)
        self.assertEqual(seen, [(FINDER, False)])

    def test_runs_with_panels_blocked(self) -> None:
        """
        验证在拦截面板导入的子进程中，目睹H能排入并开始发现行动、调用发现选择结算，
        且不载入被拦截的面板模块。
        """
        run = run_ui_free(BLOCKED_RUN, boot=CHILD_TABLES, blocked=PANEL_PACKAGE)
        self.assertEqual((run.loaded, run.attempted), ([], []))
        self.assertEqual(
            run.payload["started"],
            ["gameplay_resolution.Discovery", True, [[2, False]]],
        )
