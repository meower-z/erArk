"""
指令登记表（plugins.instruct_registry）与旧版指令桥接快速测试
=============================================================
验证纯契约指令与行动开始阶段钩子的参数校验、作用域派发、变更同步、
归属清理（discard_owners），以及与 handle_instruct / constant 查表的完整联动。
"""

from __future__ import annotations

from collections.abc import Callable
import json
import types
from typing import Any, cast
from unittest import mock

from plugins import instruct_registry as reg_mod
from plugins.instruct_registry import _models, _registry
from Script.Config import normal_config
from Script.Core import constant
from Script.Kernel import contract, core
from Script.Modules.gameplay_resolution import (
    instruct_filter,
    intent,
    player_starters,
    start_gate,
)
from Script.Modules.tk_ui import player_pick
from Script.System.Instruct_System import (
    handle_instruct,
    instruct_registry as legacy_bridge,
)
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase


class InstructRegistryUnitTest(FastTestCase):
    """验证 plugins.instruct_registry 的校验、派发、监听与边界不变量"""

    def test_context_plan_and_registration_validation(self) -> None:
        """非法上下文、行动计划、登记参数或返回值立即报错，映射字段保持只读"""
        reg = reg_mod.InstructRegistry()

        def noop(_h: object, _c: object) -> None:
            return None

        ctx_cls: Any = reg_mod.InstructContext
        plan_cls: Any = reg_mod.InstructPlan
        start_cls: Any = reg_mod.InstructStartContext
        reg_any: Any = reg
        bad_cases: tuple[tuple[type[Exception], Callable[[], Any]], ...] = (
            (ValueError, lambda: ctx_cls(who="")),
            (ValueError, lambda: ctx_cls(who="0", target="")),
            (TypeError, lambda: ctx_cls(target=1)),
            (ValueError, lambda: plan_cls("")),
            (ValueError, lambda: plan_cls("act", minutes=-1)),
            (ValueError, lambda: plan_cls("act", minutes=True)),
            (ValueError, lambda: plan_cls("act", state="")),
            (ValueError, lambda: plan_cls("act", state=False)),
            (TypeError, lambda: plan_cls("act", judge=1)),
            (TypeError, lambda: plan_cls("act", target_wait=1)),
            (TypeError, lambda: plan_cls("act", start=1)),
            (TypeError, lambda: plan_cls("act", args=["a"])),
            (ValueError, lambda: plan_cls("act", args={"": 1})),
            (ValueError, lambda: start_cls("", "act")),
            (ValueError, lambda: start_cls("0", "")),
            (ValueError, lambda: start_cls("0", "act", minutes=-1)),
            (TypeError, lambda: start_cls("0", "act", args=123)),
            (ValueError, lambda: reg_any.register("", noop, owner="a")),
            (TypeError, lambda: reg_any.register("a.b", 123, owner="a")),
            (ValueError, lambda: reg_any.register("a.b", noop, owner="")),
            (
                TypeError,
                lambda: reg_any.register(
                    "a.b", noop, owner="a", instruct_type=True
                ),
            ),
            (
                TypeError,
                lambda: reg_any.register(
                    "a.b", noop, owner="a", premises="not_h"
                ),
            ),
            (
                ValueError,
                lambda: reg_any.register(
                    "a.b", noop, owner="a", premises=("",)
                ),
            ),
            (
                TypeError,
                lambda: reg_any.register("a.b", noop, owner="a", cid=True),
            ),
            (TypeError, lambda: reg_any.on_change(123)),
            (TypeError, lambda: reg_any.on_change(lambda: None, on_put=1)),
            (TypeError, lambda: reg_any.on_start_change(123)),
            (
                TypeError,
                lambda: reg_any.on_start_change(lambda: None, on_put=1),
            ),
            (
                ValueError,
                lambda: reg_any.register_start_part("", noop, owner="a"),
            ),
            (
                TypeError,
                lambda: reg_any.register_start_part("a.sp", 123, owner="a"),
            ),
        )
        for exc, fn in bad_cases:
            with self.subTest(exc=exc.__name__):
                with self.assertRaises(exc):
                    fn()

        src_args = {"k": 1}
        plan = reg_mod.InstructPlan("act", args=src_args)
        src_args["k"] = 99
        assert plan.args is not None
        self.assertEqual(plan.args["k"], 1)
        with self.assertRaises(TypeError):
            cast(dict[str, object], plan.args)["k"] = 2

        reg.register("a.bad_ret", cast(Any, lambda _h, _c: True), owner="a")
        handle = contract.WriteHandle(core.World(clock=10))
        with self.assertRaises(TypeError):
            reg.run_instruct("a.bad_ret", handle)
        with self.assertRaises(KeyError):
            reg.run_instruct("a.missing", handle)
        with self.assertRaises(TypeError):
            reg.run_instruct("a.bad_ret", handle, cast(Any, "bad"))
        with self.assertRaises(KeyError):
            reg.run_start_part(
                "a.missing", handle, reg_mod.InstructStartContext("0", "act")
            )

    def test_register_override_unregister_start_parts_and_discard(self) -> None:
        """验证指令同归属更新、跨归属拒绝、开始钩子去重、增量通知与按归属批量清理"""
        reg = reg_mod.InstructRegistry()
        counts = [0, 0]
        puts: list[str] = []
        start_puts: list[str] = []

        def on_full() -> None:
            counts[0] += 1

        def on_start_full() -> None:
            counts[1] += 1

        reg.on_change(on_full, on_put=lambda e: puts.append(e.instruct_id))
        reg.on_change(on_full, on_put=lambda e: puts.append(e.instruct_id))
        reg.on_start_change(
            on_start_full, on_put=lambda e: start_puts.append(e.name)
        )
        self.assertEqual(counts, [2, 1])
        counts[:] = [0, 0]

        plugin = contract.Plugin("alpha")
        counter = plugin.character_field(
            "alpha.counter", contract.ValueKind.INT, default=0
        )

        reg.register("cmd.shared", lambda _h, _c: 1, owner="alpha")
        with self.assertRaises(ValueError):
            reg.register("cmd.shared", lambda _h, _c: 2, owner="beta")
        reg.register(
            "cmd.shared",
            lambda h, c: (h.add(counter, 3, c.who), 42)[1],
            owner="alpha",
            premises={"b", "a"},
        )
        reg.register(
            "cmd.npc",
            lambda h, c: (
                h.add(counter, 5, c.who),
                reg_mod.InstructPlan("npc_act", minutes=10, target=c.target),
            )[1],
            owner="alpha",
        )
        reg.register("cmd.keep", lambda _h, _c: None, owner="alpha_keeper")
        self.assertEqual(counts[0], 0)
        self.assertEqual(
            puts, ["cmd.shared", "cmd.shared", "cmd.npc", "cmd.keep"]
        )
        entry = reg.get("cmd.shared")
        assert entry is not None
        self.assertEqual((entry.owner, entry.premises), ("alpha", ("a", "b")))

        reg.register_start_part(
            "alpha.start",
            lambda h, c: h.add(counter, c.minutes, c.who),
            owner="alpha",
        )
        with self.assertRaises(ValueError):
            reg.register_start_part(
                "alpha.start", lambda _h, _c: None, owner="beta"
            )
        reg.register_start_part(
            "keep.start", lambda _h, _c: None, owner="alpha_keeper"
        )
        self.assertEqual(counts[1], 0)
        self.assertEqual(start_puts, ["alpha.start", "keep.start"])

        world = core.World(clock=10)
        world.add_character("0")
        world.add_character("1")
        handle = contract.WriteHandle(world)
        self.assertEqual(
            reg.run_instruct(
                "cmd.shared", handle, reg_mod.InstructContext("0", "1")
            ),
            42,
        )
        self.assertEqual(
            reg.run_instruct(
                "cmd.npc", handle, reg_mod.InstructContext("1", "0")
            ),
            reg_mod.InstructPlan("npc_act", minutes=10, target="0"),
        )
        reg.run_start_part(
            "alpha.start",
            handle,
            reg_mod.InstructStartContext("1", "npc_act", minutes=7, target="0"),
        )
        self.assertEqual(
            (handle.get(counter, "0"), handle.get(counter, "1")), (3, 12)
        )

        reg.unregister("cmd.shared", owner="beta")
        self.assertTrue(reg.has("cmd.shared"))
        reg.unregister_start_part("alpha.start", owner="beta")
        self.assertTrue(reg.has_start_part("alpha.start"))

        reg.discard_owners(lambda owner: owner == "alpha")
        self.assertEqual(reg.instruct_ids(), ("cmd.keep",))
        self.assertEqual(reg.start_part_names(), ("keep.start",))
        self.assertEqual(counts, [1, 1])

    def test_plugin_scoped_rng_stream_isolation(self) -> None:
        """指令与开始钩子均在各自归属插件作用域下获取确定性 RNG 流"""
        reg = reg_mod.InstructRegistry()
        draws: list[int] = []
        reg.register(
            "inner.cmd",
            lambda h, c: (
                draws.append(h.rng("roll", c.who).next_u64()),
                None,
            )[1],
            owner="inner",
        )
        reg.register_start_part(
            "inner.sp",
            lambda h, c: draws.append(h.rng("start", c.who).next_u64()),
            owner="inner",
        )
        world = core.World(clock=5)
        handle = contract.WriteHandle(world, plugin_id="caller", sub=3)
        reg.run_instruct("inner.cmd", handle, reg_mod.InstructContext("0"))
        reg.run_start_part(
            "inner.sp", handle, reg_mod.InstructStartContext("0", "rest")
        )
        expected = contract.ReadView(world, plugin_id="inner", sub=3)
        self.assertEqual(
            draws,
            [
                expected.rng("roll", "0").next_u64(),
                expected.rng("start", "0").next_u64(),
            ],
        )

    def test_instruct_registry_stays_within_infra_boundary(self) -> None:
        """plugins.instruct_registry 各模块仅绑定 Script.Kernel.contract 与标准库"""
        for mod in (reg_mod, _models, _registry):
            imported_scripts = [
                val.__name__
                for val in vars(mod).values()
                if isinstance(val, types.ModuleType)
                and val.__name__.startswith("Script.")
            ]
            self.assertTrue(set(imported_scripts) <= {"Script.Kernel.contract"})


