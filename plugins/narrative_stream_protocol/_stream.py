"""
叙事流缓冲与会话协议核心模块
============================
提供 NarrativeStream 协议实例：
- 在同行动/作用域内缓冲所有结构化叙事载荷，冲刷时保持主叙事顺序并将里程碑后置；
- 嵌套作用域正常退出归并到外层，异常退出仅回滚该层未冲刷片段；
- 模态提问前自动冲刷已缓冲叙事文本，并按生效提问校验前端返回值；
- 通过 flush_hook 与 ask_modal_hook 两个独立洋葱钩子点实现依赖倒置，
  无前端挂载时默认静默丢弃冲刷载荷并返回模态提问的 default_answer。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from plugins.narrative_stream_protocol._hooks import OnionHookPoint
from plugins.narrative_stream_protocol._modal import ModalPrompt
from plugins.narrative_stream_protocol._payloads import (
    PAYLOAD_TYPES,
    NarrativeBatch,
    NarrativePayload,
    order_payloads,
)


def _default_flush(batch: NarrativeBatch) -> NarrativeBatch:
    return batch


def _default_ask_modal[T](prompt: ModalPrompt[T]) -> T:
    return prompt.default_answer


@dataclass(frozen=True, slots=True)
class _ScopeFrame:
    scope_id: str | None
    entry_len: int
    entry_epoch: int


class NarrativeStream:
    """
    行动与事件结算期叙事流协议对象。
    负责片段缓冲、同行动合并排序、模态前自动冲刷及前端洋葱钩子派发，绝不修改游戏状态。
    """

    def __init__(self) -> None:
        """初始化空缓冲与无头默认行为的 flush / ask_modal 洋葱钩子点。"""
        self._buffer: list[NarrativePayload] = []
        self._scope_stack: list[_ScopeFrame] = []
        self._flush_epoch = 0
        self._flush_hook: OnionHookPoint[NarrativeBatch, NarrativeBatch] = (
            OnionHookPoint("narrative_stream_protocol.flush", _default_flush)
        )
        self._ask_modal_hook: OnionHookPoint[ModalPrompt[Any], Any] = (
            OnionHookPoint(
                "narrative_stream_protocol.ask_modal", _default_ask_modal
            )
        )

    @property
    def flush_hook(self) -> OnionHookPoint[NarrativeBatch, NarrativeBatch]:
        """返回供前端挂载的冲刷洋葱钩子点。"""
        return self._flush_hook

    @property
    def ask_modal_hook(self) -> OnionHookPoint[ModalPrompt[Any], Any]:
        """返回供前端挂载的模态提问洋葱钩子点。"""
        return self._ask_modal_hook

    @property
    def active_scope(self) -> str | None:
        """返回当前最外层行动作用域标识，未处于作用域中时返回 None。"""
        if not self._scope_stack:
            return None
        return self._scope_stack[0].scope_id

    @property
    def in_scope(self) -> bool:
        """返回当前是否位于行动作用域内。"""
        return bool(self._scope_stack)

    def pending(self) -> tuple[NarrativePayload, ...]:
        """返回当前缓冲区中按协议排序预览的待冲刷载荷元组（不清空缓冲）。"""
        return order_payloads(self._buffer)

    def emit(self, payload: NarrativePayload) -> None:
        """
        向当前叙事缓冲区追加一条结构化载荷。
        Keyword arguments:
        payload -- 合法的 NarrativePayload 实例
        Return arguments:
        None -- 无返回值
        """
        if not isinstance(payload, PAYLOAD_TYPES):
            raise TypeError(f"不支持的叙事载荷类型: {type(payload).__name__}")
        self._buffer.append(payload)

    def clear(self) -> tuple[NarrativePayload, ...]:
        """清空当前缓冲区并以排序后的元组形式返回被丢弃的载荷。"""
        dropped = order_payloads(self._buffer)
        self._buffer.clear()
        self._flush_epoch += 1
        return dropped

    def flush(self) -> NarrativeBatch:
        """
        将当前缓冲区整理为有序批次并经 flush_hook 派发；缓冲为空时不触发钩子。
        Return arguments:
        NarrativeBatch -- 冲刷交付后的不可变批次对象
        """
        scope_id = self.active_scope
        if not self._buffer:
            return NarrativeBatch(payloads=(), scope_id=scope_id)
        ordered = order_payloads(self._buffer)
        self._buffer.clear()
        self._flush_epoch += 1
        batch = NarrativeBatch(payloads=ordered, scope_id=scope_id)
        return self._flush_hook(batch)

    @contextmanager
    def action_scope(
        self, scope_id: str | None = None
    ) -> Generator[NarrativeStream, None, None]:
        """
        开启同行动叙事缓冲作用域：嵌套进入时归并到最外层，正常退出自动冲刷，
        任意层级异常退出均回滚本层尚未冲刷的片段；期间若调用 reset() 亦安全退出。
        Keyword arguments:
        scope_id -- 可选非空行动作用域标识
        Return arguments:
        Generator[NarrativeStream, None, None] -- 上下文内返回当前 NarrativeStream 实例
        """
        if scope_id is not None and (
            not isinstance(scope_id, str) or not scope_id.strip()
        ):
            raise ValueError("scope_id 必须为非空字符串或 None")
        is_outermost = not self._scope_stack
        if is_outermost and self._buffer:
            self.flush()
        frame = _ScopeFrame(
            scope_id=scope_id,
            entry_len=len(self._buffer),
            entry_epoch=self._flush_epoch,
        )
        self._scope_stack.append(frame)
        succeeded = False
        try:
            yield self
            succeeded = True
        finally:
            if any(item is frame for item in self._scope_stack):
                while self._scope_stack:
                    popped = self._scope_stack.pop()
                    if popped is frame:
                        break
                if succeeded:
                    if is_outermost and self._buffer:
                        ordered = order_payloads(self._buffer)
                        self._buffer.clear()
                        self._flush_epoch += 1
                        self._flush_hook(
                            NarrativeBatch(payloads=ordered, scope_id=scope_id)
                        )
                else:
                    if self._flush_epoch == frame.entry_epoch:
                        del self._buffer[frame.entry_len :]
                    else:
                        self._buffer.clear()

    def ask_modal[T](self, prompt: ModalPrompt[T]) -> T:
        """
        执行模态提问：先自动冲刷全部已缓冲叙事文本，再经 ask_modal_hook 询问前端或回退至 default_answer。
        返回值按输入钩子流转后的生效 ModalPrompt 校验选项合法性。
        Keyword arguments:
        prompt -- 声明了无头默认答案的 ModalPrompt 实例
        Return arguments:
        T -- 前端返回的答案或无前端时的生效 default_answer
        """
        if not isinstance(prompt, ModalPrompt):
            raise TypeError(
                f"prompt 必须为 ModalPrompt，实际为 {type(prompt).__name__}"
            )
        if self._buffer:
            self.flush()
        answer, final_args = self._ask_modal_hook.call_with_effective_args(
            prompt
        )
        if len(final_args) != 1 or not isinstance(final_args[0], ModalPrompt):
            raise TypeError("ask_modal_hook 输入钩子必须传递单个 ModalPrompt")
        final_args[0].validate_answer(answer)
        return answer

    def uninstall_owner(self, owner: str) -> int:
        """
        按归属标识同时卸载该前端在 flush_hook 与 ask_modal_hook 上的全部钩子。
        Keyword arguments:
        owner -- 前端或中间件归属标识
        Return arguments:
        int -- 累计移除的钩子总数
        """
        return self._flush_hook.remove_owner(
            owner
        ) + self._ask_modal_hook.remove_owner(owner)

    def reset(self) -> None:
        """清空缓冲、作用域栈与全部已挂载钩子，恢复干净初始状态。"""
        self._buffer.clear()
        self._scope_stack.clear()
        self._flush_epoch += 1
        self._flush_hook.clear_hooks()
        self._ask_modal_hook.clear_hooks()
