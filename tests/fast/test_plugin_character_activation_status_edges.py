"""
角色在场/激活状态插件边界与回归测试
==================================
验证合前评审定位的边界场景：
- 休眠角色对 @core.rule 独占键调用 translate_write 时与活跃角色同样报 RuntimeError；
- 休眠角色执行 translate_change 期间临时快照严格满足单点存留不变量，且保留目标规则对全局数据、
  其他角色与派生索引的合法副作用，并在规则移除目标角色时显式报 RuntimeError；
- Rust 与纯 Python 离场字段旧值比对在 list/tuple 与非 JSON 对象上与内核 StateChange 完全一致。
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from unittest import mock

from Script.Kernel import core
from plugins import character_activation_status as cas
from plugins.character_activation_status import _ops as cas_ops
from tests.fast.kernel_toys import KernelTestCase, Toy


def _state(
    active: dict[str, dict[str, core.JSON]],
    offstage: dict[str, dict[str, core.JSON]] | None = None,
) -> core.GameState:
    """构造含指定活跃与休眠角色的测试 GameState。"""
    chars = core.EMPTY_CHARACTERS
    for who, payload in active.items():
        act = core.Action(
            who,
            core.idle.name,
            None,
            0,
            0,
            core.ActionStatus.FINISHED,
            None,
            True,
        )
        chars = chars.set(who, core.Character(act, core.frozen_data(payload)))
    data = core.EMPTY_DATA
    if offstage is not None:
        data = core.frozen_data({cas.OFFSTAGE_KEY: offstage})
    return core.GameState(clock=0, characters=chars, data=data)


class PluginCharacterActivationStatusEdgesTest(KernelTestCase):
    """验证离场规则归属守卫、临时预览不变量、副作用保真与旧值校验一致性。"""

    def test_translate_write_rejects_rule_owned_key_for_hibernated(
        self,
    ) -> None:
        """休眠角色对 @core.rule 独占键调用 translate_write 必须与活跃角色同样报 RuntimeError。"""
        owner = Toy()
        guarded = owner.name("guarded")

        @owner.rule("guarded")
        def apply_guarded(
            game: core.GameState, change: core.Change
        ) -> core.GameState:
            return core.with_value(game, change.who, change.key, change.operand)

        core.load([cas, owner.module])
        core.reset_state(_state({"1": {guarded: 1}}, {"5": {guarded: 2}}))
        s0 = core.state()

        with self.assertRaisesRegex(
            RuntimeError, "changes only by its owner's rule"
        ):
            core.preview(s0, cas.translate_write(s0, "1", guarded, 1, 9))
        with self.assertRaisesRegex(
            RuntimeError, "changes only by its owner's rule"
        ):
            core.preview(s0, cas.translate_write(s0, "5", guarded, 2, 9))

    def test_offstage_change_preserves_invariant_side_effects_and_guards_removal(
        self,
    ) -> None:
        """休眠角色执行 translate_change 期间满足单点不变量、保留全局/他人/索引更新并拦截删人。"""
        owner = Toy()
        sync_key = owner.name("sync")
        drop_key = owner.name("drop")
        observed: list[cas.ActivationStatus] = []

        @owner.rule("sync")
        def apply_sync(
            game: core.GameState, change: core.Change
        ) -> core.GameState:
            assert change.who is not None
            cas.check_single_location_invariant(game)
            observed.append(cas.status_of(game, change.who))
            step1 = core.with_value(
                game, change.who, change.key, change.operand
            )
            step2 = core.with_value(step1, None, "global_mark", "synced")
            step3 = core.with_value(step2, "1", "peer_mark", "touched")
            return core.with_index(step3, "custom.idx", ("ok",))

        @owner.rule("drop")
        def apply_drop(
            game: core.GameState, change: core.Change
        ) -> core.GameState:
            assert change.who is not None
            return core.GameState(
                game.clock,
                game.characters.delete(change.who),
                game.data,
                game.index,
            )

        core.load([cas, owner.module])
        core.reset_state(_state({"1": {}}, {"5": {sync_key: 0}}))
        s0 = core.state()

        s1 = core.preview(
            s0, cas.translate_change(s0, "5", sync_key, "set", 42)
        )
        cas.check_single_location_invariant(s1)
        self.assertEqual(observed, [cas.ActivationStatus.ACTIVE])
        self.assertTrue(cas.is_hibernated(s1, "5"))
        self.assertEqual(cas.read_field(s1, "5", sync_key), 42)
        self.assertEqual(s1.data.get("global_mark"), "synced")
        self.assertEqual(cas.read_field(s1, "1", "peer_mark"), "touched")
        self.assertEqual(s1.index.get("custom.idx"), ("ok",))
        self.assertEqual(cas.active_characters(s1), ("1",))

        with self.assertRaisesRegex(RuntimeError, "removed character"):
            core.preview(s1, cas.translate_change(s1, "5", drop_key, "rm", 1))

    def test_offstage_old_value_validation_matches_state_change_semantics(
        self,
    ) -> None:
        """Rust 与纯 Python 路径在 list 匹配 tuple、非 JSON 旧值与普通 dict 映射上与 StateChange 一致。"""
        base = _state(
            {"1": {"tags": ("a", "b"), "meta": {"k": 1}}},
            {"5": {"tags": ("a", "b"), "meta": {"k": 1}}},
        )
        for use_rust in (True, False):
            ctx = (
                nullcontext()
                if use_rust
                else mock.patch.object(cas_ops, "_rust", None)
            )
            with self.subTest(use_rust=use_rust), ctx:
                core.load([cas])
                core.reset_state(base)
                s0 = core.state()
                for who in ("1", "5"):
                    bad_list: Any = ["a", "b"]
                    with self.assertRaises(RuntimeError):
                        core.preview(
                            s0,
                            cas.translate_write(
                                s0, who, "tags", bad_list, ("c",)
                            ),
                        )
                    bad_old: Any = object()
                    with self.assertRaises(RuntimeError):
                        core.preview(
                            s0,
                            cas.translate_write(
                                s0, who, "tags", bad_old, ("c",)
                            ),
                        )
                    s_ok = core.preview(
                        s0,
                        cas.translate_write(
                            s0, who, "meta", {"k": 1}, {"k": 2}
                        ),
                    )
                    self.assertEqual(
                        cas.read_field(s_ok, who, "meta"),
                        core.frozen_data({"k": 2}),
                    )
