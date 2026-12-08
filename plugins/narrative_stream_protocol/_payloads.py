"""
叙事流协议结构化载荷与排序模块
==============================
纯标准库实现，定义行动与事件结算期间的结构化叙事载荷（剧情、简短提示、
状态变动摘要、里程碑与带必填纯文本回退的自定义载荷）、不可变批次容器，
以及同行动片段排序函数（保持主叙事发出序并将里程碑后置）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
import math
from types import MappingProxyType

type DeltaValue = int | float | Fraction | str | bool | None
""" 状态变动项允许的前后值类型（精确数值、有限浮点、字符串、布尔或空值）。 """


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} 必须为字符串，实际为 {type(value).__name__}")
    return value


def _require_non_blank(value: object, name: str) -> str:
    text = _require_str(value, name)
    if not text.strip():
        raise ValueError(f"{name} 不能为空或纯空白字符串")
    return text


def _require_tags(value: object, name: str = "tags") -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise TypeError(
            f"{name} 必须为字符串元组，实际为 {type(value).__name__}"
        )
    for tag in value:
        _require_non_blank(tag, f"{name} 元素")
    return value


def _require_delta_value(value: object, name: str) -> None:
    if value is None or isinstance(value, (bool, int, Fraction, str)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    raise ValueError(f"{name} 不是合法的 DeltaValue: {value!r}")


def freeze_value(value: object) -> object:
    """
    将嵌套映射、列表与集合递归冻结为不可变视图或元组，防止外部共享修改。
    Keyword arguments:
    value -- 待冻结的任意载荷数据对象
    Return arguments:
    object -- 递归冻结后的不可变对象
    """
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, set):
        return frozenset(freeze_value(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class StoryPayload:
    """不可变剧情文本载荷，记录主叙事正文及可选发言者、样式与标签。"""

    text: str
    speaker: str = ""
    style: str = ""
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验正文非空且元数据字段类型合法。"""
        _require_non_blank(self.text, "text")
        _require_str(self.speaker, "speaker")
        _require_str(self.style, "style")
        _require_tags(self.tags)

    @property
    def plain_text(self) -> str:
        """返回剧情载荷的纯文本表示。"""
        if self.speaker:
            return f"{self.speaker}: {self.text}"
        return self.text


