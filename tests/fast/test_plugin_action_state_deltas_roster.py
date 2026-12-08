"""
行动状态变动插件名册增删与提交差量一致性测试
============================================
验证 AddCharacter 与 RemoveCharacter 在实时提交、diff_commit、peek_action_deltas
以及 RustGameState 原生桥接接口之间对白名单属性变动保持完全一致。
"""

from __future__ import annotations

from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from plugins import action_state_deltas as asd
from plugins import narrative_stream_protocol as nsp
from plugins.action_state_deltas import _model
from tests.fast.kernel_toys import KernelTestCase, Toy, game

DP = asd.DeltaPair


class ActionStateDeltasRosterTest(KernelTestCase):
    """覆盖名册增删（AddCharacter / RemoveCharacter）的白名单差量追踪与一致性。"""

    def setUp(self) -> None:
        """初始化隔离的白名单与叙事流配置。"""
        super().setUp()
        self._reset_cfg()

    def tearDown(self) -> None:
        """清理白名单与叙事流配置。"""
        self._reset_cfg()
        super().tearDown()

    def _reset_cfg(self) -> None:
        asd.clear_whitelist()
        asd.set_visibility_predicate(None)
        asd.set_summary_stream(None)
        asd.set_summary_enabled(True)
        asd.set_summary_title("")

    def test_add_and_remove_character_match_peek_and_flush(self) -> None:
        """验证角色加入与移除触发实时变动窗口，并与 peek_action_deltas 和摘要冲刷一致。"""
        asd.register_attributes(char_keys=("hp", "mood"))
        stream = nsp.NarrativeStream()
        asd.set_summary_stream(stream)
        toy = Toy()
        effs = (
            core.AddCharacter(
                "charlie", {"hp": 80, "mood": "calm", "secret": 1}
            ),
            core.RemoveCharacter("bob"),
        )
        swap = toy.action("swap")(lambda a: effs)
        q: list[core.Action] = []

        @toy.input_hook(core.pick_next_action)
        def _pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
            return core.Intercept(q.pop(0)) if who == "alice" and q else (who,)

        s0 = game(
            0,
            {"alice": 0, "bob": 100},
            {"alice": {"hp": 100}, "bob": {"hp": 40, "secret": 2}},
        )
        peeked = asd.peek_action_deltas(s0, effs)

        core.load((toy.module, asd))
        core.reset_state(s0)
        q.append(core.new_action(swap, "alice", 5))
        core.step()
        st1 = core.state()
        live = asd.current_window(st1)
        self.assertEqual(live, peeked)
        self.assertEqual(live.affected_characters(), ("bob", "charlie"))
        self.assertEqual(live.char_delta("charlie", "hp"), DP(None, 80))
        self.assertEqual(live.char_delta("charlie", "mood"), DP(None, "calm"))
        self.assertIsNone(live.char_delta("charlie", "secret"))
        self.assertEqual(live.char_delta("bob", "hp"), DP(40, None))
        self.assertIsNone(live.char_delta("bob", "secret"))

        core.step()
        self.assertIsNone(core.value(core.state(), None, asd.WINDOW_KEY))
        summary = stream.flush().payloads[0]
        assert isinstance(summary, nsp.DeltaSummaryPayload)
        rows = [
            (e.target, e.attribute, e.before, e.after) for e in summary.entries
        ]
        self.assertEqual(
            rows,
            [
                ("bob", "hp", 40, None),
                ("charlie", "hp", None, 80),
                ("charlie", "mood", None, "calm"),
            ],
        )

    def test_rust_bridge_commit_state_handles_roster_touched(self) -> None:
        """验证 RustGameState 桥接函数按 roster_touched 追踪角色增删差量。"""
        rust: Any = _native.load_native()
        if rust is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")
        b0 = rust.RustCharacter(
            rust.RustAction("bob", "kernel.Idle", None, 0, 1), {"hp": 35}
        )
        c1 = rust.RustCharacter(
            rust.RustAction("charlie", "kernel.Idle", None, 0, 1), {"hp": 90}
        )
        r0 = rust.RustGameState(0, {"bob": b0}, {})
        r1 = rust.RustGameState(0, {"charlie": c1}, {})
        raw = rust.action_state_deltas_diff_commit_state(
            r0, r1, {}, (), ("hp",), (), ("bob", "charlie")
        )
        win = _model.decode_window(raw)
        self.assertEqual(win.char_delta("bob", "hp"), DP(35, None))
        self.assertEqual(win.char_delta("charlie", "hp"), DP(None, 90))
        r2 = rust.action_state_deltas_apply_commit_state(
            r0, r1, {}, (), ("hp",), (), ("bob", "charlie")
        )
        self.assertEqual(_model.decode_window(r2.data[asd.WINDOW_KEY]), win)

    def test_rust_state_bridge_and_malformed_window_errors(self) -> None:
        """验证原生 RustGameState 热路径接口、损坏窗口双后端报错及批量注册校验。"""
        with self.assertRaises(TypeError):
            asd.register_attributes(char_keys="hp")
        with self.assertRaises(ValueError):
            asd.register_attributes(
                char_keys=(asd.AttributeSpec("gold", asd.DeltaScope.GLOBAL),)
            )

        bad_windows: list[Any] = [
            42,
            {"chars": {}, "globals": {}, "extra": 1},
            {"chars": {}},
            {"globals": {}},
            {"chars": {"alice": {}}, "globals": {}},
            {"chars": {"alice": {"hp": (5, 5)}}, "globals": {}},
            {"chars": {"alice": {"hp": (5,)}}, "globals": {}},
            {"chars": {}, "globals": {asd.WINDOW_KEY: (1, 2)}},
        ]
        for patch_val in (_model._rust, None):
            with mock.patch.object(_model, "_rust", patch_val):
                for raw in bad_windows:
                    self.assertRaises(ValueError, _model.decode_window, raw)
                    self.assertRaises(
                        ValueError, _model.filter_raw_window, raw, ("alice",)
                    )

        rust: Any = _native.load_native()
        if rust is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")

        a0 = rust.RustCharacter(
            rust.RustAction("alice", "kernel.Idle", None, 0, 1), {"hp": 100}
        )
        a1 = rust.RustCharacter(
            rust.RustAction("alice", "kernel.Idle", None, 0, 1), {"hp": 80}
        )
        r0 = rust.RustGameState(0, {"alice": a0}, {"gold": 1})
        r1 = rust.RustGameState(0, {"alice": a1}, {"gold": 4})
        raw_win = rust.action_state_deltas_diff_commit_state(
            r0, r1, {"hp": ["alice"]}, ["gold"], ["hp"], ["gold"]
        )
        decoded = _model.decode_window(raw_win)
        self.assertEqual(decoded.char_delta("alice", "hp"), DP(100, 80))
        self.assertEqual(decoded.global_delta("gold"), DP(1, 4))
        r2 = rust.action_state_deltas_apply_commit_state(
            r0, r1, {"hp": ["alice"]}, ["gold"], ["hp"], ["gold"]
        )
        self.assertEqual(_model.decode_window(r2.data[asd.WINDOW_KEY]), decoded)
