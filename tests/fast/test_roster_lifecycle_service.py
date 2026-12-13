"""
干员在编生命周期服务测试
========================
覆盖子进程无界面导入与运行隔离、离线与上线状态转换、导航与越狱调用路径，以及结算效果委托等价性。
"""

from collections.abc import Callable
import importlib
from typing import Any, cast
from unittest import mock

from plugins import hunger as hunger_plugin
from Script.Config import game_config
from Script.Core import constant, constant_effect, game_type, num
from Script.Design import game_time
from Script.Kernel import contract, core
from Script.Modules.domains import activity, diplomacy, dirty, flags, h_state
from Script.Modules.domains import hunger, location, needs, prison, relations
from Script.Modules.domains import roster, status
from Script.Modules.gameplay_resolution import navigation_service
from Script.Modules.gameplay_resolution import prison_service
from Script.Modules.gameplay_resolution import roster_lifecycle_service as svc
from Script.System.Field_Commission_System import field_commission_function
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

ASSISTANT, PRISONER, DIPLOMAT, ENVOY = 1, 2, 3, 4
""" 四个测试用干员角色编号：助理、囚犯、离任外交官与到任外交官。 """
AEGIR = 1
""" 出生地编号 1 对应的目标国家（阿戈尔）。 """
GATE = ["中枢", "博士房间"]
""" 上线前写入 move_target 的测试场景路径，用于核对合并行动时保留移动目标。 """
FEEL_STATES = tuple(
    sid
    for sid, state in game_config.config_character_state.items()
    if state.type == 0
)
""" 配置中类型为 0 的全部角色状态编号元组。 """
NEEDS = ("hit", "mana", "hunger", "tired", "urine", "sleep")
""" 角色上线时重置的六项基础需求字段名元组。 """
FX = constant_effect.BehaviorEffect
""" 行为结算效果枚举类引用。 """
OFF_LINE = {
    "roster": False,
    "position": ["0", "0"],
    "assistant": [0, [0]],
    "flags": [0, True, False, 0],
    "cleared": [[0], 0, 0],
    "behavior": [constant.Behavior.SHARE_BLANKLY, 0, False],
    "move_target": [],
    "event": ["", False],
}
""" 角色离线后各观测字段的预期快照，含行动与事件重置为默认值。 """
ON_LINE = {
    "roster": True,
    "needs": [num.from_int(100), num.from_int(100), 0, 0, 0, 0],
    "flags": [0, True, False, AEGIR],
    "behavior": [constant.Behavior.SHARE_BLANKLY, 0, True],
    "move_target": GATE,
    "state": constant.CharacterStatus.STATUS_ARDER,
    "target": ASSISTANT,
}
""" 角色上线后各观测字段的预期快照。 """
BLOCKED = frozenset(
    "Script.UI Script.Settle Script.System.Instruct_System.handle_instruct"
    " Script.Core.flow_handle Script.Core.io_init Script.Core.game_init"
    " Script.Frontend Script.Modules.tk_ui tkinter _tkinter PIL.ImageTk".split()
)
""" 子进程导入与运行测试共用的界面、结算包、流程初始化、前端与 Tk 拦截模块前缀集合。 """
UI_FREE_RUN = """
from Script.Config import map_config
from Script.Modules.domains import warehouse
from tests import kernel_data, world
map_config.init_map_data(edges=False)
world.MinimalWorld.__init__ = lambda self: None
from tests.fast import WORLD, test_roster_lifecycle_service as case
case.contract.mount_plugins((case.hunger_plugin.PLUGIN,))
WORLD.reset = lambda: (
    kernel_data.reset_clock(world.start_time(), {}),
    kernel_data.written(warehouse.start, {}),
    world.seed_everything(),
)
payload["result"] = [case.run_lifecycle(), case.run_callers()]
"""
""" 运行期全量拦截子进程的脚本：打桩 MinimalWorld.__init__ 跳过完整引导，让快速层登记 FastWorld 并绑定轻量 reset（地图、开局时钟与空仓库库存），再导入本模块执行生命周期与越狱抵达两条路径。 """
CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_achievement,
    game_config.load_assistant_services,
    game_config.load_birthplace,
    game_config.load_body_manage_requirement,
    game_config.load_body_part,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_resouce,
    game_config.load_talent_type_data,
}
""" 运行期子进程载入的配置表：两条路径读到的表 """
SERVICES = "roster_lifecycle_service, navigation_service, prison_service"
""" 导入隔离测试加载的三个无界面后端服务名列表。 """


def fresh_world() -> None:
    """重置测试世界并创建博士及四名测试干员。"""
    FastTestCase().setUp()
    world = FastTestCase.world
    world.chara(0, "博士")
    for cid in (ASSISTANT, PRISONER, DIPLOMAT, ENVOY):
        world.chara(cid, f"干员{cid}")


