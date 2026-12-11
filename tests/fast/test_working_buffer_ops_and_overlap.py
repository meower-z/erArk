"""
工作集选择保序重放、同槽位冲突不丢弃与离场/空操作边界回归测试
================================================================
- 玩家选择期间被上限夹住的规则操作随定下行动携带，在开始门扣减后重放仍恢复到上限。
- 正常退出草稿面板时，仅含无变化规则操作、同值或改回基线的 put 以及相互抵消的进出名册不产生 0 分钟 Edit，真实写入照常产生。
- given 已改写同一 (角色, 键) 槽位时，put、direct_commit=True 与 direct_commit=False（含仅操作恒等折叠）均不跳过；无关槽位仍跳过。
- 仅记录操作的恒等折叠与同值缺键 put 不泄漏到 pending_values，也不触发离场停放；离场值真实改为 None 仍正常停放；可空折叠与 fold_all 语义一致。
- 非选择缓冲区里缺键规则项的无操作写入保持 #915 不变式：产出空效果、零 revision 递增且读值等于默认值。
"""

from collections.abc import Mapping
from fractions import Fraction
from typing import cast
from unittest import mock

from immutables import Map

from Script.Core import num
from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import activity, economy, needs
from Script.Modules.gameplay_resolution import edits
from plugins import working_buffer as working
from Script.Modules.tk_ui import player_pick
from tests.fast.base import FastTestCase


