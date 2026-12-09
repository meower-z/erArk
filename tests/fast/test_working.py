# -*- coding: UTF-8 -*-
"""
工作集（plugins.working_buffer）的测试，用玩具插件（tests/fast/kernel_toys.py）
====================================================================================
- 事件里写两次、中间读：读到自己的写入，这一步每个 (角色, 键) 只交给内核一个效果。
- 一开始没有的键 put 两次：只有一个 old 为 None 的 StateChange，内核接受。
- 只有处理函数经缓冲区的写入让触发函数变为不成立：写入在这一步套用，不报 EventStillTrue。
- 干员选行动时写入报错。结算出错的一步写下的东西不留到下一步。
- 选择里的写入（含 forget）随行动走，行动开始时生效。只写了 GameState 数据的玩家选择也定下 Edit。
- based_on 里读得到自己的写入，套用效果后的状态有它。
- 角色离开花名册再回来，数据还在。forget 丢掉 roster.offstage 里的一项。
"""

from collections.abc import Iterator, Mapping
from dataclasses import replace
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Kernel.state import same_map
from Script.Modules.gameplay_resolution import edits
from plugins import working_buffer as working
from Script.Modules.tk_ui import player_pick
from Script.Modules.domains import identity
from tests.fast import kernel_toys
from tests.fast.kernel_toys import KernelTestCase, Toy, flag


