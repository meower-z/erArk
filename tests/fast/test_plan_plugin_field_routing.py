"""
Plan.get 内建根优先级与 starts.write_field 插件字段 JSON 透传测试
==============================================================
验证：
1. Plan.get 读取 sp_flag.* 与 action_info.* 时先走内建分支，不调用
   intent.plugin_character_spec，同时仍正常读取活跃插件的角色标量字段。
2. starts.write_field 向插件动作效果处理器直接透传 core.JSON（例如
   ValueKind.VEC 保持不可变 tuple），不再经 plain() 转为 list。
"""

from typing import cast
from unittest import mock

from plugins import action_effect_registry
from Script.Kernel import contract, core
from Script.Modules.domains import _store, action_info, flags
from Script.Modules.gameplay_resolution import intent, starts
from Script.Modules.npc_action_choice import choice
from tests import kernel_data
from tests.fast.base import FastTestCase


class PlanPluginFieldRoutingTest(FastTestCase):
    """验证 Plan.get 查表顺序与 starts.write_field 的 core.JSON 透传。"""

    def setUp(self) -> None:
        """创建最小角色世界。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")

    def test_plan_get_checks_builtin_roots_before_plugin_spec(self) -> None:
        """sp_flag.* 与 action_info.* 命中内建分支，不触发 plugin_character_spec。"""
        kernel_data.put(flags.set, 1, is_follow=2)
        kernel_data.put(action_info.set, 1, "eat_food_restaurant", 3)
        plan = choice.Plan(1)

        with mock.patch.object(
            intent,
            "plugin_character_spec",
            side_effect=AssertionError("plugin_character_spec should not run"),
        ):
            self.assertEqual(plan.get("sp_flag.is_follow"), 2)
            self.assertEqual(plan.get("action_info.eat_food_restaurant"), 3)

    def test_starts_write_field_passes_core_json_tuple_to_plugin(self) -> None:
        """starts.write_field 对插件 VEC 字段保留冻结 tuple，不经 plain() 转 list。"""
        plugin = contract.Plugin("ns.vec_probe")
        tags = plugin.character_field(
            "tags",
            contract.ValueKind.VEC,
            (),
            item_kind=contract.ValueKind.INT,
        )
        previous = contract.active_plugins()
        before = core.state()
        contract.mount_plugins((*previous, plugin))
        self.addCleanup(contract.mount_plugins, previous)
        core.reset_state(before)

        received: list[object] = []

        def _writer(
            handle: contract.WriteHandle,
            ctx: action_effect_registry.ActionEffectContext,
        ) -> None:
            received.append(ctx.payload)
            handle.set(tags, cast(core.JSON, ctx.payload), ctx.who)

        action_effect_registry.register_effect(
            tags.key, _writer, owner=plugin.id
        )
        self.addCleanup(
            action_effect_registry.unregister_effect,
            tags.key,
            owner=plugin.id,
        )

        plan = choice.Plan(1)
        plan.set(tags.key, [3, 4])
        payload = plan.intent["fields"][tags.key]
        self.assertIs(type(payload), tuple)

        kernel_data.put(starts.write_field, 1, tags.key, payload)
        self.assertEqual(len(received), 1)
        self.assertIs(type(received[0]), tuple)
        self.assertEqual(received[0], (3, 4))
        self.assertEqual(_store.get("1", tags.key), (3, 4))
        self.assertEqual(choice.Plan(1).get(tags.key), (3, 4))
