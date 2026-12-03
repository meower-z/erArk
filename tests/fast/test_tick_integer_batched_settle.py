"""
连续时间结算的整数时钟、有理数累加、批量需求提交与零时长跳过回归测试
====================================================================
验证整数有理数累加与 Fraction 运算的值与类型等价、跨午夜与跨季时间换算等价、
needs.batch 夹紧与零增量跳过语义，以及零时长 tick_one 跳过与触发器读追踪不变。
"""

import datetime
from fractions import Fraction
from unittest import mock

from immutables import Map

from Script.Core import constant, num
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import activity, identity, needs
from Script.Modules.gameplay_resolution import time_hooks, working
from Script.Settle import past_day_settle, realtime_settle
from tests.fast.base import FastTestCase


class RationalArithmeticParityTest(FastTestCase):
    """整数分子分母精确累加与 Fraction 运算的值与类型完全一致"""

    def assertSameNum(self, got: num.Num, want: num.Num) -> None:
        """
        断言两数不仅数学相等且运行时类型同为 int 或 Fraction
        Keyword arguments:
        got -- 被测结果
        want -- 参照 Fraction 表达式结果
        """
        self.assertEqual(got, want)
        self.assertIs(type(got), type(want))

    def test_add_rational_matches_fraction_and_bounds_types(self) -> None:
        """涵盖 int/Fraction 起点、正负零增量、上下限内外与恰好压线"""
        olds: tuple[num.Num, ...] = (
            0,
            100,
            240,
            Fraction(0, 1),
            Fraction(7, 72),
            Fraction(239, 1),
            Fraction(240, 1),
        )
        deltas = (
            (0, 1),
            (7, 72),
            (35, 72),
            (1, 1),
            (-1, 3),
            (-5, 3),
            (450, 400),
        )
        bounds: tuple[tuple[num.Num | None, num.Num | None], ...] = (
            (None, None),
            (240, None),
            (None, 0),
            (100, 0),
            (Fraction(240, 1), Fraction(0, 1)),
        )
        for old in olds:
            for dn, dd in deltas:
                for hi, lo in bounds:
                    with self.subTest(old=old, dn=dn, dd=dd, hi=hi, lo=lo):
                        want: num.Num = old + Fraction(dn, dd)
                        if hi is not None:
                            want = min(want, hi)
                        if lo is not None:
                            want = max(want, lo)
                        got = num.add_rational(old, dn, dd, hi=hi, lo=lo)
                        self.assertSameNum(got, want)

    def test_add_rational_rejects_non_positive_denom(self) -> None:
        """非正分母抛 ValueError"""
        for bad in (0, -3):
            with self.subTest(denom=bad):
                with self.assertRaises(ValueError):
                    num.add_rational(10, 1, bad)

    def test_whole_shown_and_jitter_exact_parity(self) -> None:
        """whole/shown 向下取整含负数，jitter 与 Fraction 乘法完全一致"""
        for val in (0, 5, -3, Fraction(7, 2), Fraction(-1, 2), Fraction(-4, 2)):
            with self.subTest(val=val):
                self.assertEqual(num.whole(val), num.shown(val))
                self.assertIs(type(num.whole(val)), int)
        with mock.patch("random.randint", return_value=87):
            self.assertSameNum(
                num.jitter(Fraction(7, 72), 80, 120),
                Fraction(7, 72) * Fraction(87, 100),
            )
            self.assertSameNum(num.jitter(15, 80, 120), 15 * Fraction(87, 100))


