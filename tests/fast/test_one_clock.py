# -*- coding: UTF-8 -*-
"""
一个时钟：内核的 clock 就是游戏时间
===================================
- 两步时间流逝（clamp_time_elapse + time_elapse）：时钟单步最多推进 5 分钟并夹紧到下一个 0 点，
  time_elapse 在 clock 已更新后将全部在编存活角色从 ticked 连续演化到此刻，
  以 CommitCause == "time_elapse" 提交；跨进新一天时先结算到 0 点，
  NewDay 在 0 点、任何人选行动之前只跑一次。
- 连续演化分段不变性：1×30 分钟、6×5 分钟、30×1 分钟产出完全一致的精确数值。
- ArtsBreak 与 OrphanClass 照常在时钟结算后触发；正常行动收尾（actions.wrap_up）
  不再重复调用时间结算，仅时停中玩家 0 分钟行动按名义时长结算一次。
- 没有 ticked / settled_day 的 GameState 从它的时钟记起。
- game_time.minutes 与 at 互为逆运算，跨季也一样。
"""

import datetime
from dataclasses import replace
from fractions import Fraction
from unittest import mock

from immutables import Map

from Script.Core import constant, num
from Script.Design import character_behavior, game_time
from Script.Kernel import contract, core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    flags,
    h_meters,
    identity,
    modes,
    needs,
    player_ability,
    playthrough,
    pregnancy,
)
from tests import hunger_level as hunger
from Script.Modules.gameplay_resolution import (
    intent,
    starts,
    time_hooks,
)
from Script.Settle import past_day_settle, realtime_settle
from tests import chara_abilities as ca, chara_data, kernel_data
from tests.chara_activity import behave
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy
from tests.world import STANDARD_OUTFIT

NEW_DAY = "gameplay_resolution.time_hooks.NewDay"


class OneClockTest(FastTestCase):
    """内核时钟上的两步 time_elapse 连续演化、NewDay 与时间边界夹紧"""

    def setUp(self) -> None:
        """只扫描 NewDay；结算本身换成记录调用的替身"""
        super().setUp()
        self.enterContext(mock.patch.object(core, "_events", [NEW_DAY]))
        self.trace: list[tuple[str, int, core.JSON]] = []
        self.settled: list[tuple[int, int, int]] = []
        self.world.chara(0, "博士")
        self.npc = self.world.chara(1, "干员").cid

        def settle(
            cid: int, now: datetime.datetime, since: datetime.datetime
        ) -> None:
            self.settled.append(
                (cid, game_time.minutes(since), game_time.minutes(now))
            )

        def new_day() -> None:
            self.trace.append(("NewDay", core.world().clock, None))

        self.enterContext(
            mock.patch.object(
                realtime_settle, "character_aotu_change_value", settle
            )
        )
        self.enterContext(
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            )
        )
        self.enterContext(
            mock.patch.object(past_day_settle, "update_new_day", new_day)
        )
        from Script.Design import handle_npc_ai

        self.enterContext(
            mock.patch.object(handle_npc_ai, "early_end", return_value=False)
        )

    def start(self, clock: int) -> None:
        """
        建立玩家与一名干员各做 10 小时 Idle 行动的起始状态，从 clock 开始，并沿用当前状态的身份表
        Keyword arguments:
        clock -- 起始时钟
        """
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, clock, 600)
                )
                for who in ("0", str(self.npc))
            }
        )
        core.load((time_hooks,))
        core.reset_state(
            core.GameState(
                clock,
                characters,
                Map(
                    {
                        identity.KEY: core.world()
                        .global_data()
                        .get(identity.KEY),
                        time_hooks.TICKED: clock,
                        time_hooks.SETTLED_DAY: game_time.day(clock),
                    }
                ),
            )
        )

    def run_steps(self, n: int) -> None:
        """
        走 n 步，记下每步之后的时钟与 ticked
        Keyword arguments:
        n -- 步数
        """
        for __ in range(n):
            core.step()
            game = core.world().snapshot_with_index()
            self.trace.append(
                ("step", game.clock, game.data[time_hooks.TICKED])
            )

    def test_time_elapse_clamps_at_midnight_and_runs_new_day(self) -> None:
        """23:50 起：按 5 分钟步进并在 0 点停靠，先结算至 0 点再跑 NewDay，随后按 5 分钟继续推进"""
        day = game_time.day(game_time.minutes(datetime.datetime(2019, 3, 1)))
        midnight = (day + 1) * game_time.MINUTES_PER_DAY
        self.start(midnight - 10)
        self.run_steps(4)
        self.assertEqual(
            [entry for entry in self.trace if entry[0] == "NewDay"],
            [("NewDay", midnight, None)],
        )
        clocks = [clock for kind, clock, _ in self.trace if kind == "step"]
        self.assertEqual(
            clocks, [midnight - 5, midnight, midnight, midnight + 5]
        )
        intervals = sorted({(since, now) for _, since, now in self.settled})
        self.assertEqual(
            intervals,
            [
                (midnight - 10, midnight - 5),
                (midnight - 5, midnight),
                (midnight, midnight + 5),
            ],
        )
        self.assertEqual(
            sorted(cid for cid, since, _ in self.settled if since == midnight),
            [0, self.npc],
        )
        new_day_at = self.trace.index(("NewDay", midnight, None))
        self.assertEqual(
            self.trace[new_day_at - 1], ("step", midnight, midnight)
        )
        self.assertEqual(
            core.world().global_data()[time_hooks.SETTLED_DAY], day + 1
        )

    def test_day_change_settles_the_piece_before_midnight(self) -> None:
        """23:57 起：时钟停在 0 点，先把 23:57 到 0 点结算掉，再跑新一天，随后跨季进入 9 月 1 日"""
        day = game_time.day(game_time.minutes(datetime.datetime(2019, 6, 30)))
        midnight = (day + 1) * game_time.MINUTES_PER_DAY
        self.start(midnight - 3)
        self.run_steps(3)
        self.assertIn((0, midnight - 3, midnight), self.settled)
        self.assertEqual(
            [entry[1] for entry in self.trace if entry[0] == "NewDay"],
            [midnight],
        )
        self.assertEqual(game_time.now(), game_time.at(midnight + 5))
        self.assertEqual(game_time.now().month, 9)
        self.assertEqual(game_time.now().day, 1)

    def test_state_without_marks_starts_them_at_its_clock(self) -> None:
        """换进来的 GameState 没有 ticked / settled_day 时，从它的时钟记起，推进时从该时钟连续演化"""
        clock = game_time.minutes(datetime.datetime(2019, 12, 30, 23, 58))
        self.start(clock)
        table = core.world().global_data().get(identity.KEY)
        core.reset_state(
            replace(
                core.world().snapshot_with_index(),
                data=Map({identity.KEY: table}),
            )
        )
        self.assertEqual(
            dict(core.world().global_data()),
            {
                identity.KEY: table,
                time_hooks.TICKED: clock,
                time_hooks.SETTLED_DAY: game_time.day(clock),
            },
        )
        self.run_steps(1)
        self.assertEqual({since for _, since, _ in self.settled}, {clock})