def _add(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    assert op == "add" and isinstance(old, int) and isinstance(operand, int)
    return old + operand


class _CountingOffstage(Mapping[str, core.JSON]):
    """记录整表遍历与键读取次数的离场映射"""

    def __init__(self, data: Mapping[str, Mapping[str, core.JSON]]) -> None:
        self._data: dict[str, Mapping[str, core.JSON]] = dict(data)
        self.iterations = 0
        self.lookups = 0
        self.len_calls = 0

    def __getitem__(self, key: str) -> core.JSON:
        self.lookups += 1
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        self.iterations += 1
        return iter(self._data)

    def __len__(self) -> int:
        self.len_calls += 1
        return len(self._data)


def game(
    clock: int,
    ends: Mapping[str, int],
    data: Mapping[str, Mapping[str, core.JSON]] | None = None,
) -> core.GameState:
    """
    构造玩具世界的 GameState，并在角色身份表里预置角色 1、2、3
    Keyword arguments:
    clock -- 时钟
    ends -- 角色键到其 Idle 结束分钟的映射
    data -- 角色键到其数据的映射
    Return arguments:
    core.GameState -- 新的 GameState
    """
    start = kernel_toys.game(clock, ends, data)
    record: core.JSON = {
        "name": "",
        "sex": 0,
        "talk_size": 0,
        "text_color": "",
        "birthday": (1, 1, 1),
        "adv": 0,
        "profession": 0,
        "race": 0,
        "token_text": "",
    }
    table: core.JSON = {who: record for who in ("1", "2", "3")}
    return core.with_value(start, None, identity.KEY, table)


class WorkingTest(KernelTestCase):
    """working 的读写与搬动"""

    def setUp(self) -> None:
        """为当前测试登记 plain（只能 put）与 count（由规则拥有）两个键，并挂载记录应用效果的 spy 钩子"""
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.count = self.toy.name("count")
        working.register(self.plain, None)
        working.register(self.count, 0, _add)
        count = self.count

        @self.toy.rule("count")
        def apply_count(
            game: core.GameState, change: core.Change
        ) -> core.GameState:
            old = core.value(game, change.who, count)
            ops = cast(tuple[core.JSON, ...], change.operand)
            new = working.fold_all(count, old, ops)
            return core.with_value(game, change.who, count, new)

        self.applied: list[core.Effects] = []
        self.spy = Toy()

        @self.spy.input_hook(core.apply_effects)
        def seen(effects: core.Effects) -> tuple[core.Effects]:
            self.applied.append(effects)
            return (effects,)

    def run_world(self, state: core.GameState) -> None:
        """
        载入 spy（最里层，看到 flush 之后的效果）、working 与玩具插件，从 state 开始
        Keyword arguments:
        state -- 起始 GameState
        """
        core.load((self.spy.module, working, self.toy.module))
        core.reset_state(state)

    def test_handler_reads_its_writes_and_applies_one_effect(self) -> None:
        """事件里 put 两次、change 两次，中间读到自己的写入。这一步每个键只有一个效果"""
        reads: list[core.JSON] = []

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            working.put(who, self.plain, 1)
            reads.append(working.get(who, self.plain))
            working.put(who, self.plain, 2)
            working.change(who, self.count, "add", 3)
            reads.append(working.get(who, self.count))
            working.change(who, self.count, "add", 4)
            return (core.StateChange(who, "go", True, False),)

        self.run_world(game(0, {"1": 9}, {"1": {"go": True}}))
        core.step()
        self.assertEqual(reads, [1, 3])
        mine = [
            e
            for e in self.applied[-1]
            if isinstance(e, core.StateChange | core.Change)
            and e.key in (self.plain, self.count)
        ]
        self.assertEqual(len(mine), 2)
        self.assertEqual(core.value(core.state(), "1", self.plain), 2)
        self.assertEqual(core.value(core.state(), "1", self.count), 7)

    def test_two_puts_on_an_absent_key(self) -> None:
        """一开始没有的键 put 两次：只有一个从 None 出发的 StateChange，内核接受"""

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            working.put(None, self.plain, {"a": 1})
            working.put(None, self.plain, {"a": 2})
            return (core.StateChange(who, "go", True, False),)

        self.run_world(game(0, {"1": 9}, {"1": {"go": True}}))
        core.step()
        mine = [
            e
            for e in self.applied[-1]
            if isinstance(e, core.StateChange) and e.key == self.plain
        ]
        self.assertEqual(
            mine, [core.StateChange(None, self.plain, None, Map({"a": 2}))]
        )
        self.assertEqual(
            core.value(core.state(), None, self.plain), Map({"a": 2})
        )

    def test_trigger_cleared_only_by_a_buffered_write(self) -> None:
        """触发函数读给它的状态。只有处理函数经缓冲区的写入让它变为不成立，这一步结算完不报 EventStillTrue"""
        count = self.count

        def due(state: core.GameState) -> str | None:
            return "1" if working.get("1", count, state) == 0 else None

        @self.toy.event("Fill", due)
        def fill(who: str) -> core.Effects:
            working.change(who, count, "add", 1)
            return ()

        self.run_world(game(0, {"1": 9}))
        core.step()
        self.assertEqual(core.value(core.state(), "1", count), 1)

    def test_write_in_an_npc_pick_raises(self) -> None:
        """干员选行动时写入报 RuntimeError，状态不变"""

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> tuple[str]:
            working.put(who, self.plain, 1)
            return (who,)

        self.run_world(game(0, {"1": 0}))
        before = core.state()
        with self.assertRaisesRegex(RuntimeError, "outside a step"):
            core.step()
        self.assertIs(core.state(), before)

    def test_failed_step_leaves_nothing(self) -> None:
        """事件写入后抛错，下一步不带上这些写入"""
        fail = [True]

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            if fail[0]:
                working.put(who, self.plain, "stale")
                raise ValueError("broken")
            working.change(who, self.count, "add", 1)
            return (core.StateChange(who, "go", True, False),)

        self.run_world(game(0, {"1": 9}, {"1": {"go": True}}))
        with self.assertRaises(ValueError):
            core.step()
        fail[0] = False
        core.step()
        self.assertIsNone(core.value(core.state(), "1", self.plain))
        self.assertEqual(core.value(core.state(), "1", self.count), 1)

    def test_pick_writes_ride_the_action(self) -> None:
        """选择里的写入关闭时交回，行动开始时 replay，套用后生效。整值替换的旧值不符时 replay 报错"""
        carried: list[tuple[core.JSON, ...]] = []

        @self.toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            data = cast(Mapping[str, Any], act.action_data)
            working.replay(data["effects"])
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            buffer = working.open_pick()
            working.put(who, self.plain, 5)
            working.change(who, self.count, "add", 2)
            self_read = working.get(who, self.plain)
            effects = working.close_pick(buffer)
            carried.append(effects)
            assert self_read == 5
            data = {"effects": effects}
            return core.Intercept(core.new_action(work, who, 3, data))

        self.run_world(game(0, {"1": 0}))
        core.step()
        self.assertEqual(core.value(core.state(), "1", self.plain), 5)
        self.assertEqual(core.value(core.state(), "1", self.count), 2)
        stale = core.with_value(core.state(), "1", self.plain, 6)
        with (
            working.based_on(stale),
            self.assertRaisesRegex(RuntimeError, "does not follow"),
        ):
            working.replay(carried[0])

    def test_forget_in_a_pick_rides_the_action(self) -> None:
        """选择里 forget 的角色随交回的写入走，行动开始时 replay，roster.offstage 里这个角色的一项随之丢掉"""

        @self.toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            working.replay(cast(Mapping[str, Any], act.action_data)["effects"])
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            buffer = working.open_pick()
            working.forget(3)
            data = {"effects": working.close_pick(buffer)}
            return core.Intercept(core.new_action(work, who, 3, data))

        start = game(0, {"1": 0})
        with working.based_on(start) as buffer:
            working.put("3", self.plain, "parked")
            effects = buffer.effects()
        self.run_world(core.preview(start, effects))
        core.step()
        offstage = core.value(core.state(), None, working.OFFSTAGE)
        self.assertEqual(dict(cast(Mapping[str, Any], offstage)), {})

    def test_pick_with_only_effects_commits_an_edit(self) -> None:
        """玩家选择里只写了 GameState 数据：选择块结束时定下一个带这些写入、没有打断的 Edit"""
        self.run_world(game(0, {"0": 9}))
        with (
            self.assertRaises(player_pick.Chosen) as chosen,
            player_pick.picking(),
            player_pick.drafting("test"),
        ):
            working.put(None, self.plain, 1)
        act = chosen.exception.action
        self.assertEqual(act.action_id, edits.EDIT)
        data = cast(Mapping[str, Any], act.action_data)
        self.assertEqual(data["interrupts"], ())
        self.assertEqual(
            data["effects"],
            ({"who": None, "key": self.plain, "old": None, "new": 1},),
        )

    def test_based_on_reads_its_writes(self) -> None:
        """based_on 里读到自己的写入。effects() 套用后的状态有它，不在花名册里的角色的写入在 roster.offstage 里"""
        start = game(0, {"1": 9})
        with working.based_on(start) as buffer:
            working.change("1", self.count, "add", 2)
            working.put("2", self.plain, "parked")
            self.assertEqual(working.get("1", self.count), 2)
            self.assertEqual(working.get("2", self.plain), "parked")
            effects = buffer.effects()
        self.run_world(start)
        after = core.preview(start, effects)
        self.assertEqual(core.value(after, "1", self.count), 2)
        self.assertEqual(working.get("2", self.plain, after), "parked")

    def test_data_follows_the_roster(self) -> None:
        """角色 2 离开花名册，数据进 roster.offstage，回来时数据跟着回来。forget 丢掉角色 3 停放的数据"""

        @self.toy.event("Leave", flag("leave"))
        def leave(who: str) -> core.Effects:
            return (
                core.StateChange(who, "leave", True, False),
                core.RemoveCharacter(who),
            )

        @self.toy.event("Back", lambda g: "2" if g.data.get("back") else None)
        def back(who: str) -> core.Effects:
            working.forget(3)
            return (
                core.StateChange(None, "back", True, False),
                core.AddCharacter(who),
            )

        start = game(0, {"1": 9, "2": 9}, {"2": {"leave": True}})
        with working.based_on(start) as buffer:
            working.put("2", self.plain, "kept")
            working.put("3", self.plain, "parked")
            effects = buffer.effects()
        self.run_world(core.preview(start, effects))
        core.step()
        self.assertNotIn("2", core.state().characters)
        self.assertEqual(working.get("2", self.plain, core.state()), "kept")
        core.reset_state(core.with_value(core.state(), None, "back", True))
        core.step()
        self.assertEqual(core.value(core.state(), "2", self.plain), "kept")
        offstage = core.value(core.state(), None, working.OFFSTAGE)
        self.assertEqual(dict(cast(Mapping[str, Any], offstage)), {})

    def test_untouched_offstage_skips_copy_and_comparison(self) -> None:
        """未改离场、无进出名册且无遗忘时，effects() 不遍历也不复制离场表"""
        offstage = _CountingOffstage(
            {"2": {self.plain: "parked"}, "3": {self.plain: "other"}}
        )
        start = game(0, {"1": 9}, {"1": {"go": True}})
        state = replace(
            start, data=Map(start.data.items()).set(working.OFFSTAGE, offstage)
        )
        given = (core.StateChange("1", "go", True, False),)
        with working.based_on(state) as buffer:
            self.assertEqual(buffer.effects(), ())
            self.assertEqual(buffer.effects(given), given)
            working.put("1", self.plain, 2)
            working.change("1", self.count, "add", 3)
            working.put(None, self.plain, "g")
            effects = buffer.effects(given)
        self.assertEqual(
            (offstage.iterations, offstage.lookups, offstage.len_calls),
            (0, 0, 0),
        )
        self.assertEqual(
            effects,
            (
                *given,
                core.StateChange("1", self.plain, None, 2),
                core.Change("1", self.count, "ops", (("add", 3),)),
                core.StateChange(None, self.plain, None, "g"),
            ),
        )

    def test_untouched_step_keeps_offstage_mapping(self) -> None:
        """单步结算未触碰离场表时，不发出离场变更并原样保留离场映射对象"""

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            working.put(who, self.plain, 2)
            working.change(who, self.count, "add", 3)
            working.put(None, self.plain, "g")
            return (core.StateChange(who, "go", True, False),)

        start = game(0, {"1": 9}, {"1": {"go": True}})
        with working.based_on(start) as buffer:
            working.put("2", self.plain, "parked")
            working.put("3", self.plain, "other")
            seed = buffer.effects()
        self.run_world(core.preview(start, seed))
        before_offstage = core.value(core.state(), None, working.OFFSTAGE)
        core.step()
        offstage_effects = [
            e
            for e in self.applied[-1]
            if isinstance(e, core.StateChange) and e.key == working.OFFSTAGE
        ]
        self.assertEqual(offstage_effects, [])
        self.assertTrue(
            same_map(
                core.value(core.state(), None, working.OFFSTAGE),
                before_offstage,
            )
        )
        self.assertEqual(core.value(core.state(), "1", self.plain), 2)
        self.assertEqual(core.value(core.state(), "1", self.count), 3)
        self.assertEqual(core.value(core.state(), None, self.plain), "g")
        self.assertEqual(working.get("2", self.plain, core.state()), "parked")
        self.assertEqual(working.get("3", self.plain, core.state()), "other")

    def test_touched_offstage_paths_emit_only_real_changes(self) -> None:
        """改离场、遗忘或进出名册时走完整离场比对，离场未变时不发离场变更"""
        base = game(0, {"1": 9}, {"1": {self.plain: "active"}})
        with working.based_on(base) as seed_buf:
            working.put("2", self.plain, "parked")
            working.put("3", self.plain, "other")
            seeded = core.preview(base, seed_buf.effects())
        raw_offstage = core.value(seeded, None, working.OFFSTAGE)

        with working.based_on(seeded) as buf:
            working.put("3", self.plain, "other")
            self.assertEqual(buf.effects(), ())

        with working.based_on(seeded) as buf:
            working.put("1", self.plain, "edited")
            working.put("3", self.plain, "updated")
            effects = buf.effects()
        self.assertEqual(
            effects,
            (
                core.StateChange("1", self.plain, "active", "edited"),
                core.StateChange(
                    None,
                    working.OFFSTAGE,
                    raw_offstage,
                    Map(
                        {
                            "2": Map({self.plain: "parked"}),
                            "3": Map({self.plain: "updated"}),
                        }
                    ),
                ),
            ),
        )

        with working.based_on(seeded) as buf:
            working.forget(99)
            self.assertEqual(buf.effects(), ())

        with working.based_on(seeded) as buf:
            working.forget(3)
            effects = buf.effects()
        self.assertEqual(
            effects,
            (
                core.StateChange(
                    None,
                    working.OFFSTAGE,
                    raw_offstage,
                    Map({"2": Map({self.plain: "parked"})}),
                ),
            ),
        )

        with working.based_on(seeded) as buf:
            no_park = (core.AddCharacter("4"), core.RemoveCharacter("99"))
            self.assertEqual(buf.effects(no_park), no_park)
            effects = buf.effects(
                (core.AddCharacter("2"), core.RemoveCharacter("1"))
            )
        self.assertEqual(
            effects,
            (
                core.AddCharacter("2", Map({self.plain: "parked"})),
                core.RemoveCharacter("1"),
                core.StateChange(
                    None,
                    working.OFFSTAGE,
                    raw_offstage,
                    Map(
                        {
                            "3": Map({self.plain: "other"}),
                            "1": Map({self.plain: "active"}),
                        }
                    ),
                ),
            ),
        )
