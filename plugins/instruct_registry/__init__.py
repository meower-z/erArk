"""
指令处理登记表（plugins.instruct_registry）
===========================================
基础设施插件：维护启动期登记的指令处理函数与行动开始阶段钩子表，
统一承接旧版指令系统与玩法插件的指令登记与派发，不携带任何玩法领域语义。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from Script.Kernel import contract

_EMPTY_ARGS: Mapping[str, object] = MappingProxyType({})


def _check_non_empty_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty str, got {value!r}")
    return value


def _check_optional_non_empty_str(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{label} must be str | None, got {value!r}")
    if not value:
        raise ValueError(f"{label} must be non-empty str, got {value!r}")
    return value


def _check_optional_int(value: object, label: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise TypeError(f"{label} must be int | None, got {value!r}")
    return value


def _freeze_mapping(value: object, label: str) -> Mapping[str, object] | None:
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


def _check_premises(
    premises: object, instruct_id: str
) -> tuple[str, ...] | None:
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
        _check_non_empty_str(item, f"premise in {instruct_id!r}")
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
        _check_non_empty_str(self.who, "who")
        _check_optional_non_empty_str(self.target, "target")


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
        _check_non_empty_str(self.behavior_id, "behavior_id")
        if type(self.minutes) is not int or self.minutes < 0:
            raise ValueError(
                f"minutes must be non-negative int, got {self.minutes!r}"
            )
        _check_optional_non_empty_str(self.target, "target")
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
            self, "args", _freeze_mapping(self.args, "instruct plan args")
        )
        object.__setattr__(
            self, "fields", _freeze_mapping(self.fields, "instruct plan fields")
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
        _check_non_empty_str(self.who, "who")
        _check_non_empty_str(self.behavior_id, "behavior_id")
        if type(self.minutes) is not int or self.minutes < 0:
            raise ValueError(
                f"minutes must be non-negative int, got {self.minutes!r}"
            )
        _check_optional_non_empty_str(self.target, "target")
        if not isinstance(self.args, Mapping):
            raise TypeError(
                f"args must be Mapping[str, object], got {self.args!r}"
            )
        frozen = _freeze_mapping(self.args, "instruct start args")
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


def _check_context(context: object) -> InstructContext:
    if not isinstance(context, InstructContext):
        raise TypeError(
            f"instruct context must be InstructContext, got {context!r}"
        )
    return context


def _check_start_context(context: object) -> InstructStartContext:
    if not isinstance(context, InstructStartContext):
        raise TypeError(
            "instruct start context must be InstructStartContext, "
            f"got {context!r}"
        )
    return context


def _check_result(result: object, instruct_id: str) -> InstructResult:
    if result is None:
        return None
    if type(result) is int or isinstance(result, InstructPlan):
        return result
    raise TypeError(
        f"instruct_registry {instruct_id!r} must return int | InstructPlan | None, "
        f"got {result!r}"
    )


class InstructRegistry:
    """启动期登记的指令处理与行动开始阶段钩子表"""

    def __init__(self) -> None:
        self._active: dict[str, InstructEntry] = {}
        self._listeners: list[
            tuple[Callable[[], None], Callable[[InstructEntry], None] | None]
        ] = []
        self._start_parts: dict[str, StartPartEntry] = {}
        self._start_listeners: list[
            tuple[Callable[[], None], Callable[[StartPartEntry], None] | None]
        ] = []

    def _notify_change(self) -> None:
        for fn, _on_put in tuple(self._listeners):
            fn()

    def _notify_put(self, entry: InstructEntry) -> None:
        for fn, on_put in tuple(self._listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def _notify_start_change(self) -> None:
        for fn, _on_put in tuple(self._start_listeners):
            fn()

    def _notify_start_put(self, entry: StartPartEntry) -> None:
        for fn, on_put in tuple(self._start_listeners):
            if on_put is not None:
                on_put(entry)
            else:
                fn()

    def on_change(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[InstructEntry], None] | None = None,
    ) -> None:
        """登记指令变更同步回调（去重），先立即调用一次并在后续变更时通知"""
        if not callable(fn):
            raise TypeError(f"change listener must be callable, got {fn!r}")
        if on_put is not None and not callable(on_put):
            raise TypeError(f"put listener must be callable, got {on_put!r}")
        for idx, (existing_fn, _existing_put) in enumerate(self._listeners):
            if existing_fn == fn:
                self._listeners[idx] = (fn, on_put)
                break
        else:
            self._listeners.append((fn, on_put))
        fn()

    def on_start_change(
        self,
        fn: Callable[[], None],
        *,
        on_put: Callable[[StartPartEntry], None] | None = None,
    ) -> None:
        """登记开始阶段钩子变更同步回调（去重），先立即调用一次并在后续变更时通知"""
        if not callable(fn):
            raise TypeError(
                f"start change listener must be callable, got {fn!r}"
            )
        if on_put is not None and not callable(on_put):
            raise TypeError(
                f"start put listener must be callable, got {on_put!r}"
            )
        for idx, (existing_fn, _existing_put) in enumerate(
            self._start_listeners
        ):
            if existing_fn == fn:
                self._start_listeners[idx] = (fn, on_put)
                break
        else:
            self._start_listeners.append((fn, on_put))
        fn()

    def register(
        self,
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
    ) -> None:
        """登记指令处理函数及可选元数据；同标识覆盖更新"""
        checked_id = _check_non_empty_str(instruct_id, "instruct_id")
        if not callable(handler):
            raise TypeError(
                f"instruct handler for {checked_id!r} must be callable, "
                f"got {handler!r}"
            )
        resolved_owner = _check_non_empty_str(
            handler.__module__ if owner is None else owner, "instruct owner"
        )
        entry = InstructEntry(
            instruct_id=checked_id,
            owner=resolved_owner,
            handler=handler,
            instruct_type=_check_optional_int(
                instruct_type, f"instruct_type for {checked_id!r}"
            ),
            name=_check_optional_non_empty_str(
                name, f"name for {checked_id!r}"
            ),
            premises=_check_premises(premises, checked_id),
            behavior_id=_check_optional_non_empty_str(
                behavior_id, f"behavior_id for {checked_id!r}"
            ),
            sub_type=_check_optional_int(
                sub_type, f"sub_type for {checked_id!r}"
            ),
            cid=_check_optional_int(cid, f"cid for {checked_id!r}"),
        )
        self._active[checked_id] = entry
        self._notify_put(entry)

    def unregister(self, instruct_id: str, *, owner: str | None = None) -> None:
        """移除已登记的指令处理项"""
        checked_owner = _check_optional_non_empty_str(owner, "instruct owner")
        existing = self._active.get(instruct_id)
        if existing is None:
            return
        if checked_owner is not None and existing.owner != checked_owner:
            return
        self._active.pop(instruct_id, None)
        self._notify_change()

    def get(self, instruct_id: str) -> InstructEntry | None:
        """按指令标识查询已登记的指令项"""
        return self._active.get(instruct_id)

    def has(self, instruct_id: str) -> bool:
        """判断指定指令标识是否已登记"""
        return instruct_id in self._active

    def active_instructs(self) -> tuple[InstructEntry, ...]:
        """按登记顺序返回全部已登记的指令项"""
        return tuple(self._active.values())

    def instruct_ids(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记的指令标识"""
        return tuple(self._active)

    def run_instruct(
        self,
        instruct_id: str,
        handle: contract.WriteHandle,
        context: InstructContext | None = None,
    ) -> InstructResult:
        """在归属插件作用域下派发指定指令处理函数并校验返回值"""
        entry = self._active[instruct_id]
        checked_context = (
            InstructContext() if context is None else _check_context(context)
        )
        result = entry.handler(handle.for_plugin(entry.owner), checked_context)
        return _check_result(result, entry.instruct_id)

    def register_start_part(
        self,
        name: str,
        handler: StartPartHandler,
        *,
        owner: str | None = None,
    ) -> None:
        """登记指令行动开始阶段钩子；重名拒绝"""
        checked_name = _check_non_empty_str(name, "start part name")
        if not callable(handler):
            raise TypeError(
                f"start part handler for {checked_name!r} must be callable, "
                f"got {handler!r}"
            )
        resolved_owner = _check_non_empty_str(
            handler.__module__ if owner is None else owner, "start part owner"
        )
        existing = self._start_parts.get(checked_name)
        if existing is not None:
            raise ValueError(
                f"instruct start part {checked_name!r} already registered to "
                f"{existing.owner!r}, cannot register to {resolved_owner!r}"
            )
        entry = StartPartEntry(
            name=checked_name,
            owner=resolved_owner,
            handler=handler,
        )
        self._start_parts[checked_name] = entry
        self._notify_start_put(entry)

    def unregister_start_part(
        self, name: str, *, owner: str | None = None
    ) -> None:
        """移除已登记的指令开始阶段钩子"""
        checked_owner = _check_optional_non_empty_str(owner, "start part owner")
        existing = self._start_parts.get(name)
        if existing is None:
            return
        if checked_owner is not None and existing.owner != checked_owner:
            return
        self._start_parts.pop(name, None)
        self._notify_start_change()

    def get_start_part(self, name: str) -> StartPartEntry | None:
        """按名称查询已登记的指令开始阶段钩子项"""
        return self._start_parts.get(name)

    def has_start_part(self, name: str) -> bool:
        """判断指定指令开始阶段钩子是否已登记"""
        return name in self._start_parts

    def active_start_parts(self) -> tuple[StartPartEntry, ...]:
        """按登记顺序返回全部已登记的指令开始阶段钩子项"""
        return tuple(self._start_parts.values())

    def start_part_names(self) -> tuple[str, ...]:
        """按登记顺序返回全部已登记的指令开始阶段钩子名称"""
        return tuple(self._start_parts)

    def run_start_part(
        self,
        name: str,
        handle: contract.WriteHandle,
        context: InstructStartContext,
    ) -> None:
        """在归属插件作用域下派发指定指令开始阶段钩子"""
        entry = self._start_parts[name]
        checked_context = _check_start_context(context)
        entry.handler(handle.for_plugin(entry.owner), checked_context)

    def discard_owners(self, stale: Callable[[str], bool]) -> None:
        """注销全部满足 stale(owner) 的指令与开始阶段钩子登记项"""
        removed_instructs = [
            entry.instruct_id
            for entry in self.active_instructs()
            if stale(entry.owner)
        ]
        for instruct_id in removed_instructs:
            self._active.pop(instruct_id, None)
        if removed_instructs:
            self._notify_change()

        removed_starts = [
            entry.name
            for entry in self.active_start_parts()
            if stale(entry.owner)
        ]
        for name in removed_starts:
            self._start_parts.pop(name, None)
        if removed_starts:
            self._notify_start_change()