class InstructRegistryIntegrationTest(FastTestCase):
    """集成校验：玩法插件经 plugins.instruct_registry 贯通 handle_instruct 与查表同步"""

    OWNER = "test_instruct_plugin"
    PANEL_CMD = "test_instruct_plugin.open_panel"
    STATE_CMD = "test_instruct_plugin.write_state"
    PLAN_CMD = "test_instruct_plugin.choose_plan"
    START_NAME = "test_instruct_plugin.on_start"
    CID = 998701

    def tearDown(self) -> None:
        reg_mod.discard_owners(lambda owner: owner == self.OWNER)
        contract.mount_plugins(())
        core.load(())
        super().tearDown()

    def test_plugin_instruct_sync_dispatch_plan_start_part_and_cleanup(
        self,
    ) -> None:
        """插件指令同步至全部 constant 查表，支持状态写入、面板返回、行动计划与开始钩子及注销还原"""
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅")
        aim(0, 1)

        plugin = contract.Plugin(self.OWNER)
        tally = plugin.character_field(
            f"{self.OWNER}.tally", contract.ValueKind.INT, default=0
        )
        self.assertEqual(
            constant.behavior_id_to_instruct_id.get(constant.Behavior.REST),
            constant.Instruct.REST,
        )

        def _write_state(
            handle: contract.WriteHandle, ctx: reg_mod.InstructContext
        ) -> None:
            handle.add(tally, 4, ctx.who)
            if ctx.target is not None:
                handle.add(tally, 1, ctx.target)

        def _choose_plan(
            _handle: contract.WriteHandle, ctx: reg_mod.InstructContext
        ) -> reg_mod.InstructPlan:
            return reg_mod.InstructPlan(
                behavior_id=constant.Behavior.REST,
                minutes=15,
                target=ctx.target,
                target_wait=True,
                start=self.START_NAME,
                args={"bonus": 6},
            )

        def _on_start(
            handle: contract.WriteHandle, ctx: reg_mod.InstructStartContext
        ) -> None:
            bonus = ctx.args.get("bonus", 0)
            assert type(bonus) is int
            handle.add(tally, bonus, ctx.who)

        reg_mod.register_instruct(
            self.PANEL_CMD,
            lambda _h, _c: constant.Panel.SEE_ATTR,
            owner=self.OWNER,
            instruct_type=constant.InstructType.SYSTEM,
            name="测试面板指令",
            premises=(),
            behavior_id="share_blankly",
            sub_type=0,
            cid=self.CID,
        )
        reg_mod.register_instruct(
            self.STATE_CMD,
            _write_state,
            owner=self.OWNER,
            instruct_type=constant.InstructType.DAILY,
            name="测试写状态指令",
            premises=(),
            behavior_id="test_instruct_plugin.state_beh",
            sub_type=0,
        )
        reg_mod.register_instruct(
            self.PLAN_CMD,
            _choose_plan,
            owner=self.OWNER,
            instruct_type=constant.InstructType.DAILY,
            name="测试计划指令",
            premises=(),
            behavior_id=constant.Behavior.REST,
            sub_type=0,
        )
        reg_mod.register_start_part(
            self.START_NAME, _on_start, owner=self.OWNER
        )

        before = kernel_data.reprojected(core.world())
        contract.mount_plugins((plugin,))
        core.reset_state(before)

        self.assertIn(self.PANEL_CMD, constant.handle_instruct_data)
        self.assertEqual(
            constant.handle_instruct_name_data[self.PANEL_CMD], "测试面板指令"
        )
        self.assertEqual(constant.instruct_id_to_cid[self.PANEL_CMD], self.CID)
        self.assertEqual(constant.cid_to_instruct_id[self.CID], self.PANEL_CMD)
        self.assertEqual(
            constant.behavior_id_to_instruct_id[constant.Behavior.REST],
            self.PLAN_CMD,
        )
        self.assertIn(self.START_NAME, handle_instruct._start_parts)

        self.assertEqual(
            handle_instruct.handle_instruct(self.PANEL_CMD),
            constant.Panel.SEE_ATTR,
        )
        with mock.patch.dict(
            normal_config.system_setting.instruct_index_filter
        ):
            passed, _cache = instruct_filter.judge_single_instruct_filter(
                self.PANEL_CMD, {}, constant.InstructType.SYSTEM
            )
            self.assertTrue(passed)

        with kernel_data.writing():
            self.assertIsNone(handle_instruct.handle_instruct(self.STATE_CMD))
        view = contract.ReadView(core.world())
        self.assertEqual((view.get(tally, "0"), view.get(tally, "1")), (4, 1))

        with self.assertRaises(player_pick.Chosen) as chosen:
            constant.handle_instruct_data[self.PLAN_CMD]()
        act = chosen.exception.action
        self.assertEqual(
            act.action_id, intent.KIND_PREFIX + player_starters.KIND
        )
        data = json.loads(json.dumps(act.action_data))
        self.assertEqual(
            (data["behavior_id"], data["minutes"], data["target"]),
            (constant.Behavior.REST, 15, 1),
        )
        self.assertEqual(data["args"]["start"], self.START_NAME)
        self.assertTrue(data["args"][handle_instruct.TARGET_WAIT])

        with kernel_data.writing():
            result = start_gate.gate(act)
            assert isinstance(result, tuple)
            gated = result[0]
            gated_data = json.loads(json.dumps(gated.action_data))
            handle_instruct.start_instruct(0, cast(intent.Intent, gated_data))
        self.assertEqual(contract.ReadView(core.world()).get(tally, "0"), 10)

        reg_mod.discard_owners(lambda owner: owner == self.OWNER)
        for iid in (self.PANEL_CMD, self.STATE_CMD, self.PLAN_CMD):
            self.assertNotIn(iid, constant.handle_instruct_data)
            self.assertNotIn(iid, constant.instruct_premise_data)
            self.assertNotIn(iid, constant.handle_instruct_name_data)
            self.assertNotIn(iid, constant.instruct_sub_type_data)
        self.assertNotIn(
            self.PANEL_CMD,
            constant.instruct_type_data[constant.InstructType.SYSTEM],
        )
        self.assertNotIn(self.PANEL_CMD, constant.instruct_id_to_cid)
        self.assertNotIn(self.CID, constant.cid_to_instruct_id)
        self.assertNotIn(self.START_NAME, handle_instruct._start_parts)
        self.assertEqual(
            constant.behavior_id_to_instruct_id[constant.Behavior.REST],
            constant.Instruct.REST,
        )

    def test_legacy_start_part_duplicate_and_adapter_intent(self) -> None:
        """旧版 start_part 重复注册抛 RuntimeError，经 run_start_part 收到可变 Intent 且不可覆盖内置指令"""
        with self.assertRaises(ValueError):
            reg_mod.register_instruct(
                constant.Instruct.CHAT, lambda _h, _c: None, owner=self.OWNER
            )
        self.assertIn(constant.Instruct.CHAT, constant.handle_instruct_data)

        name = f"{self.OWNER}.legacy_dup"
        seen: list[intent.Intent] = []

        @legacy_bridge.start_part(name, owner=self.OWNER)
        def _first(_who: int, chosen: intent.Intent) -> None:
            chosen["judge"] = "mutated"
            seen.append(chosen)

        with self.assertRaises(RuntimeError):

            @legacy_bridge.start_part(name, owner=self.OWNER)
            def _second(_who: int, _chosen: intent.Intent) -> None:
                return None

        handle = contract.WriteHandle(core.world())
        reg_mod.run_start_part(
            name,
            handle,
            reg_mod.InstructStartContext(
                "0",
                constant.Behavior.REST,
                minutes=10,
                target="1",
                args={"k": 1},
                payload=types.MappingProxyType({"say": "hi", "deferred": True}),
            ),
        )
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            (seen[0]["behavior_id"], seen[0]["minutes"], seen[0]["target"]),
            (constant.Behavior.REST, 10, 1),
        )
        self.assertEqual(
            (seen[0]["args"], seen[0].get("say"), seen[0].get("deferred")),
            ({"k": 1}, "hi", True),
        )
        self.assertEqual(seen[0].get("judge"), "mutated")
        legacy_bridge.unregister_start_part(name, owner=self.OWNER)
        self.assertNotIn(name, handle_instruct._start_parts)
