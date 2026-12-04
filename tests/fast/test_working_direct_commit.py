"""
工作集直提交协议（direct_commit）与无操作/净零写入跳过测试
==========================================================
- direct_commit=True 搭配 working.apply_folded：单步每次写入仅调用一次 fold，套用期零重放。
- 无操作 fold 返回旧对象时短路，不重复冻结、不追加 ops、不递增 revision、不污染 pending。
- 单步净零写入（含小整数、非驻留大整数、Fraction 与同对象恢复）不发效果；类型变更与缺键写入照常发效果。
- apply_folded 校验旧值防过期提交，拒绝非法载荷与未知 op，并兼容旧 ops 重放与玩家选择携带重放。
- 离场角色与名册搬动及默认 direct_commit=False 键与旧规则语义完全保持。
"""

from collections.abc import Mapping
from fractions import Fraction
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state
from Script.Modules.gameplay_resolution import working
from tests.fast.kernel_toys import KernelTestCase, Toy, flag
from tests.fast.test_working import game


class _CountingFold:
    """记录调用次数的折叠函数，支持数值加减、同对象无操作与持久化 Map 局部更新"""

    def __init__(self) -> None:
        self.calls: list[tuple[core.JSON, str, core.JSON]] = []

    def num(self, old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
        """数值折叠：add 在增量非零时累加，increment 为 0 或 noop 时原样返回 old"""
        self.calls.append((old, op, operand))
        if op == "noop":
            return old
        if op == "add":
            delta = cast(int | Fraction, operand)
            if delta == 0:
                return old
            return cast(int | Fraction, old) + delta
        if op == "set":
            return operand
        raise ValueError(f"unsupported op {op}")

    def mapping(self, old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
        """持久化 Map 折叠：set 仅在键值变化时写入，noop 或同值原样返回 old"""
        self.calls.append((old, op, operand))
        if op == "noop":
            return old
        table = cast(Map[str, core.JSON], old)
        if op == "set":
            key, val = cast(tuple[str, core.JSON], operand)
            if key in table and table[key] is val:
                return old
            return kernel_state.map_set(table, key, val)
        if op == "restore":
            return operand
        raise ValueError(f"unsupported op {op}")


class DirectCommitTest(KernelTestCase):
    """working.register(direct_commit=True) 与 working.apply_folded 行为测试"""

    def setUp(self) -> None:
        """登记直提交数值键、直提交映射键、旧式 ops 键与普通 put 键并挂 spy 钩子"""
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.direct = self.toy.name("direct")
        self.bag = self.toy.name("bag")
        self.legacy = self.toy.name("legacy")
        self.direct_fold = _CountingFold()
        self.bag_fold = _CountingFold()
        self.legacy_fold = _CountingFold()
        working.register(self.plain, None)
        working.register(
            self.direct, 0, self.direct_fold.num, direct_commit=True
        )
        working.register(
            self.bag,
            kernel_state.EMPTY_DATA,
            self.bag_fold.mapping,
            direct_commit=True,
        )
        working.register(self.legacy, 0, self.legacy_fold.num)

        self.toy.rule("direct")(working.apply_folded)
        self.toy.rule("bag")(working.apply_folded)

        legacy = self.legacy

        @self.toy.rule("legacy")
        def apply_legacy(
            state: core.GameState, change: core.Change
        ) -> core.GameState:
            old = core.value(state, change.who, legacy)
            ops = cast(tuple[core.JSON, ...], change.operand)
            return core.with_value(
                state, change.who, legacy, working.fold_all(legacy, old, ops)
            )

        self.applied: list[core.Effects] = []
        self.spy = Toy()

        @self.spy.input_hook(core.apply_effects)
        def seen(effects: core.Effects) -> tuple[core.Effects]:
            self.applied.append(effects)
            return (effects,)

    def run_world(self, state: core.GameState) -> None:
        """载入 spy、working 与玩具插件并重置到 state"""
        core.load((self.spy.module, working, self.toy.module))
        core.reset_state(state)

    def test_direct_commit_folds_once_per_write_with_zero_replay(self) -> None:
        """直提交键每次写入只调用一次 fold，提交期发 commit 效果且零重放"""
        reads: list[core.JSON] = []

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            working.change(who, self.direct, "add", 2)
            reads.append(working.get(who, self.direct))
            working.change(who, self.direct, "add", 3)
            reads.append(working.get(who, self.direct))
            working.change(who, self.direct, "add", 5)
            working.change(who, self.bag, "set", ("a", 1))
            working.change(who, self.bag, "set", ("b", 2))
            working.change(None, self.bag, "set", ("g", 9))
            return (core.StateChange(who, "go", True, False),)

        self.run_world(game(0, {"1": 9}, {"1": {"go": True}}))
        core.step()
        self.assertEqual(reads, [2, 5])
        self.assertEqual(len(self.direct_fold.calls), 3)
        self.assertEqual(len(self.bag_fold.calls), 3)
        changes = [e for e in self.applied[-1] if isinstance(e, core.Change)]
        self.assertEqual(
            changes,
            [
                core.Change("1", self.direct, "commit", (None, 10)),
                core.Change(
                    "1",
                    self.bag,
                    "commit",
                    (None, Map({"a": 1, "b": 2})),
                ),
                core.Change(None, self.bag, "commit", (None, Map({"g": 9}))),
            ],
        )
        self.assertEqual(core.value(core.state(), "1", self.direct), 10)
        self.assertEqual(
            core.value(core.state(), "1", self.bag), Map({"a": 1, "b": 2})
        )
        self.assertEqual(
            core.value(core.state(), None, self.bag), Map({"g": 9})
        )

        with working.based_on(core.state()) as buf:
            working.change("1", self.direct, "add", 1)
            effects = buf.effects()
        self.assertEqual(
            effects, (core.Change("1", self.direct, "commit", (10, 11)),)
        )
        after = core.preview(core.state(), effects)
        self.assertEqual(core.value(after, "1", self.direct), 11)
        self.assertEqual(len(self.direct_fold.calls), 4)

    def test_noop_fold_short_circuits_without_freeze_ops_or_revision(
        self,
    ) -> None:
        """已存在键的 fold 原样返回当前值时在普通缓冲区短路，选择缓冲区保留操作以便重放"""
        base = game(
            0,
            {"1": 9},
            {
                "1": {
                    self.direct: 7,
                    self.legacy: 7,
                    self.bag: kernel_state.EMPTY_DATA,
                }
            },
        )
        with working.based_on(base) as buf:
            rev_before = working.revision(self.direct, self.legacy, self.bag)
            with mock.patch.object(
                working, "_frozen", wraps=working._frozen
            ) as freeze_spy:
                working.change("1", self.direct, "noop", None)
                working.change("1", self.direct, "add", 0)
                working.change("1", self.legacy, "noop", None)
                working.change("1", self.bag, "noop", None)
                self.assertEqual(freeze_spy.call_count, 0)
            self.assertEqual(
                working.revision(self.direct, self.legacy, self.bag),
                rev_before,
            )
            self.assertEqual(dict(working.pending_values(self.direct)), {})
            self.assertEqual(dict(working.pending_values(self.legacy)), {})
            self.assertEqual(dict(working.pending_values(self.bag)), {})
            self.assertEqual(buf.effects(), ())

        self.run_world(base)
        pick_buf = working.open_pick()
        working.change("1", self.direct, "noop", None)
        working.change("1", self.direct, "add", 0)
        self.assertEqual(
            working.close_pick(pick_buf),
            (
                {"who": "1", "key": self.direct, "op": "noop", "operand": None},
                {"who": "1", "key": self.direct, "op": "add", "operand": 0},
            ),
        )

    def test_net_zero_writes_emit_zero_effects_while_real_changes_emit(
        self,
    ) -> None:
        """小整数、非驻留大整数、Fraction 与同对象恢复的净零写入不发效果，缺键写入与类型变更照常发"""
        orig_map = kernel_state.frozen_data({"a": 1})
        large = int("100000")
        half = Fraction(1, 2)
        base = game(
            0,
            {"1": 9, "2": 9},
            {
                "1": {
                    self.direct: 0,
                    self.bag: orig_map,
                    self.plain: 1,
                },
                "2": {self.direct: large},
            },
        )
        base = core.with_value(base, None, self.direct, half)
        self.run_world(base)
        with working.based_on(base) as buf:
            working.change("1", self.direct, "add", 1)
            working.change("1", self.direct, "add", -1)
            working.change("2", self.direct, "add", 1)
            working.change("2", self.direct, "add", -1)
            working.change(None, self.direct, "add", Fraction(1, 2))
            working.change(None, self.direct, "add", Fraction(-1, 2))
            working.change("1", self.bag, "set", ("a", 2))
            working.change("1", self.bag, "restore", orig_map)
            working.put("1", self.plain, 2)
            working.put("1", self.plain, 1)
            self.assertEqual(buf.effects(), ())
        self.assertEqual(len(self.direct_fold.calls), 6)

        absent = game(0, {"1": 9})
        with working.based_on(absent) as buf:
            working.change("1", self.direct, "add", 1)
            working.change("1", self.direct, "add", -1)
            self.assertEqual(
                buf.effects(),
                (core.Change("1", self.direct, "commit", (None, 0)),),
            )

        with working.based_on(base) as buf:
            working.put("1", self.plain, True)
            self.assertEqual(
                buf.effects(),
                (core.StateChange("1", self.plain, 1, True),),
            )

    def test_apply_folded_rejects_stale_old_and_invalid_protocol(self) -> None:
        """旧值不符、同步冲突、非法载荷、未知 op 与无 fold 注册直提交均报 RuntimeError"""
        base = game(
            0, {"1": 9}, {"1": {self.direct: 10, self.bag: Map({"a": 1})}}
        )
        self.run_world(base)
        for bad in (
            core.Change("1", self.direct, "commit", (9, 12)),
            core.Change("1", self.direct, "commit", (None, 12)),
            core.Change("1", self.direct, "commit", (True, 12)),
            core.Change(
                "1", self.bag, "commit", (Map({"a": 2}), Map({"a": 3}))
            ),
            core.Change("1", self.direct, "commit", 12),
            core.Change("1", self.direct, "commit", (10,)),
            core.Change("1", self.direct, "unknown", (10, 12)),
        ):
            with self.assertRaises(RuntimeError):
                core.preview(base, (bad,))

        with working.based_on(base) as buf:
            working.change("1", self.direct, "add", 2)
            conflicting = buf.effects(
                (core.Change("1", self.direct, "ops", (("add", 1),)),)
            )
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.preview(base, conflicting)

        with self.assertRaisesRegex(RuntimeError, "has no fold"):
            working.register(self.toy.name("bad"), 0, direct_commit=True)

        with working.based_on(base) as buf:
            with self.assertRaisesRegex(RuntimeError, "has no fold"):
                working.change("1", self.plain, "add", 1)
            self.assertEqual(buf.effects(), ())

    def test_apply_folded_ops_fallback_and_pick_carry_replay(self) -> None:
        """apply_folded 兼容 ops 重放，玩家选择携带 ops 并于行动开始重放且套用期零重放"""
        carried_log: list[tuple[core.JSON, ...]] = []

        @self.toy.action("Act")
        def act(action: core.Action) -> core.Effects:
            data = cast(Mapping[str, Any], action.action_data)
            working.replay(data["effects"])
            return ()

        @self.toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            buf = working.open_pick()
            working.change(who, self.direct, "add", 2)
            working.change(who, self.direct, "noop", None)
            working.change(who, self.direct, "add", 3)
            self.assertEqual(working.get(who, self.direct), 15)
            carried = working.close_pick(buf)
            carried_log.append(carried)
            return core.Intercept(
                core.new_action(act, who, 3, {"effects": carried})
            )

        start = game(0, {"1": 0}, {"1": {self.direct: 10}})
        self.run_world(start)
        fallback = core.preview(
            start,
            (core.Change("1", self.direct, "ops", (("add", 4), ("add", 6))),),
        )
        self.assertEqual(core.value(fallback, "1", self.direct), 20)
        self.direct_fold.calls.clear()

        core.step()
        self.assertEqual(
            carried_log[0],
            (
                {"who": "1", "key": self.direct, "op": "add", "operand": 2},
                {"who": "1", "key": self.direct, "op": "noop", "operand": None},
                {"who": "1", "key": self.direct, "op": "add", "operand": 3},
            ),
        )
        self.assertEqual(core.value(core.state(), "1", self.direct), 15)
        self.assertEqual(
            [e for e in self.applied[-1] if isinstance(e, core.Change)],
            [core.Change("1", self.direct, "commit", (10, 15))],
        )
        self.assertEqual(len(self.direct_fold.calls), 6)

        updated = core.with_value(start, "1", self.direct, 100)
        self.direct_fold.calls.clear()
        with working.based_on(updated) as buf:
            working.replay(carried_log[0])
            effects = buf.effects()
        self.assertEqual(
            effects, (core.Change("1", self.direct, "commit", (100, 105)),)
        )
        after = core.preview(updated, effects)
        self.assertEqual(core.value(after, "1", self.direct), 105)
        self.assertEqual(len(self.direct_fold.calls), 3)

    def test_direct_commit_offstage_and_roster_moves(self) -> None:
        """离场角色的直提交键正常停放在 roster.offstage，并在进出花名册时完整搬动"""
        base = game(0, {"1": 9})
        self.run_world(base)
        with working.based_on(base) as buf:
            working.change("2", self.direct, "add", 6)
            working.change("2", self.bag, "set", ("k", 4))
            parked = core.preview(base, buf.effects())
        self.assertEqual(working.get("2", self.direct, parked), 6)
        self.assertEqual(working.get("2", self.bag, parked), Map({"k": 4}))

        with working.based_on(parked) as buf:
            working.add_character("2")
            joined = core.preview(parked, buf.effects())
        self.assertEqual(core.value(joined, "2", self.direct), 6)
        self.assertEqual(core.value(joined, "2", self.bag), Map({"k": 4}))

        with working.based_on(joined) as buf:
            working.change("2", self.direct, "add", 3)
            working.remove_character("2")
            left = core.preview(joined, buf.effects())
        self.assertNotIn("2", left.characters)
        self.assertEqual(working.get("2", self.direct, left), 9)

    def test_legacy_direct_commit_false_preserves_ops_replay(self) -> None:
        """默认 direct_commit=False 键仍发 ops 并在规则内重放，净零写入同样跳过"""

        @self.toy.event("Go", flag("go"))
        def go(who: str) -> core.Effects:
            working.change(who, self.legacy, "add", 2)
            working.change(who, self.legacy, "add", 3)
            return (core.StateChange(who, "go", True, False),)

        self.run_world(game(0, {"1": 9}, {"1": {"go": True}}))
        core.step()
        changes = [e for e in self.applied[-1] if isinstance(e, core.Change)]
        self.assertEqual(
            changes,
            [core.Change("1", self.legacy, "ops", (("add", 2), ("add", 3)))],
        )
        self.assertEqual(core.value(core.state(), "1", self.legacy), 5)
        self.assertEqual(len(self.legacy_fold.calls), 4)

        with working.based_on(core.state()) as buf:
            working.change("1", self.legacy, "add", 1)
            working.change("1", self.legacy, "add", -1)
            self.assertEqual(buf.effects(), ())
