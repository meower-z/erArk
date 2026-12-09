"""
对话注册表多标签饱和度与冷却追踪器（_saturation）
===============================================
将滑动窗口反重复历史、多标签衰减计算与冷却步数逻辑内聚于本模块，
确保仅在台词实际选中或发射时推进历史，卸载或重置时彻底清空暂态。
"""

from __future__ import annotations

from collections import deque

from plugins.dialogue_registry._models import DialogueEntry, SaturationPolicy


class SaturationTracker:
    """维护对话条目的滑动窗口历史、标签命中衰减与冷却步数状态。"""

    __slots__ = ("_emission_step", "_history", "_last_used_step", "_policy")

    def __init__(self, policy: SaturationPolicy | None = None) -> None:
        """使用指定或默认饱和度策略初始化空的历史追踪器。"""
        self._policy: SaturationPolicy = (
            SaturationPolicy() if policy is None else policy
        )
        self._history: deque[tuple[str, frozenset[str]]] = deque()
        self._last_used_step: dict[str, int] = {}
        self._emission_step: int = 0

    @property
    def emission_step(self) -> int:
        """返回自上次重置以来的已发射/选中总步数。"""
        return self._emission_step

    def set_policy(self, policy: SaturationPolicy) -> None:
        """更新饱和度策略并按新窗口长度截断既有历史队列。"""
        if not isinstance(policy, SaturationPolicy):
            raise TypeError(
                f"policy must be SaturationPolicy, got {type(policy).__name__}"
            )
        self._policy = policy
        if policy.recency_window == 0:
            self._history.clear()
        else:
            while len(self._history) > policy.recency_window:
                self._history.popleft()

    def reset(self) -> None:
        """清空滑窗历史、冷却记录与步数计数。"""
        self._history.clear()
        self._last_used_step.clear()
        self._emission_step = 0

    def is_on_cooldown(self, entry: DialogueEntry) -> bool:
        """判定指定条目当前是否仍在冷却步数窗口内。"""
        if entry.cooldown_steps <= 0:
            return False
        last = self._last_used_step.get(entry.entry_id)
        return (
            last is not None
            and (self._emission_step - last) < entry.cooldown_steps
        )

    def effective_weight(
        self, entry: DialogueEntry, base_weight: float
    ) -> float:
        """按冷却与滑窗内条目/多标签命中次数衰减基础权重，保留最低倍率下限。"""
        if base_weight <= 0.0 or self.is_on_cooldown(entry):
            return 0.0
        policy = self._policy
        if policy.recency_window == 0 or not self._history:
            return base_weight
        entry_hits = 0
        tag_hits = 0
        for past_id, past_tags in self._history:
            if past_id == entry.entry_id:
                entry_hits += 1
            if entry.tags and past_tags:
                tag_hits += len(entry.tags & past_tags)
        if entry_hits == 0 and tag_hits == 0:
            return base_weight
        raw_decay = (policy.entry_decay**entry_hits) * (
            policy.tag_decay**tag_hits
        )
        return base_weight * max(policy.min_weight_floor, raw_decay)

    def record(self, entry: DialogueEntry) -> None:
        """记录一条实际选中或发射的对话并推进步数与滑窗队列。"""
        self._emission_step += 1
        self._last_used_step[entry.entry_id] = self._emission_step
        if self._policy.recency_window > 0:
            self._history.append((entry.entry_id, entry.tags))
            while len(self._history) > self._policy.recency_window:
                self._history.popleft()
