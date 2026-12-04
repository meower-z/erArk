"""
工作集缓冲区边界回归测试（#915、#916、#917）
============================================
- #915：缺失键在 change 折叠返回驻留默认值（如 0 或 EMPTY_DATA）时不提前返回，正常物化键。
- #916：玩家选择缓冲区在 fold 返回当前对象（如夹断或等值 set）时仍记录 ops，重放到变更状态生效。
- #917：given 写了同一 (who, key) 时禁用净零写入跳过，保留操作并触发过期旧值冲突校验。
"""

from typing import cast
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state
from Script.Modules.domains import economy
from Script.Modules.gameplay_resolution import working
from tests.fast.kernel_toys import KernelTestCase, Toy
from tests.fast.test_working import game


def _clamp_fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """下限为 0 的数值折叠：add 夹断到非负，set 返回目标值"""
    cur = cast(int, old)
    if op == "add":
        nxt = max(0, cur + cast(int, operand))
        return cur if nxt == cur else nxt
    if op == "set":
        val = cast(int, operand)
        return cur if type(cur) is type(val) and cur == val else val
    raise ValueError(f"unsupported op {op}")


def _map_noop_fold(old: core.JSON, op: str, operand: core.JSON) -> core.JSON:
    """映射折叠：noop 原样返回 old，set 写入单个键"""
    if op == "noop":
        return old
    if op == "set":
        key, val = cast(tuple[str, core.JSON], operand)
        return kernel_state.map_set(cast(Map[str, core.JSON], old), key, val)
    raise ValueError(f"unsupported op {op}")


