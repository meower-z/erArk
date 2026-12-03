"""
工作集快速读取路径、延迟表查找与结构相等回归测试
================================================
覆盖工作集直读（在编、全局、离场、暂存覆盖与重置）、事件触发器读追踪集成、
abilities.Table.get 与 identity.Table.get 直查、working_values.same 语义，
以及 flags、identity、activity 领域读取封装的行为等价性。
"""

from collections.abc import Iterator, Mapping
from enum import IntEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Modules.domains import abilities, activity, flags, identity
from Script.Modules.gameplay_resolution import working, working_values
from tests import kernel_data
from tests.fast import kernel_toys
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy


class _SlotCode(IntEnum):
    ONE = 1
    TWO = 2


class _CustomMapping(Mapping[str, object]):
    """用于验证 working_values.same 自定义 Mapping 回退路径的只读映射"""

    def __init__(self, items: Mapping[str, object]) -> None:
        self._items = dict(items)

    def __getitem__(self, key: str) -> object:
        return self._items[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


def _add_int(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    assert op == "add" and isinstance(old, int) and isinstance(operand, int)
    return old + operand


class WorkingReadThroughAndTriggerTrackingTest(KernelTestCase):
    """验证 working.get 直读路径在暂存覆盖、离场与触发器读追踪下的等价性"""

    def setUp(self) -> None:
        """登记 plain 与 count 两个测试键并准备玩具插件"""
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.other = self.toy.name("other")
        self.count = self.toy.name("count")
        working.register(self.plain, "default_plain")
        working.register(self.other, "default_other")
        working.register(self.count, 0, _add_int)

    def test_staged_override_offstage_and_explicit_game_equivalence(
        self,
    ) -> None:
        """
        暂存写入覆盖在编、全局与离场值（含写入 None 回退默认值），
        未改键仍穿透读取，显式传入 game 读取原快照，reset 后恢复读取新状态
        """
        start = kernel_toys.game(
            0,
            {"1": 10},
            {"1": {self.plain: "stored_1", self.other: "other_1"}},
        )
        start = core.with_value(start, None, self.plain, "stored_global")
        start = core.with_value(
            start,
            None,
            working.OFFSTAGE,
            Map({"9": Map({self.plain: "stored_offstage"})}),
        )
        core.load((working, self.toy.module))
        core.reset_state(start)

        self.assertEqual(working.get("1", self.plain), "stored_1")
        self.assertEqual(working.get("1", self.other), "other_1")
        self.assertEqual(working.get(None, self.plain), "stored_global")
        self.assertEqual(working.get("9", self.plain), "stored_offstage")
        self.assertEqual(working.get("9", self.other), "default_other")
        self.assertEqual(working.get("99", self.plain), "default_plain")

        with working.based_on(start):
            working.put("1", self.plain, None)
            working.put(None, self.plain, "staged_global")
            working.put("9", self.plain, "staged_offstage")
            working.change("1", self.count, "add", 5)

            self.assertEqual(working.get("1", self.plain), "default_plain")
            self.assertEqual(working.get("1", self.other), "other_1")
            self.assertEqual(working.get(None, self.plain), "staged_global")
            self.assertEqual(working.get("9", self.plain), "staged_offstage")
            self.assertEqual(working.get("1", self.count), 5)

            self.assertEqual(working.get("1", self.plain, start), "stored_1")
            self.assertEqual(
                working.get(None, self.plain, start), "stored_global"
            )
            self.assertEqual(
                working.get("9", self.plain, start), "stored_offstage"
            )

        updated = core.with_value(start, "1", self.plain, "after_reset")
        core.reset_state(updated)
        self.assertEqual(working.get("1", self.plain), "after_reset")

    def test_trigger_read_tracking_through_working_get_implicit_and_explicit(
        self,
    ) -> None:
        """
        事件触发器经 working.get（无论是否显式传 game）读取在编、全局与离场键时，
        读追踪精准记录依赖，无关改动不重算，目标键改动立即唤醒触发器
        """
        checks = {"active": 0, "global": 0, "offstage": 0}
        fired: list[tuple[str, str]] = []
        plain = self.plain
        other = self.other

        def check_active(_game: core.GameState) -> str | None:
            checks["active"] += 1
            return "1" if working.get("1", plain) == "go" else None

        def check_global(_game: core.GameState) -> str | None:
            checks["global"] += 1
            return "1" if working.get(None, plain) == "go" else None

        def check_offstage(_game: core.GameState) -> str | None:
            checks["offstage"] += 1
            return "1" if working.get("9", plain) == "go" else None

        @self.toy.event("ActiveGo", check_active)
        def on_active(who: str) -> core.Effects:
            fired.append(("active", who))
            working.put("1", plain, "done")
            return ()

        @self.toy.event("GlobalGo", check_global)
        def on_global(who: str) -> core.Effects:
            fired.append(("global", who))
            working.put(None, plain, "done")
            return ()

        @self.toy.event("OffstageGo", check_offstage)
        def on_offstage(who: str) -> core.Effects:
            fired.append(("offstage", who))
            working.put("9", plain, "done")
            return ()

        @self.toy.action("Bump")
        def bump(act: core.Action) -> core.Effects:
            mode = act.action_data
            if mode == "noise":
                working.put("1", other, "noisy")
            elif mode == "active":
                working.put("1", plain, "go")
            elif mode == "global":
                working.put(None, plain, "go")
            elif mode == "offstage":
                working.put("9", plain, "go")
            return ()

        plan = iter(("noise", "active", "global", "offstage"))

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            mode = next(plan, "noise")
            return core.Intercept(core.new_action(bump, who, 1, mode))

        start = kernel_toys.game(0, {"1": 0})
        core.load((working, self.toy.module))
        core.reset_state(start)

        core.step()
        self.assertEqual(fired, [])
        baseline_checks = dict(checks)

        core.step()
        self.assertEqual(checks, baseline_checks)

        core.step()
        core.step()
        self.assertEqual(fired, [("active", "1")])

        core.step()
        core.step()
        core.step()
        self.assertEqual(fired, [("active", "1"), ("global", "1")])

        core.step()
        core.step()
        core.step()
        self.assertEqual(
            fired, [("active", "1"), ("global", "1"), ("offstage", "1")]
        )


class WorkingValuesSameTest(FastTestCase):
    """验证 working_values.same 的具体类型快路径与自定义映射回退语义"""

    def test_same_distinguishes_atoms_order_maps_sequences_and_custom_mappings(
        self,
    ) -> None:
        """标量类型严格区分、普通映射看键序、Map 无序比对、序列元组列表等价且自定义 Mapping 走回退"""
        self.assertTrue(working_values.same(1, 1))
        self.assertFalse(working_values.same(1, True))
        self.assertFalse(working_values.same(0, False))
        self.assertFalse(working_values.same(1, 1.0))
        self.assertFalse(working_values.same(1, Fraction(1, 1)))
        self.assertTrue(working_values.same(Fraction(2, 4), Fraction(1, 2)))

        self.assertTrue(
            working_values.same(
                {"a": 1, "b": 2}, MappingProxyType({"a": 1, "b": 2})
            )
        )
        self.assertFalse(
            working_values.same({"a": 1, "b": 2}, {"b": 2, "a": 1})
        )
        self.assertTrue(
            working_values.same(
                Map({"a": 1, "b": (2, 3)}),
                {"b": [2, 3], "a": 1},
            )
        )
        self.assertFalse(
            working_values.same(
                Map({"a": 1, "b": (2, 3)}),
                {"b": [2, True], "a": 1},
            )
        )
        self.assertTrue(
            working_values.same((1, [2, {"x": 3}]), [1, (2, {"x": 3})])
        )
        self.assertFalse(working_values.same((1, 2), [1, 2, 3]))

        custom_ab = _CustomMapping({"a": 1, "b": [2, 3]})
        custom_ba = _CustomMapping({"b": (2, 3), "a": 1})
        self.assertTrue(working_values.same(custom_ab, {"a": 1, "b": (2, 3)}))
        self.assertFalse(working_values.same(custom_ab, custom_ba))
        self.assertTrue(
            working_values.same(custom_ab, Map({"b": (2, 3), "a": 1}))
        )


class DomainWrappersFastReadTest(FastTestCase):
    """验证 abilities.Table.get、flags、identity、activity 封装的直接读取与边界行为"""

    def setUp(self) -> None:
        """初始化博士与两名测试角色（含超出预缓存阈值的大编号角色）"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(7, "干员七")
        self.world.chara(2048, "大编号干员")

    def test_abilities_table_get_direct_lookup_and_edge_keys(self) -> None:
        """
        abilities.Table.get 直接查底层映射而不触发 __getitem__ 异常分派，
        正确处理命中、缺键、大编号、IntEnum、非整数、布尔键与暂存写入
        """
        with kernel_data.writing():
            abilities.talent(7).replace({1: 10, 2: 0, 2048: 9})
            abilities.talent(2048).replace({5: 3})
        snap = core.state()
        table = abilities.talent(7)
        with mock.patch.object(
            abilities.Table,
            "__getitem__",
            side_effect=AssertionError("get must not dispatch via __getitem__"),
        ):
            self.assertEqual(table.get(1), 10)
            self.assertEqual(table.get(2, 99), 0)
            self.assertEqual(table.get(2048, -1), 9)
            self.assertEqual(table.get(_SlotCode.ONE, -1), 10)
            self.assertIsNone(table.get(999))
            self.assertEqual(table.get(999, -1), -1)
            bad_key: Any = "1"
            self.assertEqual(table.get(bad_key, -1), -1)
            self.assertEqual(table.get(True, -1), -1)
            self.assertEqual(table.get(False, -1), -1)
            self.assertEqual(abilities.talent(2048).get(5, 0), 3)

        with working.based_on(snap):
            table[999] = 42
            self.assertEqual(table.get(999, 0), 42)
            self.assertEqual(abilities.talent(7, snap).get(999, 0), 0)

    def test_flags_identity_and_activity_fast_reads_match_staged_and_snapshot(
        self,
    ) -> None:
        """flags、identity（含 Table.get 与缓存刷新）及 activity 读取在暂存与快照间保持严格一致"""
        with kernel_data.writing():
            flags.set(7, sleep=True, shower=2)
            flags.set(2048, rest=True)
            activity.set_behavior(
                7, behavior_id="rest", duration=45, move_target=["A", "B"]
            )
            activity.set_target(7, 2048)
            activity.set_position(7, ["1", "2"])
            activity.set_second_behavior(7, "sec_x", 3)
        snap = core.state()

        self.assertTrue(flags.get(7, "sleep"))
        self.assertEqual(flags.get(7, "shower"), 2)
        self.assertFalse(flags.get(7, "tired"))
        self.assertTrue(flags.get(2048, "rest"))
        self.assertEqual(flags.get(7, "shower", snap), 2)

        id_table = identity.table()
        self.assertEqual(id_table.get(7), identity.of(7))
        self.assertEqual(id_table.get(2048), identity.of(2048))
        self.assertIsNone(id_table.get(9999))
        bad_id: Any = "7"
        self.assertEqual(id_table.get(bad_id, None), None)
        self.assertIsNone(id_table.get(True))

        beh = activity.behavior(7)
        self.assertEqual(beh.behavior_id, "rest")
        self.assertEqual(beh.duration, 45)
        self.assertEqual(beh.move_target, ["A", "B"])
        self.assertIsNot(beh.move_target, beh.move_target)
        self.assertEqual(activity.target(7), 2048)
        self.assertEqual(activity.position_tuple(7), ("1", "2"))
        self.assertEqual(activity.position(7), ["1", "2"])
        self.assertEqual(activity.second_behavior(7, "sec_x"), 3)
        self.assertEqual(activity.second_behavior(7, "missing"), 0)

        with activity.target_as(7, 0):
            self.assertEqual(activity.target(7), 0)
            self.assertEqual(activity.target(7, snap), 0)
        self.assertEqual(activity.target(7), 2048)

        with working.based_on(snap):
            identity.update(7, name="改名干员")
            flags.set(7, sleep=False, tired=True)
            self.assertEqual(identity.of(7).name, "改名干员")
            self.assertEqual(identity.of(7, snap).name, "干员七")
            self.assertFalse(flags.get(7, "sleep"))
            self.assertTrue(flags.get(7, "tired"))
            self.assertTrue(flags.get(7, "sleep", snap))
