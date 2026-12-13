"""
BeatRegistry.run_character_beat 批量提交与空闲态边界一致性测试
============================================================
验证多节拍在同一 run_character_beat 调用中共享 pre-write 边界、不在节拍中途触发
flush_if_idle、保留跨节拍 ConflictingWrites 检测、在后续节拍异常时保持原子性，
以及为不同归属保留各自独立的键控随机数流。
"""

from __future__ import annotations

from typing import cast

from immutables import Map

from plugins import clock_beat_registry
from Script.Kernel import contract, core
from tests.fast.base import FastTestCase


def _reset_idle_world(clock: int = 100) -> None:
    idle = core.Action("0", "kernel.Idle", {}, clock, 1)
    core.reset_state(
        core.GameState(
            clock,
            Map({"0": core.Character(idle, core.EMPTY_DATA)}),
            Map({contract.SAVE_SEED_KEY: 42}),
        )
    )


class ClockBeatBatchingTest(FastTestCase):
    """验证 run_character_beat 批量提交语义与空闲态中段刷盘隔离"""

    def tearDown(self) -> None:
        contract._RUNTIME.clear_pending()
        contract.unmount_plugins()
        core.unload()
        super().tearDown()

    def test_idle_multi_beat_shares_pre_write_boundary_and_batches_pending(
        self,
    ) -> None:
        """空闲态多节拍共享同一 pre-write 边界，变更与 Emit 在整轮结束后统一待提交。"""
        plugin_a = contract.Plugin("batch_alpha")
        field_a = plugin_a.character_field(
            "batch_alpha.val", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("batch_beta")
        field_b = plugin_b.character_field(
            "batch_beta.val", contract.ValueKind.INT, default=0
        )
        delivered: list[tuple[str, object]] = []
        plugin_a.on_emit(
            "batch.a", lambda ev: delivered.append((ev.topic, ev.payload))
        )
        plugin_b.on_emit(
            "batch.b", lambda ev: delivered.append((ev.topic, ev.payload))
        )
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        contract.submit((field_a.set("0", 10),))

        seen_in_a: list[object] = []
        seen_in_b: list[tuple[object, int]] = []

        def _beat_a(
            view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            seen_in_a.append(view.get(field_a, beat.who))
            return (
                field_a.set(beat.who, 20),
                contract.emit("batch.a", {"step": 1}),
            )

        def _beat_b(
            view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            seen_in_b.append((view.get(field_a, beat.who), len(delivered)))
            return (
                field_b.set(beat.who, 30),
                contract.emit("batch.b", {"step": 2}),
            )

        reg = clock_beat_registry.BeatRegistry()
        reg.register("batch.a", _beat_a, owner=plugin_a.id)
        reg.register("batch.b", _beat_b, owner=plugin_b.id)
        reg.rebuild((plugin_a.id, plugin_b.id))

        beat = clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        reg.run_character_beat(beat)

        self.assertEqual(seen_in_a, [10])
        self.assertEqual(seen_in_b, [(10, 0)])
        self.assertEqual(delivered, [])
        self.assertTrue(contract._RUNTIME.has_pending())
        self.assertEqual(core.world().get_table("0", field_a.key), 10)
        self.assertFalse(core.world().has_table("0", field_b.key))

        flushed_view = contract.view(plugin_a.id)
        self.assertEqual(flushed_view.get(field_a, "0"), 20)
        self.assertEqual(flushed_view.get(field_b, "0"), 30)
        self.assertEqual(
            delivered,
            [("batch.a", Map({"step": 1})), ("batch.b", Map({"step": 2}))],
        )

    def test_idle_multi_beat_detects_conflicting_writes_across_handlers(
        self,
    ) -> None:
        """同一节拍内两个处理函数对同一槽位冲突写入时，批量提交保留 ConflictingWrites 检测。"""
        plugin_a = contract.Plugin("conflict_alpha")
        shared = plugin_a.character_field(
            "conflict_alpha.shared", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("conflict_beta")
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        reg = clock_beat_registry.BeatRegistry()
        reg.register(
            "conflict.a",
            lambda _v, b: (shared.set(b.who, 1),),
            owner=plugin_a.id,
        )
        reg.register(
            "conflict.b",
            lambda _v, b: (shared.set(b.who, 2),),
            owner=plugin_b.id,
        )
        reg.rebuild((plugin_a.id, plugin_b.id))

        reg.run_character_beat(
            clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        )
        self.assertTrue(contract._RUNTIME.has_pending())

        with self.assertRaises(contract.ConflictingWrites):
            contract.view(plugin_a.id)
        self.assertFalse(contract._RUNTIME.has_pending())
        self.assertEqual(contract.view(plugin_a.id).get(shared, "0"), 0)

    def test_idle_multi_beat_exception_in_later_handler_submits_nothing(
        self,
    ) -> None:
        """后续节拍抛出异常或返回非法值时，先前节拍的变更与 Emit 均不提交、不派发。"""
        plugin_a = contract.Plugin("err_alpha")
        field_a = plugin_a.character_field(
            "err_alpha.val", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("err_beta")
        delivered: list[str] = []
        plugin_a.on_emit("err.a", lambda ev: delivered.append(ev.topic))
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        def _beat_a(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            return (
                field_a.set(beat.who, 99),
                contract.emit("err.a", {"ok": True}),
            )

        def _boom(
            _view: contract.BaseView, _beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            raise RuntimeError("later beat failed")

        reg = clock_beat_registry.BeatRegistry()
        reg.register("err.a", _beat_a, owner=plugin_a.id)
        reg.register("err.b", _boom, owner=plugin_b.id)
        reg.rebuild((plugin_a.id, plugin_b.id))

        beat = clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        with self.assertRaisesRegex(RuntimeError, "later beat failed"):
            reg.run_character_beat(beat)
        self.assertEqual(delivered, [])
        self.assertFalse(contract._RUNTIME.has_pending())
        self.assertEqual(contract.view(plugin_a.id).get(field_a, "0"), 0)

        bad_handler = cast(clock_beat_registry.BeatHandler, lambda _v, _b: [])
        reg.register("err.b", bad_handler, owner=plugin_b.id)
        with self.assertRaises(TypeError):
            reg.run_character_beat(beat)
        self.assertEqual(delivered, [])
        self.assertFalse(contract._RUNTIME.has_pending())
        self.assertEqual(contract.view(plugin_a.id).get(field_a, "0"), 0)

    def test_idle_legacy_direct_write_does_not_flush_before_contract_beat(
        self,
    ) -> None:
        """先前旧路径直接写入 core.world() 时，后续契约节拍仍读取预建的 pre-write 边界且不中途刷盘。"""
        plugin_b = contract.Plugin("mixed_beta")
        field_b = plugin_b.character_field(
            "mixed_beta.val", contract.ValueKind.INT, default=0
        )
        contract.mount_plugins((plugin_b,))
        _reset_idle_world()

        seen_in_b: list[tuple[object, bool]] = []

        def _legacy_beat(
            _view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            core.world().set_table(beat.who, field_b.key, 77)
            return ()

        def _contract_beat(
            view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
        ) -> contract.Changes:
            seen_in_b.append(
                (
                    view.get(field_b, beat.who),
                    core._world_rt._has_pending_flush(),
                )
            )
            return ()

        reg = clock_beat_registry.BeatRegistry()
        reg.register("mixed.legacy", _legacy_beat, owner="legacy_mod")
        reg.register("mixed.contract", _contract_beat, owner=plugin_b.id)
        reg.rebuild(("legacy_mod", plugin_b.id))

        reg.run_character_beat(
            clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        )
        self.assertEqual(seen_in_b, [(0, True)])

    def test_owner_scoped_rng_and_empty_registry_noop(self) -> None:
        """空节拍表不触发刷盘，多归属节拍各自获得绑定其 owner 的键控随机数视图。"""
        plugin_a = contract.Plugin("rng_alpha")
        field_a = plugin_a.character_field(
            "rng_alpha.val", contract.ValueKind.INT, default=0
        )
        plugin_b = contract.Plugin("rng_beta")
        contract.mount_plugins((plugin_a, plugin_b))
        _reset_idle_world()

        empty_reg = clock_beat_registry.BeatRegistry()
        contract.submit((field_a.set("0", 5),))
        empty_reg.run_character_beat(
            clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        )
        self.assertTrue(contract._RUNTIME.has_pending())
        contract._RUNTIME.clear_pending()

        rolls: dict[str, int] = {}

        def _record_rng(owner: str) -> clock_beat_registry.BeatHandler:
            def _handler(
                view: contract.BaseView, beat: clock_beat_registry.CharacterBeat
            ) -> contract.Changes:
                assert isinstance(view, contract.View)
                rolls[owner] = view.rng("tick", beat.who).randint(1, 10**9)
                return ()

            return _handler

        reg = clock_beat_registry.BeatRegistry()
        reg.register("rng.a", _record_rng(plugin_a.id), owner=plugin_a.id)
        reg.register("rng.b", _record_rng(plugin_b.id), owner=plugin_b.id)
        reg.rebuild((plugin_a.id, plugin_b.id))

        reg.run_character_beat(
            clock_beat_registry.CharacterBeat("0", 95, 100, 5)
        )
        self.assertEqual(
            rolls[plugin_a.id],
            contract.view(plugin_a.id).rng("tick", "0").randint(1, 10**9),
        )
        self.assertEqual(
            rolls[plugin_b.id],
            contract.view(plugin_b.id).rng("tick", "0").randint(1, 10**9),
        )
        self.assertNotEqual(rolls[plugin_a.id], rolls[plugin_b.id])
