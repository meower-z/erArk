"""
跟随召集、预定时间与角色设置规则测试
====================================
- FollowTest：校验全员跟随与按移动类型召集干员的规则。
- PlanTimeTest：校验早安与晚安小时、分钟截断及面板重试循环。
- SettingCycleTest：校验角色个人设置轮换与专属称呼读写清空。
- UiFreeRunTest：在屏蔽界面与结算模块的子进程中运行上述规则。
"""

from unittest import mock

from Script.Config import game_config
from Script.Core import flow_handle
from Script.Kernel import core
from Script.Modules.domains import action_info, chara_profile, flags, roster
from Script.Modules.gameplay_resolution import assistant_service
from plugins import working_buffer as working
from Script.Modules.gameplay_resolution import follow_service
from Script.UI.Panel import assistant_panel
from tests import chara_abilities as ca
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

BABY_TALENT = 101
""" 用于构造离线异常干员的婴儿素质编号（101）。 """
WAKE = "plan_to_wake_time"
""" 玩家早安预定时间在 action_info 中的字段名。 """
SLEEP = "plan_to_sleep_time"
""" 玩家晚安预定时间在 action_info 中的字段名。 """
SEEDED = {WAKE: [7, 45], SLEEP: [21, 35]}
""" 用于预置玩家非默认早晚安预定时间的映射（早安 7:45、晚安 21:35）。 """
RULES_RUN = """
from Script.Config import map_config
map_config.init_map_data(edges=False)
from Script.Kernel import core
from Script.Modules.domains import action_info, chara_profile, flags, identity
from Script.Modules.domains import relations, roster
from Script.Design import attr_calculation
from Script.Modules.gameplay_resolution import assistant_service, follow_service
from plugins import working_buffer as working
from tests import chara_abilities, chara_data
from tests.chara_activity import aim
with working.based_on(core.state()):
    for cid in (0, 1, 2):
        identity.put(identity.Identity(cid, name=str(cid), sex=1))
        relations.assistant_services.set(cid, attr_calculation.get_assistant_services_zero())
        relations.favorability.set(cid, {0: 0})
        chara_abilities.zero_tables(cid)
        chara_data.seed(cid, {5: [501], 6: [651], 9: [951], 11: [1101]})
        if cid:
            roster.add(cid)
    chara_abilities.talent(2)[101] = 1
    aim(2, 2)
    follow_service.follow_all()
    payload["all"] = [flags.get(cid, "is_follow") for cid in (0, 1, 2)]
    payload["summon"] = [follow_service.summon(1, 0), follow_service.summon(2, 1)]
    payload["codes"] = [flags.get(cid, "is_follow") for cid in (1, 2)]
    payload["hours"] = [
        assistant_service.set_plan_hour(True, 12),
        assistant_service.set_plan_hour(False, 18),
        assistant_service.set_plan_hour(False, 30),
    ]
    payload["minutes"] = [
        assistant_service.set_plan_minute(True, -1),
        assistant_service.set_plan_minute(False, 75),
    ]
    payload["plan"] = [list(action_info.get(0, n)) for n in ("plan_to_wake_time", "plan_to_sleep_time")]
    payload["cycle"] = [
        chara_profile.cycle_setting(1, 3, 2),
        chara_profile.cycle_setting(1, 0, 2),
    ]
    chara_profile.set_nick_name(1, 3, "N")
    payload["nick"] = chara_profile.nick_name_to_pl(1)
    payload["off"] = chara_profile.cycle_setting(1, 3, 2)
    payload["cleared"] = chara_profile.nick_name_to_pl(1)
"""
""" 无界面子进程执行的测试代码片段，依次调用跟随、预定时间与角色设置规则。 """
CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_assistant_services,
    game_config.load_body_manage_requirement,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_talent_type_data,
}
""" 子进程载入的配置表：片段读到的表 """