class CalendarIntegerParityTest(FastTestCase):
    """游戏日历整数换算在跨午夜、跨季、跨年、非季月与 31 日上保持精确一致"""

    def test_calendar_boundaries_round_trip_and_deltas(self) -> None:
        """跨午夜、季末 30 日到下季 1 日、年末 12/30 到次年 3/1 的分钟、天数与星期推算一致"""
        boundaries = (
            datetime.datetime(2019, 3, 1, 0, 0),
            datetime.datetime(2019, 3, 30, 23, 55),
            datetime.datetime(2019, 6, 1, 0, 0),
            datetime.datetime(2019, 6, 30, 23, 59),
            datetime.datetime(2019, 9, 1, 0, 0),
            datetime.datetime(2019, 12, 30, 23, 57),
            datetime.datetime(2020, 3, 1, 0, 0),
        )
        for dt in boundaries:
            m = game_time.minutes(dt)
            gt = game_time.at(m)
            self.assertEqual(gt, dt)
            self.assertEqual(game_time.minutes(gt), m)
            self.assertEqual(
                gt.weekday(), game_time.get_anchor_date(gt).weekday()
            )
            nxt = game_time.next_midnight(m)
            self.assertEqual(game_time.at(nxt).hour, 0)
            self.assertEqual(game_time.at(nxt).minute, 0)
            self.assertEqual(game_time.day(nxt), game_time.day(m) + 1)
        year_end = game_time.at(
            game_time.minutes(datetime.datetime(2019, 12, 30, 23, 57))
        )
        next_year = game_time.get_sub_date(minute=5, old_date=year_end)
        self.assertEqual(next_year, datetime.datetime(2020, 3, 1, 0, 2))
        self.assertEqual(next_year - year_end, datetime.timedelta(minutes=5))
        self.assertEqual(
            game_time.count_day_for_datetime(
                datetime.datetime(2019, 3, 30, 12, 0),
                datetime.datetime(2019, 6, 1, 11, 59),
            ),
            0,
        )
        self.assertEqual(
            game_time.count_day_for_datetime(
                datetime.datetime(2019, 3, 30, 12, 0),
                datetime.datetime(2019, 6, 1, 12, 0),
            ),
            1,
        )
        self.assertEqual(
            game_time.count_day_for_datetime(
                datetime.datetime(2019, 6, 1, 12, 0),
                datetime.datetime(2019, 3, 30, 12, 0),
            ),
            -1,
        )

    def test_non_season_month_day31_and_subminute_fallback(self) -> None:
        """非季月、31 日与含秒时间均按原游戏日历规则处理"""
        self.assertEqual(
            game_time.to_game_time(datetime.datetime(2020, 1, 15, 8, 30)),
            datetime.datetime(2020, 3, 1, 0, 0),
        )
        self.assertEqual(
            game_time.to_game_time(datetime.datetime(2020, 3, 31, 10, 0)),
            datetime.datetime(2020, 6, 1, 0, 0),
        )
        with_sec = game_time.GameTime(2020, 3, 1, 12, 0, 30)
        self.assertEqual(
            with_sec + datetime.timedelta(seconds=45),
            datetime.datetime(2020, 3, 1, 12, 1, 15),
        )
        self.assertEqual(
            with_sec - datetime.datetime(2020, 3, 1, 12, 0, 10),
            datetime.timedelta(seconds=20),
        )

    def test_get_true_add_time_across_midnight_and_season(self) -> None:
        """跨午夜与跨季行为重叠时长以整数分钟准确计算"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员")
        start = game_time.at(
            game_time.minutes(datetime.datetime(2019, 6, 30, 23, 55))
        )
        with working.based_on(core.state()):
            activity.update_behavior(
                npc.cid,
                behavior_id=constant.Behavior.WAIT,
                start_time=start,
                duration=20,
            )
            mid = game_time.get_sub_date(minute=5, old_date=start)
            after = game_time.get_sub_date(minute=10, old_date=start)
            self.assertEqual(
                realtime_settle.get_true_add_time(npc.cid, mid, start), 5
            )
            self.assertEqual(
                realtime_settle.get_true_add_time(npc.cid, after, mid), 5
            )
            self.assertEqual(
                realtime_settle.get_true_add_time(npc.cid, start, start), 0
            )


class BatchedNeedsAndZeroElapsedTest(FastTestCase):
    """需求批量写入等价性、零增量跳过与零时长 tick_one 跳过"""

    def test_needs_batch_parity_and_noop_skip(self) -> None:
        """needs.batch 与逐次 add/set 产生完全相同结果，空批次与整数零增量不产生写入"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员")
        ops: tuple[needs.BatchOp, ...] = (
            ("add", "tired", Fraction(35, 72), 160, None),
            ("add", "urine", Fraction(12, 5), 300, None),
            ("add", "hunger", Fraction(15, 4), 240, None),
            ("set", "sleep", Fraction(5, 2)),
            ("add", "sleep", Fraction(-10, 1), 100, 0),
        )
        with working.based_on(core.state()) as seq_buf:
            needs.add(npc.cid, "tired", Fraction(35, 72), max=160)
            needs.add(npc.cid, "urine", Fraction(12, 5), max=300)
            needs.add(npc.cid, "hunger", Fraction(15, 4), max=240)
            needs.set(npc.cid, sleep=Fraction(5, 2))
            needs.add(npc.cid, "sleep", Fraction(-10, 1), max=100, min=0)
            seq_val = dict(needs.of(npc.cid))
            self.assertEqual(
                len(seq_buf.pending[(str(npc.cid), needs.KEY)].ops), 5
            )

        with working.based_on(core.state()) as batch_buf:
            needs.batch(npc.cid, ops)
            batch_val = dict(needs.of(npc.cid))
            self.assertEqual(
                len(batch_buf.pending[(str(npc.cid), needs.KEY)].ops), 1
            )
        self.assertEqual(batch_val, seq_val)
        for key in seq_val:
            self.assertIs(type(batch_val[key]), type(seq_val[key]))

        with working.based_on(core.state()) as noop_buf:
            needs.batch(npc.cid, ())
            needs.batch(npc.cid, (("add", "tired", 0, None, None),))
            needs.add(npc.cid, "tired", 0)
            needs.set(npc.cid)
            self.assertNotIn((str(npc.cid), needs.KEY), noop_buf.pending)

    def test_realtime_tick_commits_single_needs_write_per_character(
        self,
    ) -> None:
        """一次连续时间结算把多维需求改动合并为单次 needs 写入"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员")
        start = game_time.now()
        with working.based_on(core.state()) as buf:
            needs.set(npc.cid, tired=20, hunger=50, urine=10, sleep=20)
            buf.pending[(str(npc.cid), needs.KEY)].ops.clear()
            activity.update_behavior(
                npc.cid,
                behavior_id=constant.Behavior.SLEEP,
                start_time=start,
                duration=60,
            )
            realtime_settle.character_aotu_change_value(
                npc.cid,
                start + datetime.timedelta(minutes=5),
                start,
            )
            ops = buf.pending[(str(npc.cid), needs.KEY)].ops
            self.assertEqual(len(ops), 1)
            self.assertEqual(ops[0][0], "set")

    def test_tick_one_skips_zero_elapsed_and_trigger_tracking_holds(
        self,
    ) -> None:
        """ticked == clock 时 tick_one 早退不调用结算；Tick 与 NewDay 读追踪正常触发"""
        self.world.chara(0, "博士")
        npc = self.world.chara(1, "干员").cid
        day = game_time.day(game_time.minutes(datetime.datetime(2019, 3, 1)))
        midnight = (day + 1) * game_time.MINUTES_PER_DAY
        clock = midnight - 5
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, core.idle.name, None, clock, 600)
                )
                for who in ("0", str(npc))
            }
        )
        events_fired: list[tuple[str, int]] = []

        def fake_settle(
            cid: int, now: datetime.datetime, since: datetime.datetime
        ) -> None:
            events_fired.append(("settle", cid))

        def fake_new_day() -> None:
            events_fired.append(("new_day", core.state().clock))

        with (
            mock.patch.object(
                core,
                "_events",
                [
                    "gameplay_resolution.time_hooks.Tick",
                    "gameplay_resolution.time_hooks.NewDay",
                ],
            ),
            mock.patch.object(
                realtime_settle, "character_aotu_change_value", fake_settle
            ),
            mock.patch.object(
                realtime_settle, "change_character_persistent_state"
            ),
            mock.patch.object(past_day_settle, "update_new_day", fake_new_day),
        ):
            from Script.Design import handle_npc_ai

            with mock.patch.object(
                handle_npc_ai, "early_end", return_value=False
            ):
                core.load((time_hooks,))
                core.reset_state(
                    core.GameState(
                        clock,
                        characters,
                        Map(
                            {
                                identity.KEY: core.value(
                                    core.state(), None, identity.KEY
                                ),
                                time_hooks.TICKED: clock,
                                time_hooks.SETTLED_DAY: day,
                            }
                        ),
                    )
                )
                time_hooks.tick_one(npc)
                self.assertEqual(events_fired, [])
                for __ in range(3):
                    core.step()
                self.assertIn(("settle", npc), events_fired)
                self.assertIn(("new_day", midnight), events_fired)
                self.assertEqual(
                    core.state().data[time_hooks.SETTLED_DAY], day + 1
                )
                self.assertEqual(core.state().data[time_hooks.TICKED], midnight)
