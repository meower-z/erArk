"""
角色稀疏谓词索引插件（plugins.character_predicate_index）单元测试
==============================================================
验证清单发现、单谓词与分组登记校验、提交期增量维护（角色键/全局键/名册增删）、
空桶 core.DELETE 清理、Reset 重建、非持久化编码与注销清理。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import cast

from Script.Kernel import core
from Script.Modules.plugins import load_manifest
from Script.Modules.save_load import kernel_state
from plugins import character_predicate_index as cpi
from tests.fast.base import FastTestCase


def _make_state(
    chars: dict[str, dict[str, core.JSON]],
    global_data: dict[str, core.JSON] | None = None,
) -> core.GameState:
    c_mut = core.EMPTY_CHARACTERS.mutate()
    for who, data in chars.items():
        act = core.Action(who, core.idle.name, None, 10, 5)
        c_mut[who] = core.Character(act, core.frozen_data(data))
    gdata = core.frozen_data(global_data or {})
    return core.GameState(10, c_mut.finish(), gdata)


class CharacterPredicateIndexTest(FastTestCase):
    """覆盖 character_predicate_index 插件核心生命周期、增量维护与边界语义。"""

    def test_plugin_manifest_loads_cleanly_as_pure_python_plugin(self) -> None:
        """plugin.toml 作为纯 Python 领域无关插件可被清单系统正确解析。"""
        plugin_dir = Path(cpi.__file__).resolve().parent
        manifest = load_manifest(plugin_dir)
        self.assertEqual(manifest.id, "character_predicate_index")
        self.assertIsNone(manifest.rust)
        self.assertIsNotNone(manifest.python)
        assert manifest.python is not None
        self.assertEqual(
            manifest.python.package, "plugins.character_predicate_index"
        )

    def test_register_reset_incremental_delete_and_roster(self) -> None:
        """验证 Reset 全量重建、char_keys/global_keys/名册增量维护、空桶 DELETE 与不落盘。"""
        core.load((cpi,))
        with (
            cpi.register(
                "test.cpi.flagged",
                predicate=lambda _w, ch, _g: bool(ch.data.get("flag")),
                char_keys=("flag",),
                exclude_ids=("0",),
                order_key=int,
                owner=cpi.__name__,
            ) as h_flag,
            cpi.register(
                "test.cpi.above_threshold",
                predicate=lambda _w, ch, g: cast(int, ch.data.get("score", 0))
                >= cast(int, g.data.get("threshold", 10)),
                char_keys=("score",),
                global_keys=("threshold",),
                order_key=int,
                owner=cpi.__name__,
            ) as h_thr,
        ):
            self.assertTrue(h_flag.active)
            self.assertTrue(h_thr.active)

            raw_state = _make_state(
                {
                    "0": {"flag": True, "score": 15},
                    "2": {"flag": True, "score": 5},
                    "10": {"flag": False, "score": 12},
                },
                {"threshold": 10},
            )
            self.assertFalse(cpi.is_indexed(raw_state))
            self.assertIsNone(cpi.members(raw_state, "test.cpi.flagged"))
            self.assertEqual(
                cpi.active_members(raw_state, "test.cpi.flagged"), ("2",)
            )

            core.reset_state(raw_state)
            st = core.state()
            self.assertTrue(cpi.is_indexed(st))
            self.assertEqual(cpi.members(st, "test.cpi.flagged"), ("2",))
            self.assertEqual(
                cpi.members(st, "test.cpi.above_threshold"), ("0", "10")
            )

            encoded = kernel_state.encode(st)
            self.assertNotIn(cpi.INDEX_KEY, encoded["data"])
            self.assertNotIn(cpi.BUILT_KEY, encoded["data"])

            st2 = core.preview(
                st, (core.StateChange("10", "flag", False, True),)
            )
            self.assertEqual(cpi.members(st2, "test.cpi.flagged"), ("2", "10"))

            st3 = core.preview(
                st2,
                (
                    core.StateChange("2", "flag", True, False),
                    core.StateChange("10", "flag", True, False),
                ),
            )
            self.assertEqual(cpi.members(st3, "test.cpi.flagged"), ())
            buckets = core.index_value(st3, cpi.INDEX_KEY)
            assert isinstance(buckets, Mapping)
            self.assertNotIn("test.cpi.flagged", buckets)
            non_empty = cpi.non_empty_buckets(st3)
            assert non_empty is not None
            self.assertNotIn("test.cpi.flagged", non_empty)
            self.assertIn("test.cpi.above_threshold", non_empty)

            st4 = core.preview(
                st3, (core.StateChange(None, "threshold", 10, 20),)
            )
            self.assertEqual(cpi.members(st4, "test.cpi.above_threshold"), ())
            buckets4 = core.index_value(st4, cpi.INDEX_KEY)
            assert isinstance(buckets4, Mapping)
            self.assertNotIn("test.cpi.above_threshold", buckets4)

            st5 = core.preview(
                st4,
                (
                    core.AddCharacter(
                        "3", core.frozen_data({"flag": True, "score": 25})
                    ),
                ),
            )
            self.assertEqual(cpi.members(st5, "test.cpi.flagged"), ("3",))
            self.assertEqual(
                cpi.members(st5, "test.cpi.above_threshold"), ("3",)
            )

            st6 = core.preview(st5, (core.RemoveCharacter("3"),))
            self.assertEqual(cpi.members(st6, "test.cpi.flagged"), ())
            self.assertEqual(cpi.members(st6, "test.cpi.above_threshold"), ())

        self.assertFalse(h_flag.active)
        self.assertFalse(h_flag.unregister())
        self.assertEqual(cpi.members(core.state(), "test.cpi.flagged"), ())

    def test_register_group_coalesces_multi_predicate_updates(self) -> None:
        """register_group 可在单次多键提交中合并更新同组多个谓词并拒绝重复名。"""
        core.load((cpi,))
        handles = cpi.register_group(
            (
                cpi.PredicateSpec(
                    name="test.cpi.grp_a",
                    predicate=lambda _w, ch, _g: bool(ch.data.get("a")),
                    char_keys=("a",),
                    order_key=int,
                ),
                cpi.PredicateSpec(
                    name="test.cpi.grp_b",
                    predicate=lambda _w, ch, _g: bool(ch.data.get("b")),
                    char_keys=("b",),
                    order_key=int,
                ),
            ),
            owner=cpi.__name__,
        )
        try:
            with self.assertRaises(ValueError):
                cpi.register(
                    "test.cpi.grp_a",
                    predicate=lambda _w, _ch, _g: False,
                    char_keys=("a",),
                    owner=cpi.__name__,
                )
            core.reset_state(_make_state({"1": {"a": False, "b": False}}))
            st = core.state()
            self.assertEqual(cpi.members(st, "test.cpi.grp_a"), ())
            self.assertEqual(cpi.members(st, "test.cpi.grp_b"), ())
            st2 = core.preview(
                st,
                (
                    core.StateChange("1", "a", False, True),
                    core.StateChange("1", "b", False, True),
                ),
            )
            self.assertEqual(cpi.members(st2, "test.cpi.grp_a"), ("1",))
            self.assertEqual(cpi.members(st2, "test.cpi.grp_b"), ("1",))
        finally:
            for h in handles:
                h.unregister()

    def test_late_registration_and_reregistration_generation_isolation(
        self,
    ) -> None:
        """
        验证后登记谓词不误判为空桶且首笔提交补全存量成员，
        以及注销隐藏非空视图、同名重登不复读旧代次残留桶。
        """
        core.load((cpi,))
        core.reset_state(
            _make_state(
                {
                    "1": {"flag": True, "score": 1},
                    "2": {"flag": False, "score": 20},
                }
            )
        )
        base_st = core.state()
        self.assertTrue(cpi.is_indexed(base_st))

        with cpi.register(
            "test.cpi.late",
            predicate=lambda _w, ch, _g: bool(ch.data.get("flag")),
            char_keys=("flag",),
            order_key=int,
            owner=cpi.__name__,
        ) as h_first:
            self.assertFalse(cpi.is_indexed(base_st, "test.cpi.late"))
            self.assertIsNone(cpi.members(base_st, "test.cpi.late"))
            self.assertEqual(
                cpi.active_members(base_st, "test.cpi.late"), ("1",)
            )
            st_after = core.preview(
                base_st, (core.StateChange("2", "flag", False, True),)
            )
            self.assertTrue(cpi.is_indexed(st_after, "test.cpi.late"))
            self.assertEqual(cpi.members(st_after, "test.cpi.late"), ("1", "2"))
            non_empty = cpi.non_empty_buckets(st_after)
            assert non_empty is not None
            self.assertEqual(non_empty.get("test.cpi.late"), ("1", "2"))

        self.assertFalse(h_first.active)
        non_empty_after_unreg = cpi.non_empty_buckets(st_after)
        assert non_empty_after_unreg is not None
        self.assertNotIn("test.cpi.late", non_empty_after_unreg)

        with cpi.register(
            "test.cpi.late",
            predicate=lambda _w, ch, _g: cast(int, ch.data.get("score", 0))
            >= 10,
            char_keys=("score",),
            order_key=int,
            owner=cpi.__name__,
        ):
            self.assertFalse(cpi.is_indexed(st_after, "test.cpi.late"))
            self.assertIsNone(cpi.members(st_after, "test.cpi.late"))
            self.assertEqual(
                cpi.active_members(st_after, "test.cpi.late"), ("2",)
            )
            st_rebuilt = core.preview(
                st_after, (core.StateChange("1", "score", 1, 2),)
            )
            self.assertTrue(cpi.is_indexed(st_rebuilt, "test.cpi.late"))
            self.assertEqual(cpi.members(st_rebuilt, "test.cpi.late"), ("2",))

    def test_bare_string_keys_rejected_with_type_error(self) -> None:
        """char_keys / global_keys / exclude_ids 传入裸字符串或字节串时必须抛 TypeError。"""
        core.load((cpi,))
        with self.assertRaises(TypeError):
            cpi.register(
                "test.cpi.bad_ck",
                predicate=lambda _w, _ch, _g: False,
                char_keys="body.dirty",
                owner=cpi.__name__,
            )
        with self.assertRaises(TypeError):
            cpi.register(
                "test.cpi.bad_gk",
                predicate=lambda _w, _ch, _g: False,
                global_keys="world.key",
                owner=cpi.__name__,
            )
        with self.assertRaises(TypeError):
            cpi.register(
                "test.cpi.bad_excl",
                predicate=lambda _w, _ch, _g: False,
                exclude_ids="0",
                owner=cpi.__name__,
            )
