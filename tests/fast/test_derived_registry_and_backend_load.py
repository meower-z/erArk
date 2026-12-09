"""
共享派生登记表、Reset 重建步骤与无界面后端加载顺序测试
====================================================
- 无界面子进程拦截全部 UI 与 Tk 模块后导入 backend_load_order 并 core.load(BACKEND_LOAD_ORDER)，
  验证零界面导入、scene.by_room 已随领域导入自动登记，且经 derived_registry.register_derived 登记的派生键
  在无界面编解码往返中正常跳过、剥离并重建。
- derived_registry 与 save_load.kernel_state 共用同一份派生状态登记表；working_buffer 的待提交写入与
  名册暂存查询返回只读快照，不跨键或跨缓冲区泄漏。
- save_load.reset 在 reconcile_roster_data 之后、settle_player_target 之前执行
  rebuild_derived，使派生重建总能读到已对齐的离场与名册数据。
"""

from collections.abc import Mapping
from typing import Any
from unittest import mock

from immutables import Map

from Script.Core import save_handle
from Script.Design import character_behavior
from Script.Kernel import core
from Script.Modules import backend_load_order, load_order
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import (
    actions,
    derived_registry,
    new_round_inherit_service,
)
from Script.Modules.save_load import kernel_state, reset
from plugins import working_buffer as working
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy
from tests.ui_free_subprocess import run_ui_free

HEADLESS_BACKEND_LOAD = """
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import roster, scene_state
from Script.Modules.gameplay_resolution import derived_registry
from Script.Modules.save_load import kernel_state, reset

core.load(backend_load_order.BACKEND_LOAD_ORDER)
payload["scene_by_room_registered"] = (
    derived_registry.derived_keys()
    == frozenset({roster.ACTIVE_INDEX, scene_state.BY_ROOM})
    and frozenset(kernel_state._derived)
    == frozenset({roster.ACTIVE_INDEX, scene_state.BY_ROOM})
)
payload["reset_is_last"] = backend_load_order.BACKEND_LOAD_ORDER[-1] is reset

def rebuild_summary(game: core.GameState) -> core.GameState:
    return core.with_index(game, "plugin.summary", len(game.characters))

derived_registry.register_derived("plugin.summary", rebuild_summary)
char = core.Character(
    core.Action("0", core.idle.name, None, 10, 1), core.EMPTY_DATA
)
state = core.GameState(
    10,
    core.EMPTY_CHARACTERS.set("0", char),
    core.frozen_data({"keep": 5}),
    core.frozen_data({"plugin.summary": 999}),
)
encoded = kernel_state.encode(state)
payload["omitted_on_encode"] = "plugin.summary" not in encoded["data"]
encoded["data"]["plugin.summary"] = "stale-disk"
decoded = kernel_state.decode(encoded, tagged=True)
payload["rebuilt_value"] = decoded.index.get("plugin.summary")
payload["stripped_from_data"] = "plugin.summary" not in decoded.data
payload["kept_value"] = decoded.data.get("keep")
"""
""" 无界面子进程脚本：载入无界面后端模块并验证派生键登记与编解码往返 """