class RulesCase(FastTestCase):
    """规则测试基类，初始化角色 0 至 3 与工作缓冲区并提供状态读写辅助方法。"""

    def setUp(self) -> None:
        """创建玩家 0 与三名干员（编号 1 至 3），并进入内核工作缓冲区。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        self.world.chara(3, "干员丙")
        self.enterContext(working.based_on(core.state()))

    def follow(self) -> list[int]:
        """返回角色 0 至 3 当前的 is_follow 标记值列表。"""
        return [flags.get(cid, "is_follow") for cid in range(4)]

    def plan(self, name: str) -> list[int]:
        """返回玩家（角色 0）指定预定时间字段的 [小时, 分钟] 列表。"""
        return list(action_info.get(0, name))

    def seed_plans(self) -> None:
        """用 action_info.set 将 SEEDED 写入玩家（角色 0）的两项预定时间字段。"""
        for name, pair in SEEDED.items():
            action_info.set(0, name, list(pair))


class FollowTest(RulesCase):
    """follow_service 全员跟随与单人召集规则测试。"""

    def test_follow_all_skips_player(self) -> None:
        """校验 follow_all 跳过玩家 0 并将三名干员的 is_follow 设为 1。"""
        self.assertNotIn(0, roster.active())
        flags.set(1, is_follow=3)
        flags.set(3, is_follow=4)
        follow_service.follow_all()
        self.assertEqual(self.follow(), [0, 1, 1, 1])

    def test_summon_writes_follow_code_per_move_type(self) -> None:
        """校验 summon 对移动类型 0、1、3 返回 True 并写入 3、4、1。"""
        for move_type, code in ((0, 3), (1, 4), (3, 1)):
            with self.subTest(move_type=move_type):
                self.assertIs(follow_service.summon(2, move_type), True)
                self.assertEqual(flags.get(2, "is_follow"), code)
        self.assertEqual(self.follow(), [0, 0, 1, 0])

    def test_offline_operator_is_refused(self) -> None:
        """校验离线干员对移动类型 0、1、3 均被拒绝且保持原 is_follow 值 2。"""
        ca.talent(1)[BABY_TALENT] = 1
        aim(1, 1)
        flags.set(1, is_follow=2)
        for move_type in (0, 1, 3):
            with self.subTest(move_type=move_type):
                self.assertIs(follow_service.summon(1, move_type), False)
        self.assertEqual(self.follow(), [0, 2, 0, 0])


class PlanTimeTest(RulesCase):
    """assistant_service 预定时间截断与助理面板输入重试测试。"""

    def test_wake_hour_clamps_to_zero_through_nine(self) -> None:
        """校验早安小时截断至 0 到 9 写入起床时间且不改动晚安时间。"""
        for typed, stored in (
            (-3, 0),
            (0, 0),
            (5, 5),
            (9, 9),
            (10, 9),
            (25, 9),
        ):
            with self.subTest(typed=typed):
                self.assertIs(
                    assistant_service.set_plan_hour(True, typed), True
                )
                self.assertEqual(self.plan(WAKE), [stored, 0])
        self.assertEqual(self.plan(SLEEP), [18, 0])

    def test_sleep_hour_refuses_up_to_eighteen(self) -> None:
        """校验晚安小时不大于 18 时，set_plan_hour 返回 False 且不改动预置的早晚安时间。"""
        self.seed_plans()
        for typed in (-5, 0, 5, 18):
            with self.subTest(typed=typed):
                self.assertIs(
                    assistant_service.set_plan_hour(False, typed), False
                )
                self.assertEqual({n: self.plan(n) for n in SEEDED}, SEEDED)

    def test_sleep_hour_clamps_to_twenty_three(self) -> None:
        """校验晚安小时 19 以上截断至 23 写入且不改动早安默认 6:00。"""
        for typed, stored in ((19, 19), (23, 23), (24, 23), (99, 23)):
            with self.subTest(typed=typed):
                self.assertIs(
                    assistant_service.set_plan_hour(False, typed), True
                )
                self.assertEqual(self.plan(SLEEP), [stored, 0])
        self.assertEqual(self.plan(WAKE), [6, 0])

    def test_minute_clamps_to_fifty_nine_and_refuses_negative(self) -> None:
        """校验预置早晚安后，set_plan_minute 拒绝 -1 不写入，将非负数截断至 59 且仅改对应分钟。"""
        self.seed_plans()
        plans = {name: list(pair) for name, pair in SEEDED.items()}
        for morning, name in ((True, WAKE), (False, SLEEP)):
            for typed, stored in (
                (-1, None),
                (0, 0),
                (30, 30),
                (59, 59),
                (60, 59),
            ):
                with self.subTest(morning=morning, typed=typed):
                    accepted = assistant_service.set_plan_minute(morning, typed)
                    self.assertIs(accepted, stored is not None)
                    if stored is not None:
                        plans[name][1] = stored
                    self.assertEqual({n: self.plan(n) for n in SEEDED}, plans)

    def test_panel_asks_again_until_accepted(self) -> None:
        """校验助理面板在输入非法或被拒绝时持续重试，直至后端接受并写入。"""
        panel = assistant_panel.Assistant_Panel(120)
        for method, morning, typed, name, stored in (
            (panel.change_hour, False, ["x", "18", "25"], SLEEP, [23, 0]),
            (panel.change_hour, True, ["-4"], WAKE, [0, 0]),
            (panel.change_minute, True, ["", "-1", "75"], WAKE, [0, 59]),
        ):
            with self.subTest(method=method.__name__, morning=morning):
                with mock.patch.object(
                    flow_handle, "askfor_str", side_effect=typed
                ) as askfor:
                    method(morning)
                self.assertEqual(askfor.call_count, len(typed))
                self.assertEqual(self.plan(name), stored)


class SettingCycleTest(RulesCase):
    """chara_profile 个人设置轮换与专属称呼读写测试。"""

    def test_cycle_steps_and_wraps(self) -> None:
        """校验三选项设置依次轮换 1、2、0、1 且始终返回 False。"""
        seen: list[bool | int] = []
        for _round in range(4):
            seen.append(chara_profile.cycle_setting(1, 0, 3))
            seen.append(chara_profile.chara_setting(1)[0])
        self.assertEqual(seen, [False, 1, False, 2, False, 0, False, 1])

    def test_nick_name_settings_ask_then_clear(self) -> None:
        """校验设置 3、4 开时返回 True 供写称呼，关时返回 False 并清空。"""
        for setting_id, key in (
            (3, chara_profile.nick_name_to_pl),
            (4, chara_profile.nick_name),
        ):
            with self.subTest(setting_id=setting_id):
                self.assertIs(
                    chara_profile.cycle_setting(1, setting_id, 2), True
                )
                self.assertEqual(key(1), "")
                chara_profile.set_nick_name(1, setting_id, "凯尔希")
                self.assertEqual(key(1), "凯尔希")
                self.assertIs(
                    chara_profile.cycle_setting(1, setting_id, 2), False
                )
                self.assertEqual(chara_profile.chara_setting(1)[setting_id], 0)
                self.assertEqual(key(1), "")

    def test_other_settings_leave_nick_names(self) -> None:
        """校验轮换设置 0、1、2 均返回 False 且不改动两项专属称呼。"""
        chara_profile.nick_name.set(1, "临光")
        chara_profile.nick_name_to_pl.set(1, "博士")
        for setting_id in (0, 1, 2):
            with self.subTest(setting_id=setting_id):
                self.assertIs(
                    chara_profile.cycle_setting(1, setting_id, 2), False
                )
                self.assertIs(
                    chara_profile.cycle_setting(1, setting_id, 2), False
                )
        self.assertEqual(
            [chara_profile.nick_name(1), chara_profile.nick_name_to_pl(1)],
            ["临光", "博士"],
        )
        self.assertEqual(chara_profile.chara_setting(1), {0: 0, 1: 0, 2: 0})


class UiFreeRunTest(FastTestCase):
    """无界面与结算隔离环境下的后端规则运行测试。"""

    def test_rules_run_without_ui_or_settle(self) -> None:
        """校验无界面子进程运行 RULES_RUN 结果正确且无受禁导入。"""
        child = run_ui_free(RULES_RUN, boot=CHILD_TABLES)
        self.assertEqual(
            child.payload,
            {
                "all": [0, 1, 1],
                "summon": [True, False],
                "codes": [3, 1],
                "hours": [True, False, True],
                "minutes": [False, True],
                "plan": [[9, 0], [23, 59]],
                "cycle": [True, False],
                "nick": "N",
                "off": False,
                "cleared": "",
            },
        )
        self.assertEqual((child.loaded, child.attempted), ([], []))
