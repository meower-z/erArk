"""共享领域存储区分显式 None 与缺省键的回归测试"""

from __future__ import annotations

import contextlib
from collections.abc import Generator

from Script.Kernel import contract, core, schema
from Script.Modules.domains import _store, roster
from Script.Modules.save_load import plugin_migrations
from tests import kernel_data
from tests.fast.base import FastTestCase


class StoreExplicitNoneTest(FastTestCase):
    """验证 _store.has_table、_store.put 与边界判定对显式 None 的一致性"""

    @contextlib.contextmanager
    def _mounted(self, plugins: tuple[contract.Plugin, ...]) -> Generator[None]:
        prev = contract.active_plugins()
        self.world.reset()
        try:
            contract.mount_plugins(plugins)
            core.reset_world(
                core.World(schema.default_schema(), clock=core.world().clock)
            )
            yield
        finally:
            contract.mount_plugins(prev)
            self.world.reset()

    def _make_nullable_plugin(self, plugin_id: str) -> tuple[
        contract.Plugin,
        contract.GlobalField,
        contract.CharacterField,
        contract.CharacterField,
    ]:
        plugin = contract.Plugin(plugin_id)
        flag = plugin.global_field("flag", contract.ValueKind.TIME, 50)
        deadline = plugin.character_field(
            "deadline", contract.ValueKind.TIME, 100
        )
        mood = plugin.character_field(
            "mood",
            contract.ValueKind.ENUM,
            "calm",
            enum_values=("calm", "angry"),
        )
        return plugin, flag, deadline, mood

    def test_has_table_distinguishes_explicit_none_from_absent(self) -> None:
        """_store.has_table 与 ClaimContext.has_field 在全局、在编、离场与冷快照下均区分显式 None 与缺键"""
        demo, flag, deadline, mood = self._make_nullable_plugin("demo_has")
        active = (*contract.active_plugins(), demo)

        with self._mounted(active):
            self.world.chara(0, "博士")
            self.world.chara(1, "在编干员")
            self.world.chara(2, "离场干员")
            with kernel_data.scratch() as w:
                roster.remove(2)
                self.assertFalse(_store.has_table(None, flag.key))
                self.assertFalse(_store.has_table("1", deadline.key))
                self.assertFalse(_store.has_table("2", mood.key))

                _store.put(None, flag.key, None)
                _store.put("1", deadline.key, None)
                _store.put("2", mood.key, None)

                self.assertTrue(_store.has_table(None, flag.key))
                self.assertTrue(_store.has_table("1", deadline.key))
                self.assertTrue(_store.has_table("2", mood.key))
                self.assertIsNone(_store.stored_value(None, flag.key))
                self.assertIsNone(_store.stored_value("1", deadline.key))
                self.assertIsNone(_store.stored_value("2", mood.key))

                ctx = plugin_migrations.ClaimContext(w)
                self.assertTrue(ctx.has_field(flag))
                self.assertTrue(ctx.has_field(deadline, "1"))
                self.assertTrue(ctx.has_field(mood, "2"))
                self.assertFalse(ctx.has_field(mood, "1"))

                snap = core.live_state()
                self.assertTrue(_store.has_table(None, flag.key, snap))
                self.assertTrue(_store.has_table("1", deadline.key, snap))
                self.assertTrue(_store.has_table("2", mood.key, snap))
                self.assertFalse(_store.has_table("1", mood.key, snap))

    def test_put_overwrites_explicit_none_with_non_none_default(self) -> None:
        """写入非空默认值覆盖显式 None 时，全局、在编与离场路径均不误触发短路"""
        demo, flag, deadline, mood = self._make_nullable_plugin("demo_put")
        active = (*contract.active_plugins(), demo)

        with self._mounted(active):
            self.world.chara(0, "博士")
            self.world.chara(1, "在编干员")
            self.world.chara(2, "离场干员")
            with kernel_data.scratch() as w:
                roster.remove(2)
                _store.put(None, flag.key, None)
                _store.put("1", deadline.key, None)
                _store.put("2", mood.key, None)

                _store.put(None, flag.key, 50)
                _store.put("1", deadline.key, 100)
                _store.put("2", mood.key, "calm")

                self.assertEqual(_store.stored_value(None, flag.key), 50)
                self.assertEqual(_store.stored_value("1", deadline.key), 100)
                self.assertEqual(_store.stored_value("2", mood.key), "calm")
                roster.add(2)
                view = contract.ReadView(w)
                self.assertEqual(view.get(flag), 50)
                self.assertEqual(view.get(deadline, "1"), 100)
                self.assertEqual(view.get(mood, "2"), "calm")

    def test_absent_at_boundary_is_symmetric_for_explicit_none(self) -> None:
        """边界存有显式 None 时，absent_at_boundary 在编与离场返回一致"""
        demo, _flag, deadline, _mood = self._make_nullable_plugin("demo_sym")
        active = (*contract.active_plugins(), demo)

        with self._mounted(active):
            self.world.chara(0, "博士")
            self.world.chara(1, "在编干员")
            self.world.chara(2, "离场干员")
            with kernel_data.writing():
                roster.remove(2)
                _store.put("1", deadline.key, None)
                _store.put("2", deadline.key, None)
            self.assertFalse(_store.has_character("2"))
            self.assertTrue(_store.has_table("1", deadline.key))
            self.assertTrue(_store.has_table("2", deadline.key))
            self.assertEqual(
                _store.absent_at_boundary("1", deadline.key),
                _store.absent_at_boundary("2", deadline.key),
            )
