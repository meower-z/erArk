"""
指令处理登记表模型与参数校验（plugins.instruct_registry._models）
===============================================================
声明指令执行上下文、行动选择计划、开始阶段钩子上下文及登记项的不可变数据结构与入参校验辅助。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from Script.Kernel import contract

_EMPTY_ARGS: Mapping[str, object] = MappingProxyType({})


def check_non_empty_str(value: object, label: str) -> str:
    """校验非空字符串参数"""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty str, got {value!r}")
    return value


def check_optional_non_empty_str(value: object, label: str) -> str | None:
    """校验可选非空字符串参数"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{label} must be str | None, got {value!r}")
    if not value:
        raise ValueError(f"{label} must be non-empty str, got {value!r}")
    return value


def check_optional_int(value: object, label: str) -> int | None:
    """校验可选精确整数参数（拒绝 bool）"""
    if value is None:
        return None
    if type(value) is not int:
        raise TypeError(f"{label} must be int | None, got {value!r}")
    return value


def freeze_mapping(value: object, label: str) -> Mapping[str, object] | None:
    """校验并冻结非空字符串键映射为只读视图"""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise TypeError(
            f"{label} must be Mapping[str, object] | None, got {value!r}"
        )
    frozen: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{label} keys must be non-empty str, got {key!r}")
        frozen[key] = item
    return MappingProxyType(frozen)


def check_premises(
    premises: object, instruct_id: str
) -> tuple[str, ...] | None:
    """校验前提名集合并去重为不可变元组"""
    if premises is None:
        return None
    if isinstance(premises, (str, bytes)) or not isinstance(
        premises, Collection
    ):
        raise TypeError(
            f"premises for {instruct_id!r} must be Collection[str] | None, "
            f"got {type(premises).__name__}"
        )
    items = [
        check_non_empty_str(item, f"premise in {instruct_id!r}")
        for item in premises
    ]
    if isinstance(premises, (set, frozenset)):
        return tuple(sorted(items))
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class InstructContext:
    """单次指令执行时的不可变上下文"""

    who: str = "0"
    target: str | None = None
    payload: object = None

    def __post_init__(self) -> None:
        check_non_empty_str(self.who, "who")
        check_optional_non_empty_str(self.target, "target")


@dataclass(frozen=True, slots=True)
class InstructPlan:
    """指令处理函数返回的只读行动选择计划"""

    behavior_id: str
    minutes: int = 0
    target: str | None = None
    state: int | str | None = None
    judge: str = ""
    target_wait: bool = False
    start: str = ""
    args: Mapping[str, object] | None = None
    fields: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        check_non_empty_str(self.behavior_id, "behavior_id")
        if type(self.minutes) is not int or self.minutes < 0:
            raise ValueError(
                f"minutes must be non-negative int, got {self.minutes!r}"
            )
        check_optional_non_empty_str(self.target, "target")
        if self.state is not None:
            if type(self.state) is int:
                pass
            elif isinstance(self.state, str) and self.state:
                pass
            else:
                raise ValueError(
                    f"state must be None, int, or non-empty str, got {self.state!r}"
                )
        if not isinstance(self.judge, str):
            raise TypeError(f"judge must be str, got {self.judge!r}")
        if type(self.target_wait) is not bool:
            raise TypeError(
                f"target_wait must be bool, got {self.target_wait!r}"
            )
        if not isinstance(self.start, str):
            raise TypeError(f"start must be str, got {self.start!r}")
        object.__setattr__(
            self, "args", freeze_mapping(self.args, "instruct plan args")
        )
        object.__setattr__(
            self, "fields", freeze_mapping(self.fields, "instruct plan fields")
        )


type InstructResult = int | InstructPlan | None
""" 指令处理函数返回值：面板编号、行动选择计划或 None """

type InstructHandler = Callable[
    [contract.WriteHandle, InstructContext], InstructResult
]
""" 单个指令处理函数签名：(handle, context) -> int | InstructPlan | None """


@dataclass(frozen=True, slots=True)
class InstructEntry:
    """已登记的单个指令项"""

    instruct_id: str
    owner: str
    handler: InstructHandler
    instruct_type: int | None = None
    name: str | None = None
    premises: tuple[str, ...] | None = None
    behavior_id: str | None = None
    sub_type: int | None = None
    cid: int | None = None


