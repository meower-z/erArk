"""
行动选择器核心表与固定阶段调度实现
==================================
纯 Python 实现，按固定阶段顺序自上而下决策（无优先级数字、无偏序拓扑求解）：
1. forced_takeover -> 2. partner_hold -> 3. ongoing_continuation ->
4. player_choice（主角）或 npc_choice（非主角）-> 回退内核默认 1 分钟 kernel.Idle；
选定后无条件按载入顺序通知全部 on_picked 只读观察者。
同阶段按插件载入逆序（后载入覆盖先载入、同模块后登记优先），未载入模块绝不运行。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from Script.Kernel import core

PLUGIN_ID = "action_picker"
""" 插件逻辑标识 """

FORCED_TAKEOVER: Literal["forced_takeover"] = "forced_takeover"
""" 阶段 1：强制接管（晕厥、昏迷、术式中断等物理/精神强制状态），首命中即止 """

PARTNER_HOLD: Literal["partner_hold"] = "partner_hold"
""" 阶段 2：双人锁定维持，首命中即止 """

ONGOING_CONTINUATION: Literal["ongoing_continuation"] = "ongoing_continuation"
""" 阶段 3：多步行动续行（如步行续行），首命中即止 """

PLAYER_CHOICE: Literal["player_choice"] = "player_choice"
""" 阶段 4a：主角自由选择通道，仅当 is_protagonist(game, who) 为真时执行 """

NPC_CHOICE: Literal["npc_choice"] = "npc_choice"
""" 阶段 4b：NPC 自由选择通道，仅当 is_protagonist(game, who) 为假时执行 """

FALLBACK: Literal["fallback"] = "fallback"
""" 回退阶段名：全部决策阶段均未返回行动时回退至内核默认 1 分钟 kernel.Idle """

ON_PICKED: Literal["on_picked"] = "on_picked"
""" 选定后只读观察者阶段名，任何阶段胜出（含回退）后均全部运行，不被首命中吞掉 """

type PickStage = Literal[
    "forced_takeover",
    "partner_hold",
    "ongoing_continuation",
    "player_choice",
    "npc_choice",
]
type PickOutcomeStage = Literal[
    "forced_takeover",
    "partner_hold",
    "ongoing_continuation",
    "player_choice",
    "npc_choice",
    "fallback",
]
type PickHandler = Callable[[core.GameState, str], core.Action | None]
type PickObserver = Callable[
    [core.GameState, str, core.Action, PickOutcomeStage], None
]
type ProtagonistPredicate = Callable[[core.GameState, str], bool]

DECISION_STAGES: tuple[PickStage, ...] = (
    FORCED_TAKEOVER,
    PARTNER_HOLD,
    ONGOING_CONTINUATION,
    PLAYER_CHOICE,
    NPC_CHOICE,
)
""" 全部决策阶段名（按固定自上而下顺序排列） """

_EARLY_STAGES: tuple[PickStage, ...] = (
    FORCED_TAKEOVER,
    PARTNER_HOLD,
    ONGOING_CONTINUATION,
)
_VALID_STAGES: frozenset[str] = frozenset(DECISION_STAGES)


@dataclass(frozen=True, slots=True)
class _Entry[F]:
    """记录单个已登记回调及其归属模块与可读名称。"""

    module: str
    name: str
    fn: F


@dataclass(frozen=True, slots=True)
class PickDecision:
    """只读决策解释结果，供测试与调试观测命中阶段、归属模块与检查轨迹。"""

    action: core.Action
    stage: PickOutcomeStage
    module: str | None
    handler_name: str | None
    is_protagonist: bool | None
    protagonist_module: str | None
    checked: tuple[tuple[PickStage, str, str], ...]


def _extract_entry[F](fn: F, *, kind: str) -> _Entry[F]:
    if not callable(fn):
        raise TypeError(f"{kind} must be callable, got {type(fn).__name__}")
    module = getattr(fn, "__module__", None)
    if not isinstance(module, str) or not module:
        raise ValueError(f"{kind} must define a non-empty __module__")
    name = (
        getattr(fn, "__qualname__", None)
        or getattr(fn, "__name__", None)
        or repr(fn)
    )
    return _Entry(module=module, name=str(name), fn=fn)


def _dedup_append[F](bucket: list[_Entry[F]], entry: _Entry[F]) -> None:
    for idx, existing in enumerate(bucket):
        if existing.fn is entry.fn:
            bucket.pop(idx)
            break
    bucket.append(entry)


def _validate_action(
    result: object,
    who: str,
    stage: PickStage,
    entry: _Entry[PickHandler],
) -> core.Action:
    if not isinstance(result, core.Action):
        raise TypeError(
            f"action_picker stage {stage!r} handler "
            f"{entry.module}.{entry.name} returned "
            f"{type(result).__name__}, expected Action or None"
        )
    if result.who != who:
        raise ValueError(
            f"action_picker stage {stage!r} handler "
            f"{entry.module}.{entry.name} returned action for "
            f"{result.who!r}, expected {who!r}"
        )
    return result


class ActionPicker:
    """纯 Python 行动选择门控表，按载入插件集合编排固定阶段与只读观察者。"""

    def __init__(self) -> None:
        """初始化空的阶段处理器表、主角判定表、观察者表与已编译活跃缓存。"""
        self._stages: dict[PickStage, dict[str, list[_Entry[PickHandler]]]] = {
            stage: {} for stage in DECISION_STAGES
        }
        self._observers: dict[str, list[_Entry[PickObserver]]] = {}
        self._protagonist_checks: dict[
            str, list[_Entry[ProtagonistPredicate]]
        ] = {}
        self._compiled_for: tuple[str, ...] | None = None
        self._active_stages: dict[
            PickStage, tuple[_Entry[PickHandler], ...]
        ] = {stage: () for stage in DECISION_STAGES}
        self._active_observers: tuple[_Entry[PickObserver], ...] = ()
        self._active_protagonist: _Entry[ProtagonistPredicate] | None = None

    def register(self, stage: PickStage, fn: PickHandler) -> PickHandler:
        """在指定决策阶段登记处理器并记录其定义模块，返回原函数。"""
        if stage not in _VALID_STAGES:
            raise ValueError(
                f"unknown action_picker stage {stage!r}; "
                f"expected one of {DECISION_STAGES}"
            )
        entry = _extract_entry(fn, kind=f"stage {stage!r} handler")
        bucket = self._stages[stage].setdefault(entry.module, [])
        _dedup_append(bucket, entry)
        self._compiled_for = None
        return fn

    def register_observer(self, fn: PickObserver) -> PickObserver:
        """登记选定后只读观察者并记录其定义模块，返回原函数。"""
        entry = _extract_entry(fn, kind="on_picked observer")
        bucket = self._observers.setdefault(entry.module, [])
        _dedup_append(bucket, entry)
        self._compiled_for = None
        return fn

    def register_protagonist_check(
        self, fn: ProtagonistPredicate
    ) -> ProtagonistPredicate:
        """登记主角判定谓词并记录其定义模块（同模块后登记优先），返回原函数。"""
        entry = _extract_entry(fn, kind="protagonist predicate")
        bucket = self._protagonist_checks.setdefault(entry.module, [])
        _dedup_append(bucket, entry)
        self._compiled_for = None
        return fn

    def set_protagonist_predicate(
        self, fn: ProtagonistPredicate
    ) -> ProtagonistPredicate:
        """为 fn.__module__ 设置唯一主角判定谓词（替换同模块旧谓词），返回原函数。"""
        entry = _extract_entry(fn, kind="protagonist predicate")
        self._protagonist_checks[entry.module] = [entry]
        self._compiled_for = None
        return fn

    def sync_loaded(self, plugins: tuple[str, ...]) -> None:
        """按当前已载入插件模块元组重编活跃阶段表、主角判定与观察者列表。"""
        reverse_modules: list[str] = []
        seen_rev: set[str] = set()
        for module in reversed(plugins):
            if module not in seen_rev:
                seen_rev.add(module)
                reverse_modules.append(module)

        forward_modules: list[str] = []
        seen_fwd: set[str] = set()
        for module in plugins:
            if module not in seen_fwd:
                seen_fwd.add(module)
                forward_modules.append(module)

        for stage in DECISION_STAGES:
            by_mod = self._stages[stage]
            compiled: list[_Entry[PickHandler]] = []
            for module in reverse_modules:
                entries = by_mod.get(module)
                if entries:
                    compiled.extend(reversed(entries))
            self._active_stages[stage] = tuple(compiled)

        observers: list[_Entry[PickObserver]] = []
        for module in forward_modules:
            obs_entries = self._observers.get(module)
            if obs_entries:
                observers.extend(obs_entries)
        self._active_observers = tuple(observers)

        active_pc: _Entry[ProtagonistPredicate] | None = None
        for module in reverse_modules:
            pc_entries = self._protagonist_checks.get(module)
            if pc_entries:
                active_pc = pc_entries[-1]
                break
        self._active_protagonist = active_pc
        self._compiled_for = plugins

    def clear_compiled(self) -> None:
        """清空当前已编译的活跃缓存（卸载门控插件时调用）。"""
        self._compiled_for = None
        for stage in DECISION_STAGES:
            self._active_stages[stage] = ()
        self._active_observers = ()
        self._active_protagonist = None

    def _ensure_synced(self, plugins: tuple[str, ...]) -> None:
        if self._compiled_for != plugins:
            self.sync_loaded(plugins)

    def active_handlers(
        self, stage: PickStage, plugins: tuple[str, ...]
    ) -> tuple[PickHandler, ...]:
        """返回指定阶段在 plugins 载入顺序下活跃的处理器元组（按执行顺序）。"""
        if stage not in _VALID_STAGES:
            raise ValueError(
                f"unknown action_picker stage {stage!r}; "
                f"expected one of {DECISION_STAGES}"
            )
        self._ensure_synced(plugins)
        return tuple(entry.fn for entry in self._active_stages[stage])

    def active_observers(
        self, plugins: tuple[str, ...]
    ) -> tuple[PickObserver, ...]:
        """返回在 plugins 载入顺序下活跃的选定后观察者元组（按执行顺序）。"""
        self._ensure_synced(plugins)
        return tuple(entry.fn for entry in self._active_observers)

    def _eval_protagonist(
        self, game: core.GameState, who: str
    ) -> tuple[bool, str | None]:
        entry = self._active_protagonist
        if entry is None:
            return False, None
        flag = entry.fn(game, who)
        if not isinstance(flag, bool):
            raise TypeError(
                f"protagonist predicate {entry.module}.{entry.name} "
                f"returned {type(flag).__name__}, expected bool"
            )
        return flag, entry.module

    def is_protagonist(
        self, game: core.GameState, who: str, plugins: tuple[str, ...]
    ) -> bool:
        """使用当前活跃的主角判定谓词判断 who 是否为主角，无活跃谓词时返回 False。"""
        self._ensure_synced(plugins)
        flag, _ = self._eval_protagonist(game, who)
        return flag

    def pick_stage(
        self, game: core.GameState, who: str, plugins: tuple[str, ...]
    ) -> tuple[core.Action, PickStage] | None:
        """自上而下执行固定决策阶段，命中返回 (Action, stage)，未命中返回 None。"""
        self._ensure_synced(plugins)
        for stage in _EARLY_STAGES:
            for entry in self._active_stages[stage]:
                result = entry.fn(game, who)
                if result is not None:
                    return _validate_action(result, who, stage, entry), stage

        is_pc, _ = self._eval_protagonist(game, who)
        channel: PickStage = PLAYER_CHOICE if is_pc else NPC_CHOICE
        for entry in self._active_stages[channel]:
            result = entry.fn(game, who)
            if result is not None:
                return _validate_action(result, who, channel, entry), channel
        return None

    def notify_observers(
        self,
        game: core.GameState,
        who: str,
        action: core.Action,
        stage: PickOutcomeStage,
        plugins: tuple[str, ...],
    ) -> None:
        """按载入顺序通知全部活跃的 on_picked 只读观察者。"""
        self._ensure_synced(plugins)
        for entry in self._active_observers:
            entry.fn(game, who, action, stage)

    def explain_pick(
        self, game: core.GameState, who: str, plugins: tuple[str, ...]
    ) -> PickDecision:
        """纯只读执行一次完整决策流水线并返回含检查轨迹的 PickDecision，不通知观察者。"""
        self._ensure_synced(plugins)
        checked: list[tuple[PickStage, str, str]] = []
        for stage in _EARLY_STAGES:
            for entry in self._active_stages[stage]:
                checked.append((stage, entry.module, entry.name))
                result = entry.fn(game, who)
                if result is not None:
                    action = _validate_action(result, who, stage, entry)
                    return PickDecision(
                        action=action,
                        stage=stage,
                        module=entry.module,
                        handler_name=entry.name,
                        is_protagonist=None,
                        protagonist_module=None,
                        checked=tuple(checked),
                    )

        is_pc, pc_module = self._eval_protagonist(game, who)
        channel: PickStage = PLAYER_CHOICE if is_pc else NPC_CHOICE
        for entry in self._active_stages[channel]:
            checked.append((channel, entry.module, entry.name))
            result = entry.fn(game, who)
            if result is not None:
                action = _validate_action(result, who, channel, entry)
                return PickDecision(
                    action=action,
                    stage=channel,
                    module=entry.module,
                    handler_name=entry.name,
                    is_protagonist=is_pc,
                    protagonist_module=pc_module,
                    checked=tuple(checked),
                )

        fallback_action = core.Action(who, core.idle.name, None, game.clock, 1)
        return PickDecision(
            action=fallback_action,
            stage=FALLBACK,
            module=None,
            handler_name=None,
            is_protagonist=is_pc,
            protagonist_module=pc_module,
            checked=tuple(checked),
        )

    def preview_pick(
        self, game: core.GameState, who: str, plugins: tuple[str, ...]
    ) -> core.Action:
        """纯只读预览将要选出的行动（无命中时返回 1 分钟 kernel.Idle），不通知观察者。"""
        return self.explain_pick(game, who, plugins).action