@dataclass(frozen=True, slots=True)
class NoticePayload:
    """不可变简短提示载荷，用于结算中的轻提示与系统短消息。"""

    text: str
    category: str = ""
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验提示正文非空且分类与标签合法。"""
        _require_non_blank(self.text, "text")
        _require_str(self.category, "category")
        _require_tags(self.tags)

    @property
    def plain_text(self) -> str:
        """返回提示载荷的纯文本表示。"""
        return self.text


@dataclass(frozen=True, slots=True)
class DeltaItem:
    """不可变单条状态变动项，以 (before, after) 统一无损记录离散与数值变更。"""

    target: str
    attribute: str
    before: DeltaValue
    after: DeltaValue
    unit: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        """校验主体名、属性名、变动前后值及可选单位与显示名。"""
        _require_non_blank(self.target, "target")
        _require_non_blank(self.attribute, "attribute")
        _require_delta_value(self.before, "before")
        _require_delta_value(self.after, "after")
        _require_str(self.unit, "unit")
        _require_str(self.label, "label")

    @property
    def numeric_delta(self) -> int | float | Fraction | None:
        """当 before 与 after 均为非布尔数值时返回 after - before，否则返回 None。"""
        before = self.before
        after = self.after
        if (
            not isinstance(before, bool)
            and not isinstance(after, bool)
            and isinstance(before, (int, float, Fraction))
            and isinstance(after, (int, float, Fraction))
        ):
            return after - before
        return None

    @property
    def plain_text(self) -> str:
        """将单条状态变动格式化为可读纯文本。"""
        name = self.label or self.attribute
        suffix = self.unit
        delta = self.numeric_delta
        if delta is not None:
            sign = "+" if delta > 0 else ""
            return (
                f"{self.target} {name}: {self.before}{suffix} -> "
                f"{self.after}{suffix} ({sign}{delta}{suffix})"
            )
        return (
            f"{self.target} {name}: {self.before}{suffix} -> "
            f"{self.after}{suffix}"
        )


@dataclass(frozen=True, slots=True)
class DeltaSummaryPayload:
    """不可变状态变动摘要载荷，聚合同一行动产生的非空状态变动项元组。"""

    entries: tuple[DeltaItem, ...]
    title: str = ""

    def __post_init__(self) -> None:
        """校验 entries 为非空 DeltaItem 元组且 title 为字符串。"""
        if not isinstance(self.entries, tuple):
            raise TypeError(
                f"entries 必须为 DeltaItem 元组，实际为 {type(self.entries).__name__}"
            )
        if not self.entries:
            raise ValueError("entries 不能为空")
        for item in self.entries:
            if not isinstance(item, DeltaItem):
                raise TypeError(
                    f"entries 元素必须为 DeltaItem，实际为 {type(item).__name__}"
                )
        _require_str(self.title, "title")

    @property
    def plain_text(self) -> str:
        """返回变动摘要的多行纯文本表示。"""
        lines = [entry.plain_text for entry in self.entries]
        if self.title:
            return "\n".join((self.title, *lines))
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class MilestonePayload:
    """不可变里程碑通知载荷，在同行动缓冲冲刷时自动后置到主剧情文本之后。"""

    title: str
    detail: str = ""
    milestone_id: str = ""
    category: str = ""

    def __post_init__(self) -> None:
        """校验标题非空且其余元数据字段为字符串。"""
        _require_non_blank(self.title, "title")
        _require_str(self.detail, "detail")
        _require_str(self.milestone_id, "milestone_id")
        _require_str(self.category, "category")

    @property
    def plain_text(self) -> str:
        """返回里程碑通知的纯文本表示。"""
        if self.detail:
            return f"{self.title}: {self.detail}"
        return self.title


@dataclass(frozen=True, slots=True)
class CustomPayload:
    """不可变可扩展自定义载荷，强制要求提供非空纯文本回退 fallback_text。"""

    kind: str
    fallback_text: str
    data: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        """校验 kind 与 fallback_text 非空，并将 data 冻结为只读映射。"""
        _require_non_blank(self.kind, "kind")
        _require_non_blank(self.fallback_text, "fallback_text")
        if not isinstance(self.data, Mapping):
            raise TypeError(
                f"data 必须为映射，实际为 {type(self.data).__name__}"
            )
        for key in self.data:
            _require_non_blank(key, "data 键")
        frozen_data = MappingProxyType(
            {k: freeze_value(v) for k, v in self.data.items()}
        )
        object.__setattr__(self, "data", frozen_data)

    @property
    def plain_text(self) -> str:
        """返回自定义载荷的纯文本回退内容。"""
        return self.fallback_text


type NarrativePayload = (
    StoryPayload
    | NoticePayload
    | DeltaSummaryPayload
    | MilestonePayload
    | CustomPayload
)
""" 结算叙事流支持的结构化载荷联合类型。 """

PAYLOAD_TYPES = (
    StoryPayload,
    NoticePayload,
    DeltaSummaryPayload,
    MilestonePayload,
    CustomPayload,
)
""" 合法叙事载荷类元组，供边界 isinstance 校验使用。 """


def order_payloads(
    payloads: Iterable[NarrativePayload],
) -> tuple[NarrativePayload, ...]:
    """
    按协议契约整理同一行动内的载荷顺序：主叙事流保持发出序，里程碑稳定后置。
    Keyword arguments:
    payloads -- 待整理的叙事载荷可迭代序列
    Return arguments:
    tuple[NarrativePayload, ...] -- 整理后的不可变载荷元组
    """
    main_stream: list[NarrativePayload] = []
    milestones: list[MilestonePayload] = []
    for item in payloads:
        if not isinstance(item, PAYLOAD_TYPES):
            raise TypeError(f"不支持的叙事载荷类型: {type(item).__name__}")
        if isinstance(item, MilestonePayload):
            milestones.append(item)
        else:
            main_stream.append(item)
    return (*main_stream, *milestones)


@dataclass(frozen=True, slots=True)
class NarrativeBatch:
    """单次冲刷交付给前端钩子的不可变叙事载荷批次。"""

    payloads: tuple[NarrativePayload, ...]
    scope_id: str | None = None

    def __post_init__(self) -> None:
        """校验 payloads 元组元素合法性及 scope_id 类型。"""
        if not isinstance(self.payloads, tuple):
            raise TypeError(
                f"payloads 必须为元组，实际为 {type(self.payloads).__name__}"
            )
        for item in self.payloads:
            if not isinstance(item, PAYLOAD_TYPES):
                raise TypeError(f"不支持的叙事载荷类型: {type(item).__name__}")
        if self.scope_id is not None:
            _require_non_blank(self.scope_id, "scope_id")

    @property
    def is_empty(self) -> bool:
        """返回本批次是否不含任何载荷。"""
        return not self.payloads

    @property
    def plain_text(self) -> str:
        """按批次顺序拼接所有载荷的纯文本表示。"""
        return "\n".join(item.plain_text for item in self.payloads)


def merge_batches(
    batches: Sequence[NarrativeBatch],
    *,
    scope_id: str | None = None,
) -> NarrativeBatch:
    """
    将多个叙事批次合并为一个遵循里程碑后置顺序的不可变批次。
    Keyword arguments:
    batches -- 待合并的 NarrativeBatch 序列
    scope_id -- 合并后批次的作用域标识，默认为 None
    Return arguments:
    NarrativeBatch -- 合并并排序后的新批次
    """
    combined = [item for batch in batches for item in batch.payloads]
    return NarrativeBatch(
        payloads=order_payloads(combined),
        scope_id=scope_id,
    )
