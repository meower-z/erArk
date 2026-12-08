"""
角色可用性标记核心常量、异常、不可变规格与表达式辅助（_types）：
定义 7 个 erArk 预设可用性标记、名称边界校验、冻结规格数据类与 pure_expr 引用构造器。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal, Protocol, runtime_checkable

from plugins.expr_symbols import validate_role_name, validate_symbol_name
from plugins.pure_expr import BoolExpr

PLUGIN_ID = "character_availability_flag_registry"
""" 角色可用性标记插件逻辑标识 """

FLAG_SYMBOL_PREFIX = "availability."
""" 角色可用性标记在 expr_symbols 中的统一符号命名空间前缀 """

PHYSIOLOGICAL_NEEDS = "physiological_needs"
""" 预设标记：生理需求（如进食、排泄、急迫生理状态等） """

IMMOBILIZED = "immobilized"
""" 预设标记：行动受阻或停摆（如拘束、停滞、无法自主行动） """

HIGH_PRIORITY_ERRAND = "high_priority_errand"
""" 预设标记：高优先外务（如紧急事务或不可打断的优先任务） """

ABNORMAL_ATTIRE = "abnormal_attire"
""" 预设标记：着装异常（如未穿衣或不符合常规社交着装要求） """

IMPAIRED_CONSCIOUSNESS = "impaired_consciousness"
""" 预设标记：意识受损（如恍惚、催眠影响或认知受限但仍可部分响应） """

UNCONSCIOUS = "unconscious"
""" 预设标记：昏迷不可交互（如深度昏迷、沉睡不可唤醒等完全不可交互状态） """

OFF_ISLAND = "off_island"
""" 预设标记：离岛（角色当前不在本岛或可交互行动范围内） """

PRESET_FLAG_NAMES: tuple[str, ...] = (
    PHYSIOLOGICAL_NEEDS,
    IMMOBILIZED,
    HIGH_PRIORITY_ERRAND,
    ABNORMAL_ATTIRE,
    IMPAIRED_CONSCIOUSNESS,
    UNCONSCIOUS,
    OFF_ISLAND,
)
""" 7 个 erArk 内置预设可用性标记的确定性顺序元组 """

type FlagKind = Literal["open", "derived"]

_FLAG_NAME_RE = re.compile(
    r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\Z", re.ASCII
)


class AvailabilityFlagError(ValueError):
    """角色可用性标记声明、合并、编译或查询错误的公共基类。"""


class InvalidFlagNameError(AvailabilityFlagError):
    """标记名称格式不合法或误含保留命名空间前缀时抛出。"""


class FlagConflictError(AvailabilityFlagError):
    """开放标记与派生标记冲突，或同名派生标记表达式不一致时抛出。"""


class UnknownFlagError(AvailabilityFlagError):
    """查询、索引或展开未登记的可用性标记名称时抛出。"""


def validate_flag_name(name: Any) -> str:
    """校验标记短名格式（ASCII 小写点分标识且不含保留前缀）并返回规范字符串。"""
    if not isinstance(name, str):
        raise TypeError(f"flag name must be str, got {type(name).__name__}")
    raw = str.__str__(name)
    if not raw or _FLAG_NAME_RE.match(raw) is None:
        raise InvalidFlagNameError(
            f"invalid flag name {raw!r}: expected ASCII lowercase dotted identifier"
        )
    if raw == "availability" or raw.startswith(FLAG_SYMBOL_PREFIX):
        raise InvalidFlagNameError(
            f"invalid flag name {raw!r}: omit reserved {FLAG_SYMBOL_PREFIX!r} prefix"
        )
    validate_symbol_name(f"{FLAG_SYMBOL_PREFIX}{raw}")
    return raw


def validate_plugin_id(plugin_id: Any, *, field: str) -> str | None:
    """校验可选来源插件标识为 None 或非空无首尾空白字符串。"""
    if plugin_id is None:
        return None
    if not isinstance(plugin_id, str):
        raise TypeError(
            f"{field} must be str or None, got {type(plugin_id).__name__}"
        )
    raw = str.__str__(plugin_id)
    if not raw or raw != raw.strip():
        raise AvailabilityFlagError(
            f"invalid {field} {raw!r}: must be non-empty stripped str"
        )
    return raw


def validate_text_field(value: Any, *, field: str) -> str:
    """校验说明性文本字段为 str 并规范为纯 str 实例。"""
    if not isinstance(value, str):
        raise TypeError(f"{field} must be str, got {type(value).__name__}")
    return str.__str__(value)


def flag_symbol(name: str) -> str:
    """将校验后的可用性标记短名映射为 expr_symbols 完整符号名。"""
    return f"{FLAG_SYMBOL_PREFIX}{validate_flag_name(name)}"


def flag_ref(name: str, *, role: str | None = None) -> str:
    """构造可用性标记的符号引用，支持可选角色槽位前缀 role:。"""
    sym = flag_symbol(name)
    if role is None:
        return sym
    return f"{validate_role_name(role)}:{sym}"


def flag_expr(name: str, *, role: str | None = None) -> BoolExpr:
    """构造引用指定可用性标记的 pure_expr 布尔表达式，支持可选角色前缀。"""
    return BoolExpr.callback(flag_ref(name, role=role))


def any_flag_expr(*names: str, role: str | None = None) -> BoolExpr:
    """构造任意给定标记为真即成立的析取 BoolExpr，空参数返回恒假。"""
    eff_role = None if role is None else validate_role_name(role)
    exprs = tuple(flag_expr(name, role=eff_role) for name in names)
    if not exprs:
        return BoolExpr.const(False)
    if len(exprs) == 1:
        return exprs[0]
    return BoolExpr.or_(*exprs)


def all_flags_expr(*names: str, role: str | None = None) -> BoolExpr:
    """构造全部给定标记为真才成立的合取 BoolExpr，空参数返回恒真。"""
    eff_role = None if role is None else validate_role_name(role)
    exprs = tuple(flag_expr(name, role=eff_role) for name in names)
    if not exprs:
        return BoolExpr.const(True)
    if len(exprs) == 1:
        return exprs[0]
    return BoolExpr.and_(*exprs)


def none_flags_expr(*names: str, role: str | None = None) -> BoolExpr:
    """构造所有给定标记均为假时成立的否定析取 BoolExpr，空参数返回恒真。"""
    eff_role = None if role is None else validate_role_name(role)
    exprs = tuple(flag_expr(name, role=eff_role) for name in names)
    if not exprs:
        return BoolExpr.const(True)
    if len(exprs) == 1:
        return BoolExpr.not_(exprs[0])
    return BoolExpr.not_(BoolExpr.or_(*exprs))


@dataclass(frozen=True, slots=True)
class FlagContribution:
    """单条向开放可用性标记贡献的只读布尔子句及其确定性排序元数据。"""

    clause: BoolExpr
    priority: int = 0
    order: int = 0
    plugin_id: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        """校验子句类型、整数优先级、序号与可选插件标识。"""
        if not isinstance(self.clause, BoolExpr):
            raise TypeError(
                f"expected BoolExpr clause, got {type(self.clause).__name__}"
            )
        if isinstance(self.priority, bool) or not isinstance(
            self.priority, int
        ):
            raise TypeError("contribution priority must be int")
        if (
            isinstance(self.order, bool)
            or not isinstance(self.order, int)
            or self.order < 0
        ):
            raise TypeError("contribution order must be non-negative int")
        object.__setattr__(self, "priority", int(self.priority))
        object.__setattr__(self, "order", int(self.order))
        object.__setattr__(
            self,
            "plugin_id",
            validate_plugin_id(self.plugin_id, field="plugin_id"),
        )
        object.__setattr__(
            self,
            "description",
            validate_text_field(self.description, field="description"),
        )


@dataclass(frozen=True, slots=True)
class FlagSpec:
    """单个角色可用性标记的不可变只读规格快照（开放联合型或派生组合型）。"""

    name: str
    symbol: str
    kind: FlagKind
    display_name: str = ""
    description: str = ""
    preset: bool = False
    owners: tuple[str, ...] = ()
    contributions: tuple[FlagContribution, ...] = ()
    derived_expr: BoolExpr | None = None

    def __post_init__(self) -> None:
        """校验标记名、符号名、种类不变量与只读元组字段。"""
        valid_name = validate_flag_name(self.name)
        expected_sym = f"{FLAG_SYMBOL_PREFIX}{valid_name}"
        if self.symbol != expected_sym:
            raise AvailabilityFlagError(
                f"flag {valid_name!r} symbol must be {expected_sym!r}, got {self.symbol!r}"
            )
        if self.kind not in ("open", "derived"):
            raise AvailabilityFlagError(f"unknown flag kind {self.kind!r}")
        if not isinstance(self.preset, bool):
            raise TypeError("preset must be bool")
        object.__setattr__(self, "name", valid_name)
        object.__setattr__(
            self,
            "display_name",
            validate_text_field(self.display_name, field="display_name"),
        )
        object.__setattr__(
            self,
            "description",
            validate_text_field(self.description, field="description"),
        )
        if not isinstance(self.owners, tuple):
            raise TypeError("owners must be tuple[str, ...]")
        norm_owners: list[str] = []
        for owner in self.owners:
            valid_owner = validate_plugin_id(owner, field="owner")
            if valid_owner is None:
                raise AvailabilityFlagError("owners entries cannot be None")
            if valid_owner not in norm_owners:
                norm_owners.append(valid_owner)
        object.__setattr__(self, "owners", tuple(norm_owners))
        if not isinstance(self.contributions, tuple) or not all(
            isinstance(c, FlagContribution) for c in self.contributions
        ):
            raise TypeError(
                "contributions must be tuple[FlagContribution, ...]"
            )
        if self.kind == "open":
            if self.derived_expr is not None:
                raise FlagConflictError(
                    f"open flag {valid_name!r} cannot have derived_expr"
                )
        else:
            if self.preset:
                raise FlagConflictError(
                    f"preset flag {valid_name!r} cannot be derived"
                )
            if not isinstance(self.derived_expr, BoolExpr):
                raise TypeError(
                    f"derived flag {valid_name!r} requires BoolExpr derived_expr"
                )
            if self.contributions:
                raise FlagConflictError(
                    f"derived flag {valid_name!r} cannot have open contributions"
                )


@runtime_checkable
class FlagSpecSource(Protocol):
    """提供不可变可用性标记规格元组的只读协议。"""

    def specs(self) -> tuple[FlagSpec, ...]:
        """按登记顺序返回全部标记的不可变 FlagSpec 元组。"""
        ...


def flag_raw_expr(spec: FlagSpec) -> BoolExpr:
    """将单个 FlagSpec 转为未折叠的原始 BoolExpr（开放标记取优先级排序析取，派生标记取派生表达式）。"""
    if spec.kind == "open":
        if not spec.contributions:
            return BoolExpr.const(False)
        if len(spec.contributions) == 1:
            return spec.contributions[0].clause
        return BoolExpr.or_(*(item.clause for item in spec.contributions))
    assert spec.derived_expr is not None
    return spec.derived_expr


def _preset_spec(name: str, display_name: str, description: str) -> FlagSpec:
    """构造单条不可变内置预设开放标记规格。"""
    return FlagSpec(
        name=name,
        symbol=f"{FLAG_SYMBOL_PREFIX}{name}",
        kind="open",
        display_name=display_name,
        description=description,
        preset=True,
        owners=(PLUGIN_ID,),
    )


PRESET_FLAGS: tuple[FlagSpec, ...] = (
    _preset_spec(
        PHYSIOLOGICAL_NEEDS,
        "生理需求",
        "角色因急迫生理需求（如进食、排泄等）暂时受阻。",
    ),
    _preset_spec(
        IMMOBILIZED,
        "行动受阻/停摆",
        "角色因受控、拘束或停摆状态无法正常移动或自主行动。",
    ),
    _preset_spec(
        HIGH_PRIORITY_ERRAND,
        "高优先外务",
        "角色正在处理不可轻易中断的高优先级外部事务或任务。",
    ),
    _preset_spec(
        ABNORMAL_ATTIRE,
        "着装异常",
        "角色当前着装不符合常规活动或公开交互要求。",
    ),
    _preset_spec(
        IMPAIRED_CONSCIOUSNESS,
        "意识受损",
        "角色意识处于恍惚、受控或认知受限状态。",
    ),
    _preset_spec(
        UNCONSCIOUS,
        "昏迷不可交互",
        "角色处于昏迷或完全不可唤醒状态，无法进行常规交互。",
    ),
    _preset_spec(
        OFF_ISLAND,
        "离岛",
        "角色当前处于离岛或不在常规可交互区域的状态。",
    ),
)
""" 7 个 erArk 内置预设角色可用性标记规格元组 """