_REGISTRY = InstructRegistry()

register_instruct = _REGISTRY.register
unregister_instruct = _REGISTRY.unregister
get_instruct = _REGISTRY.get
has_instruct = _REGISTRY.has
active_instructs = _REGISTRY.active_instructs
instruct_ids = _REGISTRY.instruct_ids
run_instruct = _REGISTRY.run_instruct
on_change = _REGISTRY.on_change
register_start_part = _REGISTRY.register_start_part
unregister_start_part = _REGISTRY.unregister_start_part
get_start_part = _REGISTRY.get_start_part
has_start_part = _REGISTRY.has_start_part
active_start_parts = _REGISTRY.active_start_parts
start_part_names = _REGISTRY.start_part_names
run_start_part = _REGISTRY.run_start_part
on_start_change = _REGISTRY.on_start_change
discard_owners = _REGISTRY.discard_owners

__all__ = (
    "InstructContext",
    "InstructEntry",
    "InstructHandler",
    "InstructPlan",
    "InstructRegistry",
    "InstructResult",
    "InstructStartContext",
    "StartPartEntry",
    "StartPartHandler",
    "active_instructs",
    "active_start_parts",
    "discard_owners",
    "get_instruct",
    "get_start_part",
    "has_instruct",
    "has_start_part",
    "instruct_ids",
    "on_change",
    "on_start_change",
    "register_instruct",
    "register_start_part",
    "run_instruct",
    "run_start_part",
    "start_part_names",
    "unregister_instruct",
    "unregister_start_part",
)
