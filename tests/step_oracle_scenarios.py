# -*- coding: UTF-8 -*-
"""
每步轨迹预言机的内置场景注册表与执行器
======================================
定义 ScenarioSpec 规格表与自包含 FullWorld 场景构建/执行逻辑，
涵盖多角色常规 REST、强制 1 分钟步进、24 小时 NPC 饥饿增长与食堂进食，
以及玩家经由 Instruct.EAT -> FoodBagPanel -> eat_food 的完整进食与后续饥饿增长。
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tests.step_oracle_digest import StepRecord
from tests.step_oracle_recorder import StepOracleRecorder
from tests.world import SEED, FullWorld, act, seed_everything

if TYPE_CHECKING:
    from Script.Kernel import core

ORACLE_ROOMS: tuple[tuple[str, ...], ...] = (
    ("宿舍", "1区", "101"),
    ("生娱", "食堂"),
    ("书", "图书馆"),
    ("教", "理论教室一"),
    ("中枢", "休息室"),
)
""" 多角色预言机场景确定性分布使用的房间路径 """

INITIAL_HUNGRY_LEVEL = 210
""" 饥饿场景初始饥饿值（高于 80% 阈值 192，确保饭点立即满足进食前提） """

PLAYER_EAT_DURATION = 5
""" 玩家食物背包进食行动固定耗时（分钟） """


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """单个内置预言机场景的注册规格"""

    name: str
    npc_count: int
    default_minutes: int
    forced_1min: bool
    snapshot_name: str
    runner: Callable[..., list[StepRecord]]


@contextlib.contextmanager
def _forced_npc_duration(minutes: int = 1) -> Generator[None]:
    """临时将非玩家角色的行动时长钳制为指定分钟数，退出时无条件还原"""
    from Script.Modules.gameplay_resolution import intent as intent_mod

    original = intent_mod.behavior_action

    def wrapped(
        who: int,
        intent: intent_mod.Intent,
        kind: str | None = None,
    ) -> core.Action:
        action = original(who, intent, kind)
        return (
            dataclasses.replace(action, duration=minutes)
            if who != 0
            else action
        )

    intent_mod.behavior_action = wrapped
    try:
        yield
    finally:
        intent_mod.behavior_action = original


def build_oracle_world(world: FullWorld, *, npc_count: int = 12) -> list[int]:
    """在 FullWorld 上构建确定性多角色测试局，确保 npc_count 名在编 NPC 均匀分布于多个真实房间"""
    from Script.Design import character_handle
    from Script.Modules.domains import facility, roster
    from Script.Modules.gameplay_resolution import recruit_service
    from Script.Modules.npc_action_choice import goals
    from tests import kernel_data
    from tests.kernel_project import activity, identity

    if not identity.exists(0):
        world.new_game()
    active = sorted(roster.active())
    if len(active) < npc_count:
        candidates = sorted(recruit_service.find_recruitable_npc())
        needed = npc_count - len(active)
        if len(candidates) < needed:
            raise RuntimeError(
                f"可招募干员不足：需要 {needed} 名，仅有 {len(candidates)} 名"
            )
        with kernel_data.writing():
            if facility.people_max() < npc_count:
                raise RuntimeError(
                    f"宿舍容量不足：需要 {npc_count}，当前上限 {facility.people_max()}"
                )
            for cid in candidates[:needed]:
                character_handle.get_new_character(cid)
                goals.drop(cid)
        active = sorted(roster.active())
    for room in ORACLE_ROOMS:
        world.scene(list(room))
    for idx, cid in enumerate(active):
        world.move(cid, list(ORACLE_ROOMS[idx % len(ORACLE_ROOMS)]))
    world.move(0, ["中枢", "博士房间"])
    with kernel_data.writing():
        activity.set_target(0, 0)
    return active


def _advance_rest_and_wait(minutes: int) -> None:
    """以 60 分钟 REST 与 5 分钟 WAIT 组合推进指定分钟数"""
    from Script.Core import constant
    from Script.UI.Panel import see_instruct_panel

    for step, instruct in (
        (60, constant.Instruct.REST),
        (5, constant.Instruct.WAIT),
    ):
        while minutes >= step:
            act(lambda ins=instruct: see_instruct_panel.dispatch_instruct(ins))
            minutes -= step


def _record_timed_run(
    minutes: int,
    *,
    forced_1min: bool,
    recorder: StepOracleRecorder | None,
    body: Callable[[], None],
) -> list[StepRecord]:
    """在可选 1 分钟钳制与录制器上下文中执行场景主体，并校验时钟精确推进 +minutes"""
    from Script.Kernel import core

    start_clock = core.world().clock
    active_recorder = recorder if recorder is not None else StepOracleRecorder()
    duration_ctx: contextlib.AbstractContextManager[None] = (
        _forced_npc_duration(1) if forced_1min else contextlib.nullcontext()
    )
    with duration_ctx, active_recorder:
        body()
    elapsed = core.world().clock - start_clock
    if elapsed != minutes:
        raise AssertionError(
            f"时钟推进不符合预期：期望 +{minutes} 分钟，实际 +{elapsed} 分钟"
        )
    return active_recorder.records


def _action_start_actors(
    records: Sequence[StepRecord], action_suffix: str
) -> set[int]:
    """提取轨迹中触发指定 action_start 后缀的角色编号集合"""
    return {
        int(rec.cause.split(":", 2)[1])
        for rec in records
        if rec.cause.startswith("action_start:")
        and rec.cause.endswith(action_suffix)
    }


def run_rest_scenario(
    world: FullWorld,
    *,
    minutes: int = 60,
    forced_1min: bool = False,
    seed: int = SEED,
    recorder: StepOracleRecorder | None = None,
) -> list[StepRecord]:
    """固定随机源并执行指定分钟数的玩家 REST 场景，校验时钟精确推进 +minutes 并返回每步轨迹"""
    if minutes <= 0 or minutes % 5 != 0:
        raise ValueError(f"minutes 必须为正的 5 的倍数，实际为 {minutes}")
    seed_everything(seed)
    return _record_timed_run(
        minutes,
        forced_1min=forced_1min,
        recorder=recorder,
        body=lambda: _advance_rest_and_wait(minutes),
    )


def run_npc_hunger_24h_scenario(
    world: FullWorld,
    *,
    minutes: int = 1440,
    forced_1min: bool = False,
    seed: int = SEED,
    recorder: StepOracleRecorder | None = None,
) -> list[StepRecord]:
    """构建半数初始饥饿与半数从 0 增长的 NPC，推进 24 小时并校验两组均发生买饭与进食"""
    from Script.Core import num
    from Script.Modules.domains import needs, roster
    from tests import kernel_data

    active = sorted(roster.active())
    if len(active) < 2:
        raise RuntimeError(f"至少需要 2 名在编干员，实际 {len(active)}")
    split = len(active) // 2
    hungry_npcs, grown_npcs = set(active[:split]), set(active[split:])
    with kernel_data.writing():
        needs.set(0, hunger=num.Num(0))
        for cid in active:
            level = INITIAL_HUNGRY_LEVEL if cid in hungry_npcs else 0
            needs.set(cid, hunger=num.from_int(level))

    records = run_rest_scenario(
        world,
        minutes=minutes,
        forced_1min=forced_1min,
        seed=seed,
        recorder=recorder,
    )
    for label, suffix in (
        ("buy_food", ":gameplay_resolution.buy_food"),
        ("eat_bag_food", ":gameplay_resolution.eat_bag_food"),
    ):
        actors = _action_start_actors(records, suffix)
        if not (actors & hungry_npcs) or not (actors & grown_npcs):
            raise AssertionError(
                f"24h 场景未覆盖双组 {label}：{sorted(actors)}"
            )
    return records


def _pick_edible_recipe_id() -> int:
    """选取确定性的普通可食用非酒精菜谱编号"""
    from Script.Config import game_config

    for rid in sorted(game_config.config_recipes):
        recipe = game_config.config_recipes[rid]
        if rid >= 0 and recipe.type in {0, 1, 5} and recipe.alcohol == 0:
            return rid
    raise RuntimeError("未找到可用的普通非酒精食用菜谱")


def run_player_eat_scenario(
    world: FullWorld,
    *,
    minutes: int = 65,
    forced_1min: bool = False,
    seed: int = SEED,
    recorder: StepOracleRecorder | None = None,
) -> list[StepRecord]:
    """经由真实 Instruct.EAT -> FoodBagPanel -> eat_food 路径进食并推进后续饥饿增长"""
    from Script.Config import game_config
    from Script.Core import constant, num
    from Script.Design import handle_premise
    from Script.Modules.domains import inventory, needs
    from Script.System.Cooking_System import cooking
    from Script.UI.Moudle import view
    from Script.UI.Panel import see_instruct_panel
    from tests import kernel_data

    if minutes < PLAYER_EAT_DURATION + 5 or minutes % 5 != 0:
        raise ValueError(
            f"player_eat 的 minutes 必须为 >= 10 的 5 的倍数，实际 {minutes}"
        )
    seed_everything(seed)
    recipe_id = _pick_edible_recipe_id()
    food_name = game_config.config_recipes[recipe_id].name
    food = cooking.create_food("0", recipe_id)
    food.special_seasoning = 0
    with kernel_data.writing():
        needs.set(0, hunger=num.from_int(INITIAL_HUNGRY_LEVEL))
        inventory.put_food(0, food)
    hunger_before = needs.get(0, "hunger")

    def pick_eat() -> None:
        premises = constant.instruct_premise_data.get(constant.Instruct.EAT, ())
        failed = [
            p for p in premises if not handle_premise.handle_premise(p, 0)
        ]
        if failed:
            raise AssertionError(f"Instruct.EAT 前提未满足：{failed}")
        see_instruct_panel.dispatch_instruct(constant.Instruct.EAT)
        if view.now_panel_id != constant.Panel.FOOD_BAG:
            raise AssertionError(f"未切换到 FOOD_BAG：{view.now_panel_id}")
        constant.panel_data[view.now_panel_id]()

    def run_body() -> None:
        world.player.press(food_name, food_name)
        act(pick_eat)
        world.player.check_done()
        if food.uid in inventory.foods(0):
            raise AssertionError("玩家进食后背包食物未被消耗")
        after_eat = needs.get(0, "hunger")
        if after_eat >= hunger_before:
            raise AssertionError(
                f"进食后饥饿未降：{hunger_before}->{after_eat}"
            )
        _advance_rest_and_wait(minutes - PLAYER_EAT_DURATION)
        after_grow = needs.get(0, "hunger")
        if after_grow <= after_eat:
            raise AssertionError(f"进食后饥饿未增：{after_eat}->{after_grow}")

    records = _record_timed_run(
        minutes, forced_1min=forced_1min, recorder=recorder, body=run_body
    )
    causes = {rec.cause for rec in records}
    for stage in ("action_start", "action_end"):
        expected = f"{stage}:0:gameplay_resolution.eat_food"
        if expected not in causes:
            raise AssertionError(f"玩家进食轨迹缺少 {expected}")
    return records


SCENARIO_SPECS: Mapping[str, ScenarioSpec] = {
    spec.name: spec
    for spec in (
        ScenarioSpec(
            "normal_rest_n12",
            12,
            60,
            False,
            "step_oracle_normal_n12.jsonl.gz",
            run_rest_scenario,
        ),
        ScenarioSpec(
            "forced_1min_n12",
            12,
            60,
            True,
            "step_oracle_forced1m_n12.jsonl.gz",
            run_rest_scenario,
        ),
        ScenarioSpec(
            "npc_hunger_24h_n6",
            6,
            1440,
            False,
            "step_oracle_npc_hunger_24h_n6.jsonl.gz",
            run_npc_hunger_24h_scenario,
        ),
        ScenarioSpec(
            "player_eat_n6",
            6,
            65,
            False,
            "step_oracle_player_eat_n6.jsonl.gz",
            run_player_eat_scenario,
        ),
    )
}
""" 内置预言机场景名到 ScenarioSpec 的注册表 """

SCENARIOS: Mapping[str, tuple[int, bool]] = {
    name: (spec.npc_count, spec.forced_1min)
    for name, spec in SCENARIO_SPECS.items()
}
""" 兼容旧接口：内置预言机场景名到 (npc_count, forced_1min) 的映射 """


def resolve_scenario_options(
    scenario: str,
    *,
    minutes: int | None = None,
    npc_count: int | None = None,
    forced_1min: bool = False,
) -> tuple[ScenarioSpec, int, int, bool]:
    """按场景注册表补全默认分钟数、干员数与强制 1 分钟标记"""
    spec = SCENARIO_SPECS[scenario]
    return (
        spec,
        spec.default_minutes if minutes is None else minutes,
        spec.npc_count if npc_count is None else npc_count,
        forced_1min or spec.forced_1min,
    )


def run_scenario(
    world: FullWorld,
    scenario: str,
    *,
    minutes: int | None = None,
    npc_count: int | None = None,
    forced_1min: bool = False,
    seed: int = SEED,
    recorder: StepOracleRecorder | None = None,
    build_world: bool = True,
) -> list[StepRecord]:
    """按注册场景名准备世界并执行对应预言机轨迹录制"""
    spec, mins, npcs, forced = resolve_scenario_options(
        scenario,
        minutes=minutes,
        npc_count=npc_count,
        forced_1min=forced_1min,
    )
    if build_world:
        build_oracle_world(world, npc_count=npcs)
    return spec.runner(
        world, minutes=mins, forced_1min=forced, seed=seed, recorder=recorder
    )
