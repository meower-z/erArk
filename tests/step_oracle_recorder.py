# -*- coding: UTF-8 -*-
"""
每步轨迹预言机的无侵入录制器（StepOracleRecorder）
================================================
通过上下文管理器临时包装 core.step、已注册事件处理器、通知端口及（已加载时的）剧情口上/事件钩子，
不替换内置内核阶段本体，而是结合提交前后状态 (before, after) 推导行动开始/结束与时间推进原因；
在每次 core.step() 提交后记录一条 StepRecord，退出或异常时按逆序严格还原全部被包装函数。
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from tests.step_oracle_digest import (
    DigestCache,
    StepRecord,
    canonical_digest,
    rng_digest,
    value_digest,
)

if TYPE_CHECKING:
    from Script.Kernel import core


def _format_event_target(data: object) -> str:
    """把事件触发数据规整为稳定的短目标标识"""
    if data is None:
        return "global"
    if type(data) in (str, int, bool):
        return str(data)
    if isinstance(data, tuple) and data and type(data[0]) in (str, int):
        return str(data[0])
    return value_digest(data)[:12]


def _infer_step_cause(
    before_clock: int,
    before_actions: Mapping[str, core.Action],
    after: core.World,
) -> str:
    """由前后语义状态推断步骤原因（不替换内核内置本体，保留 Rust 原生热路径）"""
    from Script.Kernel import core as core_mod

    if after.clock != before_clock:
        return f"time_elapse:{before_clock}->{after.clock}"
    changed_actions: list[tuple[str, core.Action, core.Action]] = []
    for who in after.character_keys():
        act_after = after.action(who)
        act_before = before_actions.get(who)
        if act_before is None:
            continue
        if act_after != act_before:
            if not act_before.end_settled and act_after.end_settled:
                return f"action_end:{who}:{act_after.action_id}"
            changed_actions.append((who, act_before, act_after))
    for who, _act_before, act_after in changed_actions:
        if (
            act_after.status is core_mod.ActionStatus.IN_PROGRESS
            and not act_after.end_settled
        ):
            return f"action_start:{who}:{act_after.action_id}"
    if changed_actions:
        who, _act_before, act_after = changed_actions[0]
        return f"action_start:{who}:{act_after.action_id}"
    return "step"


class StepOracleRecorder:
    """
    上下文管理器：无侵入记录每次 core.step() 提交的状态摘要、RNG 摘要与通知标识。
    notices 收录本步触发的内核 core.Notice 端口（notice:<port>:<args_hash16>），
    及已加载剧情模块时的口上与事件文本标识（talk:<cid>:<id>、event_text:<cid>:<beh>:<id>）。
    退出时按逆序严格还原全部包装函数，不残留任何钩子或副作用。
    """

    def __init__(self, *, capture_states: bool = False) -> None:
        """初始化录制器；capture_states=True 时额外保留每步完整 GameState"""
        self.capture_states = capture_states
        self.records: list[StepRecord] = []
        self.states: list[core.GameState] = []
        self._active = False
        self._in_step = False
        self._step_cause: str | None = None
        self._step_reset = False
        self._step_notices: list[str] = []
        self._restores: list[Callable[[], None]] = []
        self._digest_cache: DigestCache | None = None

    def _is_notice_port(self, core_mod: Any, name: str) -> bool:
        """判断 hook_only 名称是否属于内核 Notice 通知端口"""
        if name.startswith("kernel.") or name.startswith("apply "):
            return False
        if name in core_mod._actions or name in core_mod._event_specs:
            return False
        if name.endswith(".end") and name[:-4] in core_mod._actions:
            return False
        if name.endswith(".trigger") and name[:-8] in core_mod._event_specs:
            return False
        return True

    def _wrap_body(
        self,
        core_mod: Any,
        name: str,
        wrapper_factory: Callable[[Callable[..., Any]], Callable[..., Any]],
    ) -> None:
        """临时包装 core._bodies[name] 并登记退出时的精确还原回调"""
        orig = core_mod._bodies[name]
        core_mod._bodies[name] = wrapper_factory(orig)

        def restore() -> None:
            core_mod._bodies[name] = orig

        self._restores.append(restore)

    def __enter__(self) -> StepOracleRecorder:
        """挂载每步提交与通知录制包装器"""
        from Script.Kernel import core

        if self._active:
            raise RuntimeError("StepOracleRecorder 不支持重复进入")
        self._active = True
        self._restores = []
        self._digest_cache = DigestCache()

        orig_step = core.step
        orig_reset = core.reset_state
        orig_reset_world = core.reset_world

        def wrapped_reset(
            new: core.GameState,
            why: Mapping[str, core.JSON] = core.EMPTY_DATA,
        ) -> None:
            if self._in_step:
                self._step_reset = True
            orig_reset(new, why)

        def restore_reset() -> None:
            core.reset_state = orig_reset

        core.reset_state = wrapped_reset
        self._restores.append(restore_reset)

        def wrapped_reset_world(
            incoming: core.World,
            why: Mapping[str, core.JSON] = core.EMPTY_DATA,
        ) -> None:
            if self._in_step:
                self._step_reset = True
            orig_reset_world(incoming, why)

        def restore_reset_world() -> None:
            core.reset_world = orig_reset_world

        core.reset_world = wrapped_reset_world
        self._restores.append(restore_reset_world)

        def wrap_cause(name: str, fmt: Callable[..., str]) -> None:
            def make_wrap(orig: Callable[..., Any]) -> Callable[..., Any]:
                def wrapped(*args: Any) -> Any:
                    if self._in_step and self._step_cause is None:
                        self._step_cause = fmt(*args)
                    return orig(*args)

                return wrapped

            self._wrap_body(core, name, make_wrap)

        for ev_name in tuple(core._event_specs):
            if ev_name in core._bodies:
                wrap_cause(
                    ev_name,
                    lambda data, n=ev_name: (
                        f"event:{n}:{_format_event_target(data)}"
                    ),
                )

        for port_name in sorted(core._hook_only):
            if port_name not in core._bodies or not self._is_notice_port(
                core, port_name
            ):
                continue

            def make_notice_wrap(
                orig: Callable[..., Any], name: str = port_name
            ) -> Callable[..., Any]:
                def wrapped(*args: object) -> Any:
                    if self._in_step:
                        self._step_notices.append(
                            f"notice:{name}:{value_digest(args)[:16]}"
                        )
                    return orig(*args)

                return wrapped

            self._wrap_body(core, port_name, make_notice_wrap)

        self._install_narrative_hooks()

        prev_world: core.World | None = None
        prev_snap: core.GameState | None = None
        prev_epoch = -1

        def wrapped_step() -> None:
            nonlocal prev_world, prev_snap, prev_epoch
            before_w = core.world()
            before_clock = before_w.clock
            before_actions = {
                who: before_w.action(who) for who in before_w.character_keys()
            }
            self._in_step = True
            self._step_cause = None
            self._step_reset = False
            self._step_notices = []
            try:
                orig_step()
            finally:
                self._in_step = False
            after_w = core.world()
            if prev_world is after_w and prev_snap is not None:
                after = after_w.incremental_snapshot(prev_snap, prev_epoch)
            else:
                after = after_w.snapshot_with_index()
            prev_world = after_w
            prev_snap = after
            prev_epoch = after_w.epoch
            clock, sub = core.instant()
            cause = self._step_cause
            if cause is None:
                cause = (
                    "reset"
                    if self._step_reset
                    else _infer_step_cause(
                        before_clock, before_actions, after_w
                    )
                )
            record = StepRecord(
                step=len(self.records),
                clock=clock,
                sub=sub,
                cause=cause,
                state_digest=canonical_digest(after, cache=self._digest_cache)[
                    :32
                ],
                rng_digest=rng_digest()[:32],
                notices=tuple(self._step_notices),
            )
            self.records.append(record)
            if self.capture_states:
                self.states.append(after)

        def restore_step() -> None:
            core.step = orig_step

        core.step = wrapped_step
        self._restores.append(restore_step)
        return self

    def _install_narrative_hooks(self) -> None:
        """若已加载剧情口上与事件文本模块，临时记录其非侵入性标识"""
        talk_mod: Any = sys.modules.get("Script.Design.talk")
        if talk_mod is not None and hasattr(talk_mod, "handle_talk_draw"):
            real_talk = talk_mod.handle_talk_draw

            def wrapped_talk(
                character_id: int,
                talk_text: str,
                now_talk_id: str,
                second_behavior_id: str = "",
                common_behavior_id: str | None = None,
                behavior_id: str | None = None,
            ) -> Any:
                if self._in_step:
                    talk_id = now_talk_id or common_behavior_id or ""
                    if talk_id:
                        suffix = (
                            f":{second_behavior_id}"
                            if second_behavior_id
                            else ""
                        )
                        self._step_notices.append(
                            f"talk:{character_id}:{talk_id}{suffix}"
                        )
                return real_talk(
                    character_id,
                    talk_text,
                    now_talk_id,
                    second_behavior_id,
                    common_behavior_id,
                    behavior_id,
                )

            def restore_talk() -> None:
                talk_mod.handle_talk_draw = real_talk

            talk_mod.handle_talk_draw = wrapped_talk
            self._restores.append(restore_talk)

        event_mod: Any = sys.modules.get("Script.Design.event")
        if event_mod is not None and hasattr(event_mod, "handle_event"):
            real_event = event_mod.handle_event
            from tests.kernel_project import activity

            def wrapped_event(
                character_id: int, *args: Any, **kwargs: Any
            ) -> Any:
                result = real_event(character_id, *args, **kwargs)
                if self._in_step:
                    event_id = getattr(result, "event_id", "")
                    if event_id:
                        beh_id = activity.behavior(character_id).behavior_id
                        self._step_notices.append(
                            f"event_text:{character_id}:{beh_id}:{event_id}"
                        )
                return result

            def restore_event() -> None:
                event_mod.handle_event = real_event

            event_mod.handle_event = wrapped_event
            self._restores.append(restore_event)

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        """按逆序还原全部被包装函数，保证退出后零残留钩子"""
        try:
            for restore in reversed(self._restores):
                restore()
        finally:
            self._restores = []
            self._digest_cache = None
            self._in_step = False
            self._active = False