@dataclass(frozen=True, slots=True)
class InstructStartContext:
    """单次指令行动开始阶段的不可变上下文"""

    who: str
    behavior_id: str
    minutes: int = 0
    target: str | None = None
    args: Mapping[str, object] = _EMPTY_ARGS
    payload: object = None

    def __post_init__(self) -> None:
        check_non_empty_str(self.who, "who")
        check_non_empty_str(self.behavior_id, "behavior_id")
        if type(self.minutes) is not int or self.minutes < 0:
            raise ValueError(
                f"minutes must be non-negative int, got {self.minutes!r}"
            )
        check_optional_non_empty_str(self.target, "target")
        if not isinstance(self.args, Mapping):
            raise TypeError(
                f"args must be Mapping[str, object], got {self.args!r}"
            )
        frozen = freeze_mapping(self.args, "instruct start args")
        assert frozen is not None
        object.__setattr__(self, "args", frozen)


type StartPartHandler = Callable[
    [contract.WriteHandle, InstructStartContext], None
]
""" 单个指令开始阶段钩子函数签名：(handle, context) -> None """


@dataclass(frozen=True, slots=True)
class StartPartEntry:
    """已登记的单个指令开始阶段钩子项"""

    name: str
    owner: str
    handler: StartPartHandler


def check_context(context: object) -> InstructContext:
    """校验指令执行上下文实例"""
    if not isinstance(context, InstructContext):
        raise TypeError(
            f"instruct context must be InstructContext, got {context!r}"
        )
    return context


def check_start_context(context: object) -> InstructStartContext:
    """校验指令开始阶段上下文实例"""
    if not isinstance(context, InstructStartContext):
        raise TypeError(
            "instruct start context must be InstructStartContext, "
            f"got {context!r}"
        )
    return context


def check_result(result: object, instruct_id: str) -> InstructResult:
    """校验指令处理函数返回值"""
    if result is None:
        return None
    if type(result) is int or isinstance(result, InstructPlan):
        return result
    raise TypeError(
        f"instruct_registry {instruct_id!r} must return int | InstructPlan | None, "
        f"got {result!r}"
    )


def build_instruct_entry(
    instruct_id: str,
    handler: InstructHandler,
    *,
    owner: str | None = None,
    instruct_type: int | None = None,
    name: str | None = None,
    premises: Collection[str] | None = None,
    behavior_id: str | None = None,
    sub_type: int | None = None,
    cid: int | None = None,
) -> InstructEntry:
    """校验并构造不可变的 InstructEntry"""
    checked_id = check_non_empty_str(instruct_id, "instruct_id")
    if not callable(handler):
        raise TypeError(
            f"instruct handler for {checked_id!r} must be callable, "
            f"got {handler!r}"
        )
    resolved_owner = check_non_empty_str(
        handler.__module__ if owner is None else owner, "instruct owner"
    )
    return InstructEntry(
        instruct_id=checked_id,
        owner=resolved_owner,
        handler=handler,
        instruct_type=check_optional_int(
            instruct_type, f"instruct_type for {checked_id!r}"
        ),
        name=check_optional_non_empty_str(name, f"name for {checked_id!r}"),
        premises=check_premises(premises, checked_id),
        behavior_id=check_optional_non_empty_str(
            behavior_id, f"behavior_id for {checked_id!r}"
        ),
        sub_type=check_optional_int(sub_type, f"sub_type for {checked_id!r}"),
        cid=check_optional_int(cid, f"cid for {checked_id!r}"),
    )


def build_start_part_entry(
    name: str,
    handler: StartPartHandler,
    *,
    owner: str | None = None,
) -> StartPartEntry:
    """校验并构造不可变的 StartPartEntry"""
    checked_name = check_non_empty_str(name, "start part name")
    if not callable(handler):
        raise TypeError(
            f"start part handler for {checked_name!r} must be callable, "
            f"got {handler!r}"
        )
    resolved_owner = check_non_empty_str(
        handler.__module__ if owner is None else owner, "start part owner"
    )
    return StartPartEntry(
        name=checked_name,
        owner=resolved_owner,
        handler=handler,
    )
