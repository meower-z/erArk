"""
叙事流协议模态提问契约模块
==========================
定义不可变的模态选项 ModalOption 与模态提问 ModalPrompt。
每条模态提问必须显式声明无头默认答案 default_answer（且不可为 None），
带选项列表时进一步保证选项标识唯一、至少存在可用项且 default_answer 指向可用项。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from plugins.narrative_stream_protocol._payloads import freeze_value


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} 必须为字符串，实际为 {type(value).__name__}")
    return value


def _require_non_blank(value: object, name: str) -> str:
    text = _require_str(value, name)
    if not text.strip():
        raise ValueError(f"{name} 不能为空或纯空白字符串")
    return text


@dataclass(frozen=True, slots=True)
class ModalOption:
    """不可变模态选项，记录选项标识、展示文案、可用状态与附注。"""

    option_id: str
    label: str
    enabled: bool = True
    note: str = ""

    def __post_init__(self) -> None:
        """校验 option_id 非空、label 与 note 为字符串且 enabled 为布尔值。"""
        _require_non_blank(self.option_id, "option_id")
        _require_str(self.label, "label")
        if not isinstance(self.enabled, bool):
            raise TypeError(
                f"enabled 必须为布尔值，实际为 {type(self.enabled).__name__}"
            )
        _require_str(self.note, "note")


@dataclass(frozen=True, slots=True)
class ModalPrompt[T]:
    """
    不可变模态提问载荷。
    每条提问必须声明 default_answer，供无前端或无头执行时直接回退返回。
    """

    prompt_id: str
    text: str
    default_answer: T
    title: str = ""
    options: tuple[ModalOption, ...] = ()
    metadata: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        """校验提问标识、必填默认答案、选项唯一性与默认答案合法性。"""
        _require_non_blank(self.prompt_id, "prompt_id")
        _require_str(self.text, "text")
        _require_str(self.title, "title")
        if self.default_answer is None:
            raise ValueError("default_answer 必须显式声明且不能为 None")
        if not isinstance(self.options, tuple):
            raise TypeError(
                f"options 必须为 ModalOption 元组，实际为 {type(self.options).__name__}"
            )
        seen: set[str] = set()
        enabled_ids: set[str] = set()
        for option in self.options:
            if not isinstance(option, ModalOption):
                raise TypeError(
                    f"options 元素必须为 ModalOption，实际为 {type(option).__name__}"
                )
            if option.option_id in seen:
                raise ValueError(
                    f"options 包含重复的 option_id: {option.option_id!r}"
                )
            seen.add(option.option_id)
            if option.enabled:
                enabled_ids.add(option.option_id)
        if self.options:
            if not enabled_ids:
                raise ValueError("options 至少必须包含一个 enabled=True 的选项")
            if (
                not isinstance(self.default_answer, str)
                or self.default_answer not in enabled_ids
            ):
                raise ValueError(
                    f"default_answer {self.default_answer!r} 必须为可用选项的 option_id"
                )
        if not isinstance(self.metadata, Mapping):
            raise TypeError(
                f"metadata 必须为映射，实际为 {type(self.metadata).__name__}"
            )
        for key in self.metadata:
            _require_non_blank(key, "metadata 键")
        frozen_meta = MappingProxyType(
            {k: freeze_value(v) for k, v in self.metadata.items()}
        )
        object.__setattr__(self, "metadata", frozen_meta)

    def validate_answer(self, answer: object) -> None:
        """
        校验前端返回的答案是否满足本提问的选项约束。
        Keyword arguments:
        answer -- 待校验的回答值
        Return arguments:
        None -- 校验通过无返回，违规时抛出 ValueError
        """
        if not self.options:
            return
        enabled_ids = {
            option.option_id for option in self.options if option.enabled
        }
        if not isinstance(answer, str) or answer not in enabled_ids:
            raise ValueError(
                f"模态提问 {self.prompt_id!r} 收到非法答案 {answer!r}"
            )