class DerivedRegistryAndBackendLoadTest(FastTestCase):
    """共享派生登记表、工作集只读暂存自省、Reset 重建顺序与无界面后端加载测试"""

    def test_headless_backend_load_order_without_tk(self) -> None:
        """无界面子进程可完整载入 BACKEND_LOAD_ORDER 而不触发任何 Tk/UI 导入"""
        child = run_ui_free(HEADLESS_BACKEND_LOAD)
        self.assertEqual(child.attempted, [])
        self.assertEqual(child.loaded, [])
        self.assertEqual(
            child.payload,
            {
                "scene_by_room_registered": True,
                "reset_is_last": True,
                "omitted_on_encode": True,
                "rebuilt_value": 1,
                "stripped_from_data": True,
                "kept_value": 5,
            },
        )

    def test_load_order_composes_backend_load_order_in_exact_order(
        self,
    ) -> None:
        """完整 LOAD_ORDER 保持内外两段后端顺序，剔除 tk_ui 后与 BACKEND_LOAD_ORDER 完全一致"""
        inner = backend_load_order.INNER_BACKEND_ORDER
        outer = backend_load_order.OUTER_BACKEND_ORDER
        full = load_order.LOAD_ORDER
        self.assertEqual(full[: len(inner)], inner)
        self.assertEqual(full[-len(outer) :], outer)
        backend_only = tuple(
            mod
            for mod in full
            if not mod.__name__.startswith("Script.Modules.tk_ui.")
        )
        self.assertEqual(backend_only, backend_load_order.BACKEND_LOAD_ORDER)

    def test_working_and_codec_share_derived_registry_round_trip(self) -> None:
        """working 与 kernel_state 共用同一派生索引登记表，game.index 天然不落盘，解码剥离旧 data 残留并按序重建"""
        order: list[str] = []

        def build_a(game: core.GameState) -> core.GameState:
            order.append("a")
            return core.with_index(game, "p.a", len(game.characters))

        def build_b(game: core.GameState) -> core.GameState:
            order.append("b")
            return core.with_index(game, "p.b", game.index.get("p.a"))

        with mock.patch.dict(derived_registry._derived, {}, clear=True):
            self.assertEqual(derived_registry.derived_keys(), frozenset())
            derived_registry.register_derived("p.drop")
            derived_registry.register_derived("p.a", build_a)
            kernel_state.register_derived("p.b", build_b)
            self.assertEqual(
                derived_registry.derived_keys(),
                frozenset({"p.drop", "p.a", "p.b"}),
            )
            self.assertIs(kernel_state._derived, derived_registry._derived)

            base = core.GameState(
                20,
                Map(
                    {
                        "0": core.Character(
                            core.Action("0", core.idle.name, None, 20, 1),
                            core.EMPTY_DATA,
                        )
                    }
                ),
                core.frozen_data({"keep": "ok"}),
                core.frozen_data({"p.drop": 1, "p.a": 99, "p.b": 99}),
            )
            encoded = kernel_state.encode(base)
            for key in ("p.drop", "p.a", "p.b"):
                self.assertNotIn(key, encoded["data"])
            encoded["data"]["p.drop"] = "dirty"
            encoded["data"]["p.a"] = "dirty"
            decoded = kernel_state.decode(encoded, tagged=True)

        self.assertEqual(order, ["a", "b"])
        self.assertEqual(decoded.data.get("keep"), "ok")
        self.assertNotIn("p.drop", decoded.data)
        self.assertNotIn("p.a", decoded.data)
        self.assertNotIn("p.drop", decoded.index)
        self.assertEqual(decoded.index.get("p.a"), 1)
        self.assertEqual(decoded.index.get("p.b"), 1)

    def test_working_pending_introspection_is_readonly_and_scoped(self) -> None:
        """working.pending_values 与 pending_roster 返回只读暂存快照且不跨键或跨缓冲区泄漏"""
        self.enterContext(mock.patch.dict(working._keys))
        toy = Toy()
        k1 = toy.name("k1")
        k2 = toy.name("k2")
        working.register(k1, 0)
        working.register(k2, 0)

        base = core.GameState(
            0,
            Map(
                {
                    "1": core.Character(
                        core.Action("1", core.idle.name, None, 0, 1),
                        core.EMPTY_DATA,
                    )
                }
            ),
            core.EMPTY_DATA,
        )
        with working.based_on(base):
            self.assertEqual(dict(working.pending_values(k1)), {})
            self.assertEqual(dict(working.pending_roster()), {})

            working.put("1", k1, 42)
            working.put(None, k1, 7)
            working.add_character("2")
            working.remove_character("1")

            pv = working.pending_values(k1)
            pr = working.pending_roster()
            self.assertEqual(dict(pv), {"1": 42, None: 7})
            self.assertEqual(dict(working.pending_values(k2)), {})
            self.assertEqual(dict(pr), {"2": True, "1": False})

            bad_pv: Any = pv
            bad_pr: Any = pr
            with self.assertRaises(TypeError):
                bad_pv["1"] = 99
            with self.assertRaises(TypeError):
                bad_pr["2"] = False

        with working.based_on(base):
            self.assertEqual(dict(working.pending_values(k1)), {})
            self.assertEqual(dict(working.pending_roster()), {})

    def test_reset_rebuilds_derived_after_reconcile_and_before_settle_target(
        self,
    ) -> None:
        """sync_character_location 与 rebuild_derived 依次在 reconcile_roster_data 之后、settle_player_target 之前执行"""
        names = [step.name for step in reset.STEPS]
        rec_idx = names.index("reconcile_roster_data")
        sync_idx = names.index("sync_character_location")
        reb_idx = names.index("rebuild_derived")
        settle_idx = names.index("settle_player_target")
        self.assertEqual(sync_idx, rec_idx + 1)
        self.assertEqual(reb_idx, sync_idx + 1)
        self.assertEqual(settle_idx, reb_idx + 1)
        self.assertEqual(
            reset.STEPS[reb_idx].causes,
            frozenset({"load", "new_round", "new_game"}),
        )

        trace: list[str] = []
        seen_at_settle: list[core.JSON] = []

        def rebuild_demo(game: core.GameState) -> core.GameState:
            trace.append("rebuild_derived")
            char_val = (
                core.value(game, "1", "demo.val")
                if "1" in game.characters
                else None
            )
            offstage = game.data.get(working.OFFSTAGE)
            in_offstage = isinstance(offstage, Mapping) and "1" in offstage
            self.assertFalse(in_offstage)
            return core.with_index(game, "demo.derived", char_val)

        def fake_settle_target() -> None:
            trace.append("settle_player_target")
            seen_at_settle.append(
                core.index_value(working._reading().game(), "demo.derived")
            )

        self.enterContext(
            mock.patch.dict(derived_registry._derived, {}, clear=True)
        )
        derived_registry.register_derived("demo.derived", rebuild_demo)
        for mod, attr, fn in (
            (save_handle, "install_save", lambda *_a: None),
            (save_handle, "exact_stats", lambda *_a: None),
            (actions, "project", lambda g: g),
            (new_round_inherit_service, "build", lambda *_a: None),
            (character_behavior, "settle_player_target", fake_settle_target),
        ):
            self.enterContext(mock.patch.object(mod, attr, fn))
        core.load(load_order.LOAD_ORDER)

        record: core.JSON = {
            "name": "测试",
            "sex": 0,
            "talk_size": 0,
            "text_color": "",
            "birthday": (1, 1, 1),
            "adv": 0,
            "profession": 0,
            "race": 0,
            "token_text": "",
        }
        incoming = core.GameState(
            100,
            Map(
                {
                    "1": core.Character(
                        core.Action("1", core.idle.name, None, 100, 1),
                        core.EMPTY_DATA,
                    )
                }
            ),
            core.frozen_data(
                {
                    identity.KEY: {"1": record},
                    working.OFFSTAGE: {"1": {"demo.val": "reconciled"}},
                }
            ),
        )
        core.reset_state(incoming, {"cause": "load", "save": "1"})
        self.assertEqual(trace, ["rebuild_derived", "settle_player_target"])
        self.assertEqual(seen_at_settle, ["reconciled"])
        self.assertEqual(
            core.index_value(core.state(), "demo.derived"), "reconciled"
        )

        for cause, why, expect_run in (
            ("new_game", {"cause": "new_game"}, True),
            ("new_round", {"cause": "new_round", "inherit": {}}, True),
            ("boot", {"cause": "boot"}, False),
        ):
            with self.subTest(cause=cause):
                trace.clear()
                core.reset_state(core.GameState(100), why)
                self.assertEqual("rebuild_derived" in trace, expect_run)