class WorkingBufferBoundariesTest(KernelTestCase):
    """覆盖 #915、#916、#917 的工作集缓冲区边界行为"""

    def setUp(self) -> None:
        """登记普通键、直提交夹断键、旧式 ops 键与直提交映射键"""
        super().setUp()
        self.enterContext(mock.patch.dict(working._keys))
        self.toy = Toy()
        self.plain = self.toy.name("plain")
        self.other_plain = self.toy.name("other_plain")
        self.clamped = self.toy.name("clamped")
        self.legacy = self.toy.name("legacy")
        self.bag = self.toy.name("bag")
        working.register(self.plain, None)
        working.register(self.other_plain, None)
        working.register(self.clamped, 0, _clamp_fold, direct_commit=True)
        working.register(self.legacy, 0, _clamp_fold)
        working.register(
            self.bag,
            kernel_state.EMPTY_DATA,
            _map_noop_fold,
            direct_commit=True,
        )
        self.toy.rule("clamped")(working.apply_folded)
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

    def load_world(self, state: core.GameState) -> None:
        """载入 working、economy 与玩具插件并重置到 state"""
        core.load((working, economy, self.toy.module))
        core.reset_state(state)

    def test_absent_key_change_materializes_interned_default(self) -> None:
        """缺失键经 change 写入驻留默认值 0 或空 Map 时必须物化键，不因 is 短路丢失"""
        absent = game(0, {"1": 9})
        self.load_world(absent)

        with working.based_on(absent) as buf:
            rev_before = working.revision(economy.INCOME)
            economy.set_income(0)
            self.assertNotEqual(working.revision(economy.INCOME), rev_before)
            self.assertEqual(
                dict(working.pending_values(economy.INCOME)), {None: 0}
            )
            effects = buf.effects()
        self.assertEqual(
            effects,
            (core.Change(None, economy.INCOME, "commit", (None, 0)),),
        )
        after = core.preview(absent, effects)
        self.assertEqual(core.value(after, None, economy.INCOME), 0)

        with working.based_on(absent) as buf:
            working.change("1", self.clamped, "set", 0)
            working.change("1", self.legacy, "set", 0)
            working.change("1", self.bag, "noop", None)
            working.change("2", self.clamped, "set", 0)
            effects = buf.effects()
        after = core.preview(absent, effects)
        self.assertEqual(core.value(after, "1", self.clamped), 0)
        self.assertEqual(core.value(after, "1", self.legacy), 0)
        self.assertEqual(
            core.value(after, "1", self.bag), kernel_state.EMPTY_DATA
        )
        self.assertEqual(
            core.value(after, None, working.OFFSTAGE),
            Map({"2": Map({self.clamped: 0})}),
        )

    def test_pick_buffer_retains_clamped_and_noop_ops_for_replay(self) -> None:
        """选择草稿期间被夹断或等值返回的 change 仍留在 carried 中，重放到变化后的状态生效"""
        start = game(
            0,
            {"1": 9},
            {"1": {self.clamped: 0}},
        )
        start = core.with_value(start, None, economy.INCOME, 0)
        self.load_world(start)

        pick_buf = working.open_pick()
        working.change("1", self.clamped, "add", -5)
        economy.set_income(0)
        carried = working.close_pick(pick_buf)
        self.assertEqual(
            carried,
            (
                {"who": "1", "key": self.clamped, "op": "add", "operand": -5},
                {
                    "who": None,
                    "key": economy.INCOME,
                    "op": "set",
                    "operand": 0,
                },
            ),
        )

        changed = core.with_value(start, "1", self.clamped, 12)
        changed = core.with_value(changed, None, economy.INCOME, 500)
        with working.based_on(changed) as buf:
            working.replay(carried)
            effects = buf.effects()
        after = core.preview(changed, effects)
        self.assertEqual(core.value(after, "1", self.clamped), 7)
        self.assertEqual(core.value(after, None, economy.INCOME), 0)

        absent = game(0, {"1": 9})
        self.load_world(absent)
        pick_absent = working.open_pick()
        economy.set_income(0)
        carried_absent = working.close_pick(pick_absent)
        self.assertEqual(
            carried_absent,
            ({"who": None, "key": economy.INCOME, "op": "set", "operand": 0},),
        )
        with working.based_on(absent) as buf:
            working.replay(carried_absent)
            after_absent = core.preview(absent, buf.effects())
        self.assertEqual(core.value(after_absent, None, economy.INCOME), 0)

    def test_net_zero_buffer_write_kept_when_given_writes_same_target(
        self,
    ) -> None:
        """given 写入同一 (who, key) 时不跳过净零缓冲写入，保留操作并触发旧值冲突校验"""
        base = game(
            0,
            {"1": 9, "2": 9},
            {
                "1": {
                    self.plain: 1,
                    self.other_plain: 5,
                    self.clamped: 10,
                    self.legacy: 10,
                },
                "2": {self.plain: 1},
            },
        )
        base = core.with_value(base, None, self.plain, 4)
        self.load_world(base)

        with working.based_on(base) as buf:
            working.put("1", self.plain, 2)
            working.put("1", self.plain, 1)
            working.put("1", self.other_plain, 6)
            working.put("1", self.other_plain, 5)
            given_sc: core.Effects = (core.StateChange("1", self.plain, 1, 99),)
            effects = buf.effects(given_sc)
        self.assertEqual(
            effects,
            (
                core.StateChange("1", self.plain, 1, 99),
                core.StateChange("1", self.plain, 1, 1),
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.preview(base, effects)

        with working.based_on(base) as buf:
            working.put(None, self.plain, 8)
            working.put(None, self.plain, 4)
            given_global: core.Effects = (
                core.StateChange(None, self.plain, 4, 7),
            )
            effects = buf.effects(given_global)
        self.assertEqual(
            effects,
            (
                core.StateChange(None, self.plain, 4, 7),
                core.StateChange(None, self.plain, 4, 4),
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.preview(base, effects)

        with working.based_on(base) as buf:
            working.change("1", self.clamped, "add", 2)
            working.change("1", self.clamped, "add", -2)
            given_direct: core.Effects = (
                core.Change("1", self.clamped, "ops", (("add", 1),)),
            )
            effects = buf.effects(given_direct)
        self.assertEqual(
            effects,
            (
                core.Change("1", self.clamped, "ops", (("add", 1),)),
                core.Change("1", self.clamped, "commit", (10, 10)),
            ),
        )
        with self.assertRaisesRegex(RuntimeError, "does not follow"):
            core.preview(base, effects)

        with working.based_on(base) as buf:
            working.change("1", self.legacy, "add", 5)
            working.change("1", self.legacy, "set", 10)
            given_legacy: core.Effects = (
                core.Change("1", self.legacy, "ops", (("add", 20),)),
            )
            effects = buf.effects(given_legacy)
        self.assertEqual(
            effects,
            (
                core.Change("1", self.legacy, "ops", (("add", 20),)),
                core.Change("1", self.legacy, "ops", (("add", 5), ("set", 10))),
            ),
        )
        after = core.preview(base, effects)
        self.assertEqual(core.value(after, "1", self.legacy), 10)

        with working.based_on(base) as buf:
            working.put("1", self.plain, 2)
            working.put("1", self.plain, 1)
            working.change("1", self.clamped, "add", 2)
            working.change("1", self.clamped, "add", -2)
            unrelated: core.Effects = (core.StateChange("2", self.plain, 1, 3),)
            self.assertEqual(buf.effects(unrelated), unrelated)
            self.assertEqual(buf.effects(), ())
