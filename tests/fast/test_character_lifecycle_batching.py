"""
CharacterLifecycleRegistry.run_phase 空闲态边界一致性与嵌套阶段原子提交测试
=========================================================================
验证空闲态下同一阶段及嵌套子阶段的生命周期钩子共享同一 pre-write 边界、不在钩子或
嵌套阶段之间触发 flush_if_idle、保留跨阶段 ConflictingWrites 检测，并在外层后续
钩子抛异常时统一丢弃内层与外层的契约变更及 Emit。
"""

from __future__ import annotations

from immutables import Map

from plugins import character_lifecycle_registry
from Script.Kernel import contract, core
from tests.fast.base import FastTestCase


def _reset_idle_world(clock: int = 1440) -> None:
    idle = core.Action("0", "kernel.Idle", {}, clock, 1)
    npc_idle = core.Action("1", "kernel.Idle", {}, clock, 1)
    core.reset_state(
        core.GameState(
            clock,
            Map(
                {
                    "0": core.Character(idle, core.EMPTY_DATA),
                    "1": core.Character(npc_idle, core.EMPTY_DATA),
                }
            ),
            Map({contract.SAVE_SEED_KEY: 42}),
        )
    )


class CharacterLifecycleBatchingTest(FastTestCase):
    """验证 run_phase 空闲态中段刷盘隔离与嵌套阶段原子批量提交"""

    def tearDown(self) -> None:
        contract._RUNTIME.clear_pending()
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_idle_direct_write_and_nested_phase_share_pre_write_boundary(
        self,
    ) -> None:
        """空闲态直接写入与嵌套子阶段不触发中段刷盘，全部钩子共享初始边界且统一待提交。"""
        plugin_a = contract.Plugin("lc_batch_a")
        field_a = plugin_a.character_field(
            "lc_batch_a.val", contract.ValueKind.INT, default=10
        )
        plugin_b = contract.Plugin("lc_batch_b")
        field_b = plugin_b.character_field(
            "lc_batch_b.val", contract.ValueKind.INT, default=0
        )
        delivered: list[tuple[str, object]] = []
        plugin_a.on_emit(
            "lc.inner", lambda ev: delivered.append((ev.topic, ev.payload))
        )
        plugin_b.on_emit(
            "lc.outer", lambda ev: delivered.append((ev.topic, ev.payload))
        )
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        core.world().set_table("1", field_a.key, 10)
        contract.view(plugin_a.id)
        epoch_before = core.world().epoch

        reg = character_lifecycle_registry.CharacterLifecycleRegistry()
        ctx = character_lifecycle_registry.CharacterLifecycleContext(who="1")
        seen_inner: list[tuple[object, int, bool, int]] = []
        seen_outer: list[tuple[object, int, bool, int]] = []

        def _legacy_pre(
            _view: contract.BaseView,
            cur: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            core.world().set_table(cur.who, field_a.key, 99)
            return ()

        def _legacy_nested(
            _view: contract.BaseView,
            cur: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            reg.run_phase("sub", cur)
            return ()

        def _inner_hook(
            view: contract.BaseView,
            cur: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            seen_inner.append(
                (
                    view.get(field_a, cur.who),
                    core.world().epoch,
                    core._world_rt._has_pending_flush(),
                    len(delivered),
                )
            )
            return (
                field_a.set(cur.who, 20),
                contract.emit("lc.inner", {"step": 1}),
            )

        def _outer_hook(
            view: contract.BaseView,
            cur: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            seen_outer.append(
                (
                    view.get(field_a, cur.who),
                    core.world().epoch,
                    core._world_rt._has_pending_flush(),
                    len(delivered),
                )
            )
            return (
                field_b.set(cur.who, 30),
                contract.emit("lc.outer", {"step": 2}),
            )

        reg.register(
            "legacy.pre", _legacy_pre, phase="main", owner="legacy", order=10
        )
        reg.register(
            "legacy.sub", _legacy_nested, phase="main", owner="legacy", order=20
        )
        reg.register(
            "inner.hook",
            _inner_hook,
            phase="sub",
            owner=plugin_a.id,
            order=10,
        )
        reg.register(
            "outer.hook",
            _outer_hook,
            phase="main",
            owner=plugin_b.id,
            order=30,
        )
        reg.rebuild(("legacy", plugin_a.id, plugin_b.id))

        reg.run_phase("main", ctx)

        self.assertEqual(seen_inner, [(10, epoch_before, True, 0)])
        self.assertEqual(seen_outer, [(10, epoch_before, True, 0)])
        self.assertEqual(core.world().epoch, epoch_before)
        self.assertEqual(delivered, [])
        self.assertTrue(contract._RUNTIME.has_pending())

        flushed = contract.view(plugin_a.id)
        self.assertEqual(flushed.get(field_a, "1"), 20)
        self.assertEqual(flushed.get(field_b, "1"), 30)
        self.assertEqual(
            delivered,
            [("lc.inner", Map({"step": 1})), ("lc.outer", Map({"step": 2}))],
        )

    def test_idle_nested_phase_conflict_and_exception_atomicity(self) -> None:
        """空闲态嵌套阶段保留跨阶段冲突检测，且外层异常会丢弃内层变更与 Emit。"""
        plugin_a = contract.Plugin("lc_atom_a")
        shared = plugin_a.character_field(
            "lc_atom_a.shared", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("lc_atom_b")
        delivered: list[str] = []
        plugin_a.on_emit("atom.inner", lambda ev: delivered.append(ev.topic))
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        reg = character_lifecycle_registry.CharacterLifecycleRegistry()
        ctx = character_lifecycle_registry.CharacterLifecycleContext(who="1")

        reg.register(
            "outer.call_sub",
            lambda _v, cur: reg.run_phase("sub", cur) or (),
            phase="main",
            owner="legacy",
            order=10,
        )
        reg.register(
            "sub.write",
            lambda _v, cur: (
                shared.set(cur.who, 7),
                contract.emit("atom.inner", {"ok": True}),
            ),
            phase="sub",
            owner=plugin_a.id,
            order=10,
        )

        def _boom(
            _view: contract.BaseView,
            _ctx: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            raise RuntimeError("outer failed")

        reg.register(
            "outer.after", _boom, phase="main", owner=plugin_b.id, order=20
        )
        reg.rebuild(("legacy", plugin_a.id, plugin_b.id))

        with self.assertRaisesRegex(RuntimeError, "outer failed"):
            reg.run_phase("main", ctx)
        self.assertEqual(delivered, [])
        self.assertFalse(contract._RUNTIME.has_pending())
        self.assertEqual(contract.view(plugin_a.id).get(shared, "1"), 0)

        reg.register(
            "outer.after",
            lambda _v, cur: (shared.set(cur.who, 9),),
            phase="main",
            owner=plugin_b.id,
            order=20,
        )
        reg.run_phase("main", ctx)
        self.assertTrue(contract._RUNTIME.has_pending())
        with self.assertRaises(contract.ConflictingWrites):
            contract.view(plugin_a.id)
        self.assertEqual(delivered, [])
        self.assertEqual(contract.view(plugin_a.id).get(shared, "1"), 0)

    def test_empty_phase_is_noop_without_flushing(self) -> None:
        """空阶段执行不触发刷盘，保留先前待提交变更。"""
        plugin_a = contract.Plugin("lc_empty")
        field_a = plugin_a.character_field(
            "lc_empty.val", contract.ValueKind.INT, default=0
        )
        contract.mount_plugins((plugin_a,))
        _reset_idle_world()

        contract.submit((field_a.set("1", 5),))
        reg = character_lifecycle_registry.CharacterLifecycleRegistry()
        reg.run_phase(
            "unused",
            character_lifecycle_registry.CharacterLifecycleContext(who="1"),
        )
        self.assertTrue(contract._RUNTIME.has_pending())

    def test_same_phase_exception_discards_unsubmitted_changes(self) -> None:
        """同阶段后续钩子抛异常时，前序钩子产出的契约变更不提交内核。"""
        plugin = contract.Plugin("atomic_lc")
        counter = plugin.character_field(
            "atomic_lc.count", contract.ValueKind.INT, 0
        )
        reg = character_lifecycle_registry.CharacterLifecycleRegistry()
        reg.register(
            "atomic.first",
            lambda _v, cur: (counter.set(cur.who, 9),),
            phase="enter",
            owner=plugin.id,
            order=1,
        )

        def _fail(
            _v: contract.BaseView,
            _c: character_lifecycle_registry.CharacterLifecycleContext,
        ) -> contract.Changes:
            raise RuntimeError("phase aborted")

        reg.register(
            "atomic.fail", _fail, phase="enter", owner=plugin.id, order=2
        )
        reg.rebuild((plugin.id,))
        contract.mount_plugins((plugin,))
        _reset_idle_world()
        with self.assertRaises(RuntimeError):
            reg.run_phase(
                "enter",
                character_lifecycle_registry.CharacterLifecycleContext(who="1"),
            )
        self.assertFalse(contract._RUNTIME.has_pending())
        self.assertEqual(contract.view(plugin.id).get(counter, "1"), 0)