def prepare(cid: int) -> None:
    """为角色写入非默认状态：设助理与服务、跟随囚禁标记、状态污浊束缚、需求、等待行动与事件。"""
    relations.assistant_character_id.set(0, cid)
    services = relations.assistant_services(cid)
    relations.assistant_services.set(cid, {key: 1 for key in services})
    flags.set(cid, is_follow=1, imprisonment=True)
    for sid in FEEL_STATES:
        status.set(cid, sid, num.from_int(50))
    dirty.set(cid, a_clean=2)
    h_state.set(cid, bondage=2)
    needs.set(
        cid,
        hit=num.from_int(1),
        mana=num.from_int(1),
        tired=num.from_int(30),
        urine=num.from_int(30),
        sleep=num.from_int(30),
    )
    hunger.set(cid, num.from_int(30))
    activity.update_behavior(
        cid, behavior_id=constant.Behavior.WAIT, duration=30, move_target=GATE
    )
    activity.set_event(cid, event_id="e", skip_instruct_talk=True)


def observe(cid: int) -> dict[str, Any]:
    """提取角色在编、位置、助理、标记、状态、需求、行动与事件的可序列化观测字典。"""
    b = activity.behavior(cid)
    e = activity.event(cid)
    need = {**needs.of(cid), "hunger": hunger.get(cid)}
    services = relations.assistant_services(cid).values()
    assistant = relations.assistant_character_id(0)
    feel = sorted({status.of(cid)[sid] for sid in FEEL_STATES})
    cleaned = [dirty.get(cid, "a_clean"), h_state.get(cid, "bondage")]
    started = b.start_time == game_time.now()
    named = ("is_follow", "imprisonment", "escaping", "in_diplomatic_visit")
    return {
        "roster": roster.has(cid),
        "position": activity.position(cid),
        "assistant": [assistant, sorted(set(services))],
        "flags": [flags.get(cid, name) for name in named],
        "cleared": [feel, *cleaned],
        "needs": [need[key] for key in NEEDS],
        "behavior": [b.behavior_id, b.duration, started],
        "move_target": list(b.move_target),
        "state": activity.state(cid),
        "target": activity.target(cid),
        "event": [e.event_id, e.skip_instruct_talk],
    }


def run_lifecycle() -> dict[str, Any]:
    """在同一写入块内对角色依次执行离线与上线，返回两次观测结果及排入的打断列表。"""
    fresh_world()
    with kernel_data.writing():
        prepare(ASSISTANT)
        svc.chara_off_line(ASSISTANT)
        off = observe(ASSISTANT)
        flags.set(ASSISTANT, in_diplomatic_visit=AEGIR, escaping=True)
        activity.update_behavior(ASSISTANT, move_target=GATE)
        with kernel_data.capture_interrupts() as interrupted:
            svc.chara_on_line(ASSISTANT, game_time.now())
        on = observe(ASSISTANT)
    return {"off": off, "on": on, "interrupted": interrupted}


def run_callers() -> dict[str, Any]:
    """打桩委托写入与提示回调后执行越狱与抵达结算，返回抵达标志、观测结果与打断列表。"""
    fresh_world()
    now = game_time.now()
    with (
        kernel_data.writing(),
        mock.patch.object(field_commission_function, "create_temp_commission"),
    ):
        prison.imprison(PRISONER, now, 90)
        flags.set(PRISONER, imprisonment=True)
        prison_service.escape_success(PRISONER)
        diplomacy.set_post(location.START, diplomat=DIPLOMAT, policy=1)
        diplomacy.set_post(AEGIR, diplomat=ENVOY, policy=1)
        roster.remove(ENVOY)
        location.set_move(AEGIR, now)
        with kernel_data.capture_interrupts() as interrupted:
            arrived = navigation_service.judge_arrive()
        seen = [observe(cid) for cid in (PRISONER, DIPLOMAT, ENVOY)]
        return {"arrived": arrived, "seen": seen, "interrupted": interrupted}