def _fold_clamped(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """
    支持累加、带上限累加、可空赋值与恒等空操作的折叠函数
    Keyword arguments:
    old -- 当前值
    op -- 操作名（add、add_max、set 或 noop）
    operand -- 操作数
    Return arguments:
    core.JSON -- 折叠后的新值，无变化时原样返回 old
    """
    if op == "noop":
        return old
    if op == "set":
        if type(old) is type(operand) and old == operand:
            return old
        return operand
    if op == "add":
        delta = cast(int, operand)
        if delta == 0:
            return old
        return cast(int, old) + delta
    if op == "add_max":
        delta, cap = cast(tuple[int, int], operand)
        cur = cast(int, old)
        nxt = min(cur + delta, cap)
        if nxt == cur:
            return old
        return nxt
    raise ValueError(f"unsupported op {op}")


class WorkingBufferOpsAndOverlapTest(FastTestCase):
    """工作集 #916/#917/#915 边界与玩家草稿行为回归测试"""

    def setUp(self) -> None:
        """初始化博士与 1、2 号在编干员"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        self.world.chara(2, "凯尔希")
        with working.based_on(core.state()) as seed:
            working.add_character("0")
            core.reset_state(core.preview(core.state(), seed.effects()))

    def test_pick_clamped_noop_op_replays_after_deduction(self) -> None:
        """选择期被上限夹住的 needs.add 仍随定下行动携带，在前置扣减后重放恢复到 10"""
        with working.based_on(core.state()) as seed:
            needs.set(0, sanity=num.from_int(10))
            core.reset_state(core.preview(core.state(), seed.effects()))

        with player_pick.picking():
            with self.assertRaises(player_pick.Chosen) as raised:
                with player_pick.drafting("panel 1"):
                    needs.add(
                        0,
                        "sanity",
                        num.from_int(5),
                        max=num.from_int(10),
                    )
                    player_pick.choose("wait", 5)

        data = cast(
            Mapping[str, core.JSON], raised.exception.action.action_data
        )
        carried = cast(tuple[core.JSON, ...], data.get("effects", ()))
        self.assertEqual(
            carried,
            (
                {
                    "who": "0",
                    "key": needs.KEY,
                    "op": "add",
                    "operand": {
                        "stat": "sanity",
                        "by": num.from_int(5),
                        "max": num.from_int(10),
                    },
                },
            ),
        )

        with working.based_on(core.state()) as pre_gate:
            needs.add(0, "sanity", num.from_int(-3))
            deducted = core.preview(core.state(), pre_gate.effects())
        self.assertEqual(needs.of(0, deducted)["sanity"], num.from_int(7))

        with working.based_on(deducted) as replay_buf:
            working.replay(carried)
            after = core.preview(deducted, replay_buf.effects())
        self.assertEqual(needs.of(0, after)["sanity"], num.from_int(10))

    def test_drafting_normal_exit_filters_noop_ops_and_cancelling_roster(
        self,
    ) -> None:
        """正常退出草稿时无变化操作、同值或回基线 put 与抵消名册不发 Edit，真实写入仍发 Edit"""
        plain_key = "test.overlap.draft_plain"
        with mock.patch.dict(working._keys):
            working.register(plain_key, None)
            with working.based_on(core.state()) as seed:
                needs.set(0, sanity=num.from_int(10))
                activity.set_target(0, 1)
                core.reset_state(core.preview(core.state(), seed.effects()))

            with player_pick.picking():
                with player_pick.drafting("panel 1"):
                    needs.add(
                        0,
                        "sanity",
                        num.from_int(5),
                        max=num.from_int(10),
                    )

                with player_pick.drafting("panel 2"):
                    needs.add(
                        0,
                        "sanity",
                        num.from_int(5),
                        max=num.from_int(10),
                    )
                    working.add_character("99")
                    working.remove_character("99")

                with player_pick.drafting("panel 3 noop put"):
                    working.put("0", plain_key, None)
                    activity.set_target(0, 1)

                with player_pick.drafting("panel 3 revert put"):
                    working.put("0", plain_key, "tmp")
                    working.put("0", plain_key, None)
                    activity.set_target(0, 2)
                    activity.set_target(0, 1)

                with self.assertRaises(player_pick.Chosen) as put_raised:
                    with player_pick.drafting("panel 3 changed"):
                        working.put("0", plain_key, "changed")
                self.assertEqual(
                    put_raised.exception.action.action_id, edits.EDIT
                )

                with self.assertRaises(player_pick.Chosen) as write_raised:
                    with player_pick.drafting("panel 4"):
                        needs.add(0, "sanity", num.from_int(-1))
                self.assertEqual(
                    write_raised.exception.action.action_id, edits.EDIT
                )

    def test_given_same_slot_overlap_preserves_net_zero_and_op_only_effects(
        self,
    ) -> None:
        """同槽位 given 阻止净零与仅操作条目被跳过，无关槽位 given 仍照常跳过"""
        plain_key = "test.overlap.plain"
        direct_key = "test.overlap.direct"
        ops_key = "test.overlap.ops"
        with mock.patch.dict(working._keys):
            working.register(plain_key, 0)
            working.register(direct_key, 0, _fold_clamped, direct_commit=True)
            working.register(ops_key, 0, _fold_clamped)

            base = core.state()
            for who in ("1", "2"):
                base = core.with_value(base, who, plain_key, 10)
                base = core.with_value(base, who, direct_key, 10)
                base = core.with_value(base, who, ops_key, 10)

            with working.based_on(base) as buf:
                working.put("1", plain_key, 20)
                working.put("1", plain_key, 10)
                same_given = (core.StateChange("1", plain_key, 10, 99),)
                other_given = (core.StateChange("2", plain_key, 10, 99),)
                self.assertEqual(
                    buf.effects(same_given),
                    (*same_given, core.StateChange("1", plain_key, 10, 10)),
                )
                self.assertEqual(buf.effects(other_given), other_given)

            with working.based_on(base) as buf:
                working.change("1", direct_key, "add", 5)
                working.change("1", direct_key, "add", -5)
                same_given_c = (
                    core.Change("1", direct_key, "ops", (("add", -3),)),
                )
                other_given_c = (
                    core.Change("2", direct_key, "ops", (("add", -3),)),
                )
                self.assertEqual(
                    buf.effects(same_given_c),
                    (
                        *same_given_c,
                        core.Change("1", direct_key, "commit", (10, 10)),
                    ),
                )
                self.assertEqual(buf.effects(other_given_c), other_given_c)

            with working.based_on(base) as buf:
                working.change("1", ops_key, "add_max", (5, 10))
                same_given_o = (
                    core.Change("1", ops_key, "ops", (("add", -3),)),
                )
                other_given_o = (
                    core.Change("2", ops_key, "ops", (("add", -3),)),
                )
                emitted = buf.effects(same_given_o)
                self.assertEqual(
                    emitted,
                    (
                        *same_given_o,
                        core.Change(
                            "1", ops_key, "ops", (("add_max", (5, 10)),)
                        ),
                    ),
                )
                last_change = cast(core.Change, emitted[-1])
                self.assertEqual(
                    working.fold_all(
                        ops_key,
                        7,
                        cast(tuple[core.JSON, ...], last_change.operand),
                    ),
                    10,
                )
                self.assertEqual(buf.effects(other_given_o), other_given_o)

            with working.based_on(base) as buf:
                working.change("1", ops_key, "add", 4)
                working.change("1", ops_key, "add", -4)
                same_given_o2 = (core.StateChange("1", ops_key, 10, 7),)
                other_given_o2 = (core.StateChange("2", ops_key, 10, 7),)
                self.assertEqual(
                    buf.effects(same_given_o2),
                    (
                        *same_given_o2,
                        core.Change(
                            "1", ops_key, "ops", (("add", 4), ("add", -4))
                        ),
                    ),
                )
                self.assertEqual(buf.effects(other_given_o2), other_given_o2)

    def test_op_only_isolation_offstage_parking_and_nullable_fold(
        self,
    ) -> None:
        """恒等折叠与同值缺键 put 不泄漏 pending_values 与离场停放，离场真实改写 None 仍停放且可空折叠与 fold_all 一致"""
        plain_key = "test.overlap.offstage_plain"
        non_none_plain = "test.overlap.offstage_non_none"
        ops_key = "test.overlap.nullable_ops"
        with mock.patch.dict(working._keys):
            working.register(plain_key, None)
            working.register(non_none_plain, "init")
            working.register(ops_key, 0, _fold_clamped)

            base = core.with_value(core.state(), "1", ops_key, 10)
            base = core.with_value(base, "2", ops_key, 10)

            with working.based_on(base) as buf:
                working.change("1", ops_key, "add", 2)
                working.change("2", ops_key, "add", 0)
                self.assertEqual(
                    dict(working.pending_values(ops_key)), {"1": 12}
                )

            with working.based_on(base) as buf:
                working.change("99", ops_key, "add", 0)
                working.put("99", plain_key, None)
                self.assertEqual(buf.effects(), ())

            with working.based_on(base) as buf:
                working.put("99", non_none_plain, None)
                effects = buf.effects()
            self.assertEqual(len(effects), 1)
            self.assertIsInstance(effects[0], core.StateChange)
            after_off = core.preview(base, effects)
            offstage = cast(
                Mapping[str, Mapping[str, core.JSON]],
                core.value(after_off, None, working.OFFSTAGE),
            )
            self.assertEqual(offstage["99"], Map({non_none_plain: None}))

            with working.based_on(base) as buf:
                working.change("1", ops_key, "set", None)
                working.change("1", ops_key, "add", 0)
                self.assertIsNone(buf.read("1", ops_key))
                self.assertEqual(working.get("1", ops_key), 0)
                self.assertEqual(
                    buf.effects(),
                    (
                        core.Change(
                            "1", ops_key, "ops", (("set", None), ("add", 0))
                        ),
                    ),
                )
            self.assertIsNone(
                working.fold_all(ops_key, 10, (("set", None), ("add", 0)))
            )

    def test_absent_rule_key_noop_preserves_915_invariant(self) -> None:
        """非选择缓冲区中缺键规则项的无操作写入不发效果、不递增 revision 且读值等于默认值"""
        chars = Map(
            {
                "1": core.Character(
                    core.Action("1", core.idle.name, None, 0, 100),
                    core.EMPTY_DATA,
                )
            }
        )
        base = core.GameState(0, chars, core.EMPTY_DATA)
        self.assertIsNone(core.value(base, None, economy.INCOME))
        self.assertIsNone(core.value(base, "1", needs.KEY))

        with working.based_on(base) as buf:
            rev_before = working.revision(economy.INCOME, needs.KEY)
            economy.set_income(0)
            needs.add(1, "tired", num.from_int(0))
            self.assertEqual(
                working.revision(economy.INCOME, needs.KEY), rev_before
            )
            self.assertEqual(buf.effects(), ())
            self.assertEqual(economy.income(), 0)
            self.assertEqual(needs.of(1)["tired"], 0)

    def test_noop_put_short_circuits_scalars_short_tuples_identity_and_reverts(
        self,
    ) -> None:
        """put 对同值标量、缺键默认值、短标量元组与同对象持久化 Map 做 O(1) 短路，类型变化照常写入"""
        scalar_key = "test.noop.scalar"
        tuple_key = "test.noop.tuple"
        map_key = "test.noop.map"
        frac_key = "test.noop.frac"
        with mock.patch.dict(working._keys):
            working.register(scalar_key, 0)
            working.register(tuple_key, ("0", "0"))
            working.register(map_key, kernel_state.EMPTY_DATA)
            working.register(frac_key, Fraction(1, 2))

            orig_map = kernel_state.frozen_data({"a": 1})
            base = core.with_value(core.state(), "1", scalar_key, 1)
            base = core.with_value(base, "1", tuple_key, ("0", "1", "2"))
            base = core.with_value(base, "1", map_key, orig_map)
            base = core.with_value(base, "1", frac_key, Fraction(3, 4))

            with working.based_on(base) as buf:
                rev_before = working.revision(
                    scalar_key, tuple_key, map_key, frac_key
                )
                working.put("1", scalar_key, 1)
                working.put("2", scalar_key, 0)
                working.put("1", tuple_key, ("0", "1", "2"))
                working.put("2", tuple_key, ("0", "0"))
                working.put("1", map_key, orig_map)
                working.put("2", map_key, kernel_state.EMPTY_DATA)
                working.put("1", frac_key, Fraction(3, 4))
                working.put("2", frac_key, Fraction(1, 2))
                self.assertEqual(
                    working.revision(scalar_key, tuple_key, map_key, frac_key),
                    rev_before,
                )
                self.assertEqual(dict(working.pending_values(scalar_key)), {})
                self.assertFalse(working.has_effective_write(buf))
                self.assertEqual(buf.carried(), ())
                self.assertEqual(buf.effects(), ())

            with working.based_on(base) as buf:
                working.put("1", scalar_key, 9)
                working.put("1", scalar_key, 1)
                working.put("2", scalar_key, 5)
                working.put("2", scalar_key, 0)
                working.put("99", scalar_key, 5)
                working.put("99", scalar_key, 0)
                self.assertFalse(working.has_effective_write(buf))
                self.assertEqual(buf.carried(), ())
                self.assertEqual(buf.effects(), ())

            with working.based_on(base) as buf:
                working.put("1", scalar_key, True)
                working.put("2", scalar_key, False)
                self.assertTrue(working.has_effective_write(buf))
                self.assertEqual(
                    buf.effects(),
                    (
                        core.StateChange("1", scalar_key, 1, True),
                        core.StateChange("2", scalar_key, None, False),
                    ),
                )

    def test_activity_set_target_same_value_in_drafting_emits_no_edit(
        self,
    ) -> None:
        """草稿内对当前目标重复调用 activity.set_target（含缺键默认 0）不提交 0 分钟 Edit，切换新目标照常提交"""
        with player_pick.picking():
            with player_pick.drafting("default target"):
                activity.set_target(0, 0)

        with working.based_on(core.state()) as seed:
            activity.set_target(0, 1)
            core.reset_state(core.preview(core.state(), seed.effects()))

        with player_pick.picking():
            with player_pick.drafting("panel all_npc_position"):
                activity.set_target(0, 1)

            with self.assertRaises(player_pick.Chosen) as switched:
                with player_pick.drafting("panel all_npc_position"):
                    activity.set_target(0, 2)
        self.assertEqual(switched.exception.action.action_id, edits.EDIT)