class ContinuousEvolutionContractTest(FastTestCase):
    """验证两步 time_elapse 连续演化的分段不变性、提交原因、全局事件与去重收尾"""

    def _run_split_scenario(self, chunk_minutes: int) -> tuple[
        needs.Needs,
        needs.Needs,
        num.Num,
        num.Num,
        list[core.CommitCause],
    ]:
        """以 chunk_minutes 为步长推进 30 分钟，返回玩家与干员需求、玩家精液量与提交原因列表"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        total = 30
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        npc_id = self.world.chara(1, "干员").cid

        spy = Toy()
        causes: list[core.CommitCause] = []

        @spy.input_hook(core.clamp_time_elapse)
        def clamp_chunk(start: int, end: int) -> core.Intercept[int]:
            return core.Intercept(min(end, start + chunk_minutes))

        @spy.on_world_commit(tables=(time_hooks.TICKED,))
        def on_ticked(
            _w: core.World,
            _feed: tuple[tuple[int, int, int], ...],
            _roster: frozenset[str],
            cause: core.CommitCause,
        ) -> None:
            causes.append(cause)

        core.load((*backend_load_order.BACKEND_LOAD_ORDER, spy.module))
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, base, total),
                    (
                        core.world().character_data(who)
                        if core.world().has_character(who)
                        else core.EMPTY_DATA
                    ),
                )
                for who in ("0", str(npc_id))
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                },
            )
        )
        ca.zero_tables(0)
        ca.zero_tables(npc_id)
        ca.talent(npc_id)[27] = 1
        behave(0, constant.Behavior.WAIT, start_time=start_dt, duration=total)
        behave(
            npc_id,
            constant.Behavior.REST,
            start_time=start_dt,
            duration=total,
        )
        kernel_data.set_needs(
            0,
            hit=num.from_int(1000),
            hit_max=1000,
            mana=num.from_int(1000),
            mana_max=1000,
            sanity=num.from_int(100),
            sanity_max=100,
            tired=num.Num(0),
            urine=num.Num(0),
            drunk=num.Num(0),
        )
        kernel_data.put(hunger.set, 0, num.Num(0))
        kernel_data.set_needs(
            npc_id,
            hit=num.from_int(500),
            hit_max=1000,
            mana=num.from_int(500),
            mana_max=1000,
            tired=num.from_int(40),
            urine=num.Num(0),
            milk=num.Num(0),
            drunk=num.from_int(20),
        )
        kernel_data.put(hunger.set, npc_id, num.from_int(100))
        kernel_data.put(
            h_meters.set,
            0,
            semen=num.Num(0),
            semen_max=100,
            eja=num.Num(0),
            eja_max=100,
        )
        kernel_data.put(pregnancy.set_milk_max, npc_id, 200)
        kernel_data.put(player_ability.set, 0, visual=True)
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 11, 2
        )
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 12, 1
        )
        from Script.Design import handle_npc_ai

        with (
            mock.patch("random.randint", return_value=100),
            mock.patch.object(contract.KeyedRng, "randint", return_value=100),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            steps = total // chunk_minutes
            for _ in range(steps):
                core.step()
        self.assertEqual(core.world().clock, base + total)
        self.assertEqual(
            core.world().global_data()[time_hooks.TICKED], base + total
        )
        p_needs = needs.of(0)
        n_needs = needs.of(npc_id)
        p_hunger = hunger.get(0)
        p_semen: num.Num = h_meters.of(0)["semen"]
        return p_needs, n_needs, p_hunger, p_semen, causes

    def test_split_invariance_across_1x30_6x5_30x1(self) -> None:
        """1×30m、6×5m 与 30×1m 经 time_elapse 连续演化的需求、乳汁、醉酒、精液与理智完全一致"""
        p30, n30, h30, s30, causes30 = self._run_split_scenario(30)
        self.assertEqual(causes30, ["time_elapse"])
        self.assertGreater(h30, 0)
        self.assertGreater(p30["urine"], 0)
        self.assertGreater(p30["tired"], 0)
        self.assertLess(p30["sanity"], num.from_int(100))
        self.assertGreater(s30, 0)
        self.assertGreater(n30["milk"], 0)
        self.assertGreater(n30["hit"], num.from_int(500))
        self.assertGreater(n30["mana"], num.from_int(500))
        self.assertLess(n30["drunk"], num.from_int(20))

        for chunk in (5, 1):
            with self.subTest(chunk=chunk):
                self.tearDown()
                self.setUp()
                pc, nc, hc, sc, causes = self._run_split_scenario(chunk)
                self.assertEqual(causes, ["time_elapse"] * (30 // chunk))
                self.assertEqual(pc["tired"], p30["tired"])
                self.assertEqual(pc["urine"], p30["urine"])
                self.assertEqual(hc, h30)
                self.assertEqual(pc["sanity"], p30["sanity"])
                self.assertEqual(pc["drunk"], p30["drunk"])
                self.assertEqual(sc, s30)
                self.assertEqual(nc["tired"], n30["tired"])
                self.assertEqual(nc["urine"], n30["urine"])
                self.assertEqual(nc["milk"], n30["milk"])
                self.assertEqual(nc["drunk"], n30["drunk"])
                self.assertEqual(nc["hit"], n30["hit"])
                self.assertEqual(nc["mana"], n30["mana"])

    def test_arts_break_and_orphan_class_fire_after_time_elapse(self) -> None:
        """time_elapse 耗尽理智后 ArtsBreak 照常触发，课堂模式玩家不在 H 时 OrphanClass 照常下课"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        characters = Map(
            {
                "0": core.Character(
                    core.Action("0", core.idle.name, None, base, 10),
                    (
                        core.world().character_data("0")
                        if core.world().has_character("0")
                        else core.EMPTY_DATA
                    ),
                )
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                },
            )
        )
        behave(0, constant.Behavior.WAIT, start_time=start_dt, duration=10)
        ca.zero_tables(0)
        chara_data.seed(0, STANDARD_OUTFIT)
        kernel_data.set_needs(
            0,
            hit=num.from_int(100),
            hit_max=100,
            mana=num.from_int(100),
            mana_max=100,
            sanity=num.exact(Fraction(1, 2)),
        )
        kernel_data.put(player_ability.set, 0, visual=True)
        kernel_data.set_world(modes.set_sex_class, True)
        kernel_data.put(flags.set, 0, is_h=True)

        orphan_called: list[int] = []
        from Script.System.Education_System import sex_class_handle

        def fake_orphan() -> None:
            orphan_called.append(core.world().clock)
            modes.set_sex_class(False)

        with mock.patch.object(
            sex_class_handle, "settle_orphan_class", fake_orphan
        ):
            core.step()
            self.assertEqual(core.world().clock, base + 5)
            self.assertGreater(needs.of(0)["sanity"], 0)
            core.step()
            self.assertEqual(core.world().clock, base + 10)
            self.assertEqual(needs.of(0)["sanity"], 0)
            core.step()
            self.assertFalse(player_ability.get(0, "visual"))
            kernel_data.put(flags.set, 0, is_h=False)
            core.step()
        self.assertEqual(orphan_called, [base + 10])

    def test_wrap_up_skips_redundant_settlement_except_time_stop(self) -> None:
        """正常行动收尾不重复结算；时停中玩家 0 分钟行动收尾按名义时长结算一次"""
        base = game_time.minutes(datetime.datetime(2019, 3, 1, 10, 0))
        start_dt = game_time.at(base)
        self.world.chara(0, "博士")
        npc_id = self.world.chara(1, "干员").cid
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        p_act = core.Action(
            "0",
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 10},
            base,
            10,
        )
        n_act = core.Action(
            str(npc_id),
            intent.action_id_for(constant.Behavior.WAIT),
            {"behavior_id": constant.Behavior.WAIT, "minutes": 10},
            base,
            10,
        )
        characters = Map(
            {
                "0": core.Character(
                    p_act,
                    (
                        core.world().character_data("0")
                        if core.world().has_character("0")
                        else core.EMPTY_DATA
                    ),
                ),
                str(npc_id): core.Character(
                    n_act,
                    (
                        core.world().character_data(str(npc_id))
                        if core.world().has_character(str(npc_id))
                        else core.EMPTY_DATA
                    ),
                ),
            }
        )
        core.reset_state(
            core.with_data(
                core.GameState(base, characters, core.world().global_data()),
                {
                    time_hooks.TICKED: base,
                    time_hooks.SETTLED_DAY: game_time.day(base),
                },
            )
        )
        behave(0, constant.Behavior.WAIT, start_time=start_dt, duration=10)
        behave(npc_id, constant.Behavior.WAIT, start_time=start_dt, duration=10)
        for cid in (0, npc_id):
            kernel_data.set_needs(
                cid,
                hit=num.from_int(100),
                hit_max=100,
                mana=num.from_int(100),
                mana_max=100,
                sanity=num.from_int(100),
            )

        calls: list[tuple[int, int, int]] = []

        def spy_settle(
            cid: int, now: datetime.datetime, since: datetime.datetime
        ) -> None:
            calls.append(
                (cid, game_time.minutes(since), game_time.minutes(now))
            )

        from Script.Design import handle_npc_ai

        with (
            mock.patch.object(
                realtime_settle, "character_aotu_change_value", spy_settle
            ),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(character_behavior, "end_action"),
            mock.patch.object(character_behavior, "player_after_end"),
            mock.patch.object(handle_npc_ai, "before_pick"),
            mock.patch.object(handle_npc_ai, "early_end", return_value=False),
        ):
            core.step()
            core.step()
            self.assertEqual(
                calls,
                [
                    (0, base, base + 5),
                    (npc_id, base, base + 5),
                    (0, base + 5, base + 10),
                    (npc_id, base + 5, base + 10),
                ],
            )
            calls.clear()
            core.step()
            core.step()
            self.assertEqual(calls, [])

            now = core.world().clock
            kernel_data.set_world(modes.set_time_stop, True)
            behave(
                0,
                constant.Behavior.WAIT,
                start_time=game_time.at(now),
                duration=5,
            )
            ts_act = core.Action(
                "0",
                intent.action_id_for(constant.Behavior.WAIT),
                {"behavior_id": constant.Behavior.WAIT, "minutes": 5},
                now,
                0,
            )
            core.reset_state(
                core.GameState(
                    now,
                    core.world()
                    .snapshot()
                    .characters.set(
                        "0",
                        core.Character(
                            ts_act, core.world().character_data("0")
                        ),
                    ),
                    core.world().global_data(),
                )
            )
            core.step()
            self.assertEqual(calls, [(0, now, now + 5)])
        self.assertTrue(
            core.has_end(
                core.Action(
                    "0",
                    intent.action_id_for(constant.Behavior.WAIT),
                    None,
                    0,
                    1,
                )
            )
        )
        _ = starts


class ClockHelpersTest(FastTestCase):
    """分钟数与游戏时间的换算"""

    def test_minutes_and_at_round_trip_across_seasons(self) -> None:
        """两年里每隔 997 分钟取一点，minutes(at(m)) == m，at(m) 总在四季月上"""
        first = game_time.minutes(datetime.datetime(2019, 3, 1))
        for m in range(first, first + 2 * game_time.YEAR_DAY * 1440, 997):
            with self.subTest(m=m):
                self.assertEqual(game_time.minutes(game_time.at(m)), m)
                self.assertIn(
                    game_time.at(m).month, game_time.SEASON_MONTH_LIST
                )
        self.assertEqual(
            game_time.at(first + game_time.SEASON_DAY * 1440),
            datetime.datetime(2019, 6, 1),
        )