class FreshProcessTest(FastTestCase):
    """独立子进程模块隔离与无结算包运行测试类。"""

    def test_imports_load_no_ui_or_settle(self) -> None:
        """在子进程按 BLOCKED 拦截导入三项无界面服务，断言导入成功且无拦截模块加载或尝试导入。"""
        body = f"from Script.Modules.gameplay_resolution import {SERVICES}"
        run = run_ui_free(body, blocked=BLOCKED)
        self.assertEqual((run.loaded, run.attempted), ([], []))

    def test_lifecycle_and_callers_run_without_settle(self) -> None:
        """在全量拦截 BLOCKED 的无界面子进程中执行生命周期与越狱抵达路径，校验字段与打断且无拦截加载。"""
        run = run_ui_free(UI_FREE_RUN, boot=CHILD_TABLES, blocked=BLOCKED)
        self.assertEqual((run.loaded, run.attempted), ([], []))
        lifecycle, callers = cast(list[Any], run.payload["result"])
        off, on = lifecycle["off"], lifecycle["on"]
        self.assertEqual({key: off[key] for key in OFF_LINE}, OFF_LINE)
        self.assertEqual({key: on[key] for key in ON_LINE}, ON_LINE)
        self.assertEqual(lifecycle["interrupted"], [str(ASSISTANT)])
        self.assertTrue(callers["arrived"])
        prisoner, diplomat, envoy_seen = callers["seen"]
        self.assertEqual(prisoner["position"], ["0", "0"])
        self.assertEqual(diplomat["position"], ["0", "0"])
        envoy = [envoy_seen[key] for key in ("roster", "behavior", "state")]
        self.assertEqual(envoy, [True, ON_LINE["behavior"], ON_LINE["state"]])
        self.assertEqual(callers["interrupted"], [str(ENVOY)])


class SettleEffectTest(FastTestCase):
    """结算效果包装函数与生命周期服务等价性测试类。"""

    def test_repeated_online_resets_in_one_step(self) -> None:
        self.world.chara(0)
        self.world.chara(ASSISTANT)
        kernel_data.written(svc.chara_off_line, ASSISTANT)
        who = str(ASSISTANT)
        arrival = contract.Plugin("arrival")

        def arrive(_view: contract.View, cid: int) -> contract.Changes:
            svc.chara_on_line(cid, game_time.now())
            svc.chara_on_line(cid, game_time.now())
            return ()

        arrival.event(
            "return",
            watch=(contract.ROSTER,),
            trigger=lambda view: None if view.has(who) else ASSISTANT,
            handler=arrive,
        )
        contract.mount_plugins((hunger_plugin.PLUGIN, arrival))
        self.addCleanup(contract.unmount_plugins)
        with contract.stale_read_guard():
            core.step()
        self.assertTrue(roster.has(ASSISTANT))
        self.assertEqual(hunger.get(ASSISTANT), 0)

    def test_online_reset_rolls_back_with_roster(self) -> None:
        self.world.chara(0)
        self.world.chara(ASSISTANT)
        with kernel_data.writing():
            hunger.set(ASSISTANT, num.from_int(30))
            svc.chara_off_line(ASSISTANT)
        with contract.stale_read_guard(), kernel_data.scratch():
            svc.chara_on_line(ASSISTANT, game_time.now())
            self.assertEqual(hunger.get(ASSISTANT), 0)
        self.assertFalse(roster.has(ASSISTANT))
        self.assertEqual(hunger.get(ASSISTANT), num.from_int(30))

    def outcome(self, call: Callable[[], object]) -> core.GameState:
        """在已准备好的世界单次写入块内执行调用，记录排入打断并返回最终游戏状态。"""
        fresh_world()
        kernel_data.written(prepare, ASSISTANT)
        with (
            kernel_data.writing(),
            kernel_data.capture_interrupts() as interrupted,
        ):
            call()
        self.interrupted = interrupted
        return core.world().snapshot_with_index()

    def settle(self, effect: int, add_time: int) -> core.GameState:
        """加载默认结算模块并经 outcome 调用已登记的行为结算效果处理函数。"""
        importlib.import_module("Script.Settle.default")
        handler = constant.settle_behavior_effect_data[effect]
        change = game_type.CharacterStatusChange()
        now = game_time.now()
        return self.outcome(lambda: handler(ASSISTANT, add_time, change, now))

    def test_zero_add_time_changes_nothing(self) -> None:
        """验证三项已登记结算效果在 add_time 为 0 时不改动游戏状态且不排入打断。"""
        before = self.outcome(lambda: None)
        for effect in (FX.ASSISTANT_RESET, FX.CHARA_OFF_LINE, FX.CHARA_ON_LINE):
            with self.subTest(effect=effect):
                self.assertEqual(self.settle(effect, 0), before)
                self.assertEqual(self.interrupted, [])

    def test_effects_match_service_calls(self) -> None:
        """验证三项结算效果在 add_time 为 1 时会修改状态，且结果与打断列表与对应服务调用一致。"""
        now = game_time.now()
        untouched = self.outcome(lambda: None)
        for effect, call in (
            (FX.ASSISTANT_RESET, lambda: svc.clear_assistant(ASSISTANT)),
            (FX.CHARA_OFF_LINE, lambda: svc.chara_off_line(ASSISTANT)),
            (FX.CHARA_ON_LINE, lambda: svc.chara_on_line(ASSISTANT, now)),
        ):
            with self.subTest(effect=effect):
                settled = self.settle(effect, 1)
                settled_interrupts = self.interrupted
                self.assertNotEqual(settled, untouched)
                self.assertEqual(settled, self.outcome(call))
                self.assertEqual(settled_interrupts, self.interrupted)
