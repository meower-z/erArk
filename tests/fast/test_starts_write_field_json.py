"""starts.write_field 向插件动作效果处理器直接透传 core.JSON 的快速回归测试。"""

from typing import cast

from plugins import action_effect_registry
from Script.Kernel import contract, core
from Script.Modules.domains import _store
from Script.Modules.gameplay_resolution import starts
from Script.Modules.npc_action_choice import choice
from tests import kernel_data
from tests.fast.base import FastTestCase


class StartsWriteFieldJsonTest(FastTestCase):
    """验证 starts.write_field 透传冻结 core.JSON（含 VEC tuple）而不经 plain() 降级。"""

    def setUp(self) -> None:
        """创建最小角色世界。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")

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
