"""事件优先级层级核心模型、确定性偏序拓扑编译器与零开销内核桥接。"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from types import MappingProxyType
from typing import Any, Literal, cast, overload

from Script.Kernel import core

TIME_SYNC = "time_sync"
DAY_ROLLOVER = "day_rollover"
STATE_CALIBRATION = "state_calibration"
ACTION_CHAIN = "action_chain"
SUMMARY_CLEANUP = "summary_cleanup"
GENERAL_REACTIONS = "general_reactions"
DEFAULT_PRIORITY_STEP = 100

_ANCHOR_FIELDS = ("before", "after", "before_optional", "after_optional")

type _EventDec[D] = Callable[[Callable[[D], core.Effects]], core.Event[D]]
type _Trig[D] = core.Trigger[D] | core.ProtagonistTrigger[D]
type _OrderKey = Callable[[str], Any] | None


class PriorityTierError(ValueError):
    """事件优先级层级声明、编译或解析错误的公共基类。"""


class DuplicateTierError(PriorityTierError):
    """同一层级名称以不同约束或展示名重复定义时抛出。"""


class TierConstraintError(PriorityTierError):
    """层级名称、步长或锚点约束不合法、自引用或直接矛盾时抛出。"""


class MissingTierAnchorError(PriorityTierError):
    """必选 before 或 after 锚点指向未登记层级时抛出。"""


class TierCycleError(PriorityTierError):
    """层级偏序约束形成有向环时抛出，携带闭合环路元组。"""

    cycle: tuple[str, ...]

    def __init__(self, cycle: Iterable[str], msg: str | None = None) -> None:
        self.cycle = tuple(cycle)
        super().__init__(msg or f"tier cycle: {' -> '.join(self.cycle)}")


class UnknownTierError(PriorityTierError):
    """解析或登记事件时引用了未定义层级名称。"""


class TierTableFrozenError(PriorityTierError):
    """层级表冻结后尝试新增或修改层级定义时抛出。"""


def _validate_step(step: object) -> int:
    if type(step) is not int or step <= 0:
        raise TierConstraintError(f"step must be positive int, got {step!r}")
    return step


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise TierConstraintError(f"invalid {label}: {value!r}")
    return value


def _normalize_tuple(raw: object, field: str) -> tuple[str, ...]:
    if not isinstance(raw, tuple):
        raise TierConstraintError(f"{field} must be tuple")
    return tuple(sorted({_validate_name(x, f"{field} anchor") for x in raw}))


def _coerce(values: Iterable[str], field: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes, bytearray)):
        raise TierConstraintError(f"{field} cannot be {type(values).__name__}")
    try:
        return tuple(values)
    except TypeError as exc:
        raise TierConstraintError(f"{field} must be iterable") from exc


@dataclass(frozen=True, slots=True)
class TierSpec:
    """单个命名事件优先级层级的不可变声明规格与相对偏序约束。"""

    name: str
    display_name: str = ""
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    before_optional: tuple[str, ...] = ()
    after_optional: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_name(self.name, "tier name")
        if not isinstance(self.display_name, str):
            raise TierConstraintError("display_name must be str")
        norm = tuple(
            _normalize_tuple(getattr(self, f), f) for f in _ANCHOR_FIELDS
        )
        bef, aft = set(norm[0]) | set(norm[2]), set(norm[1]) | set(norm[3])
        if self.name in bef or self.name in aft:
            raise TierConstraintError(f"tier {self.name!r} references itself")
        if both := sorted(bef & aft):
            raise TierConstraintError(f"contradictory anchors: {both}")
        for f, val in zip(_ANCHOR_FIELDS, norm, strict=True):
            object.__setattr__(self, f, val)


PRESET_TIERS: tuple[TierSpec, ...] = (
    TierSpec(TIME_SYNC, display_name="时间同步"),
    TierSpec(DAY_ROLLOVER, display_name="换日", after=(TIME_SYNC,)),
    TierSpec(STATE_CALIBRATION, display_name="状态标定", after=(DAY_ROLLOVER,)),
    TierSpec(ACTION_CHAIN, "行动连锁反应", after=(STATE_CALIBRATION,)),
    TierSpec(SUMMARY_CLEANUP, "摘要与清理", after=(ACTION_CHAIN,)),
    TierSpec(GENERAL_REACTIONS, "一般反应", after=(SUMMARY_CLEANUP,)),
)


def _bind_event[D](
    binder: "_EventBinder",
    name: str,
    trigger: _Trig[D],
    *,
    tier: str,
    scope: core.EventScope = "global",
    order_key: _OrderKey = None,
) -> _EventDec[D]:
    if scope not in ("global", "per-protagonist"):
        raise ValueError(f"unknown event scope {scope!r}")
    if scope == "global":
        if order_key is not None:
            raise ValueError(
                "order_key is only valid for per-protagonist events"
            )
        prio = binder.resolve(tier)
        return core.event(name, cast(core.Trigger[D], trigger), priority=prio)
    prio = binder.resolve(tier)
    return core.event(
        name,
        cast(core.ProtagonistTrigger[D], trigger),
        scope="per-protagonist",
        order_key=order_key,
        priority=prio,
    )


class _EventBinder:
    __slots__ = ()

    def resolve(self, tier: str) -> int:
        raise NotImplementedError

    @overload
    def event[D](
        self,
        name: str,
        trigger: core.Trigger[D],
        *,
        tier: str,
        scope: Literal["global"] = "global",
    ) -> _EventDec[D]: ...

    @overload
    def event[D](
        self,
        name: str,
        trigger: core.ProtagonistTrigger[D],
        *,
        tier: str,
        scope: Literal["per-protagonist"],
        order_key: _OrderKey = None,
    ) -> _EventDec[D]: ...

    def event[D](
        self,
        name: str,
        trigger: _Trig[D],
        *,
        tier: str,
        scope: core.EventScope = "global",
        order_key: _OrderKey = None,
    ) -> _EventDec[D]:
        """解析层级优先级并直接返回 @core.event 装饰器，不包装处理函数。"""
        return _bind_event(
            self, name, trigger, tier=tier, scope=scope, order_key=order_key
        )


@dataclass(frozen=True, slots=True)
class CompiledPriorityTiers(_EventBinder):
    """不可变的已编译优先级层级快照，提供整数解析与零开销事件登记桥接。"""

    ordered_names: tuple[str, ...]
    priorities: Mapping[str, int]
    specs: Mapping[str, TierSpec]
    step: int

    def __post_init__(self) -> None:
        _validate_step(self.step)
        for attr in ("priorities", "specs"):
            val = getattr(self, attr)
            if not isinstance(val, MappingProxyType):
                object.__setattr__(self, attr, MappingProxyType(dict(val)))

    def resolve(self, tier: str) -> int:
        """返回指定层级对应的精确整数优先级，未登记时抛 UnknownTierError。"""
        if not isinstance(tier, str) or tier not in self.priorities:
            raise UnknownTierError(f"unknown priority tier: {tier!r}")
        return self.priorities[tier]

    def __contains__(self, tier: object) -> bool:
        return isinstance(tier, str) and tier in self.priorities

    def __len__(self) -> int:
        return len(self.ordered_names)

    def __iter__(self) -> Iterator[str]:
        return iter(self.ordered_names)


def _find_cycle(rem: set[str], succs: dict[str, set[str]]) -> tuple[str, ...]:
    color: dict[str, int] = {}
    path: list[str] = []

    def _dfs(node: str) -> tuple[str, ...] | None:
        color[node] = 1
        path.append(node)
        for nxt in sorted(succs[node] & rem):
            if (st := color.get(nxt, 0)) == 1:
                return tuple(path[path.index(nxt) :]) + (nxt,)
            if st == 0 and (found := _dfs(nxt)) is not None:
                return found
        path.pop()
        color[node] = 2
        return None

    for start in sorted(rem):
        if color.get(start, 0) == 0 and (found := _dfs(start)) is not None:
            return found
    raise RuntimeError("cycle expected in unresolved priority tiers")


def compile_tiers(
    specs: Iterable[TierSpec], *, step: int = DEFAULT_PRIORITY_STEP
) -> CompiledPriorityTiers:
    """将层级声明按确定性偏序拓扑排序并编译为等间距整数优先级快照。"""
    step = _validate_step(step)
    by_name: dict[str, TierSpec] = {}
    reg_index: dict[str, int] = {}
    for spec in specs:
        if not isinstance(spec, TierSpec):
            raise TierConstraintError("expected TierSpec")
        if (existing := by_name.get(spec.name)) == spec:
            continue
        if existing is not None:
            raise DuplicateTierError(
                f"conflicting definition for tier {spec.name!r}"
            )
        reg_index[spec.name] = len(by_name)
        by_name[spec.name] = spec

    succs: dict[str, set[str]] = {n: set() for n in by_name}
    in_deg: dict[str, int] = {n: 0 for n in by_name}
    for s in by_name.values():
        for targets, rev, req in (
            (s.before, False, True),
            (s.after, True, True),
            (s.before_optional, False, False),
            (s.after_optional, True, False),
        ):
            for t in targets:
                if t not in by_name:
                    if req:
                        raise MissingTierAnchorError(
                            f"tier {s.name!r} references missing anchor {t!r}"
                        )
                    continue
                hi, lo = (t, s.name) if rev else (s.name, t)
                if lo not in succs[hi]:
                    succs[hi].add(lo)
                    in_deg[lo] += 1

    ready = [(reg_index[n], n) for n, d in in_deg.items() if d == 0]
    heapify(ready)
    ordered: list[str] = []
    while ready:
        _, cur = heappop(ready)
        ordered.append(cur)
        for nxt in succs[cur]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                heappush(ready, (reg_index[nxt], nxt))

    if len(ordered) < len(by_name):
        rem = {n for n, d in in_deg.items() if d > 0}
        raise TierCycleError(_find_cycle(rem, succs))

    total = len(ordered)
    prios = {n: (total - 1 - i) * step for i, n in enumerate(ordered)}
    return CompiledPriorityTiers(tuple(ordered), prios, by_name, step)


class PriorityTierTable(_EventBinder):
    """可登记扩展、支持幂等重登与编译冻结的事件优先级层级表。"""

    def __init__(
        self, *, include_presets: bool = True, step: int = DEFAULT_PRIORITY_STEP
    ) -> None:
        self._step = _validate_step(step)
        self._specs: dict[str, TierSpec] = (
            {s.name: s for s in PRESET_TIERS} if include_presets else {}
        )
        self._compiled: CompiledPriorityTiers | None = None
        self._frozen = False

    @property
    def frozen(self) -> bool:
        return self._frozen

    @property
    def step(self) -> int:
        return self._step

    def register_spec(self, spec: TierSpec) -> TierSpec:
        """登记已构造层级规格；相同定义幂等，冻结后拒绝新增或修改。"""
        if not isinstance(spec, TierSpec):
            raise TierConstraintError("expected TierSpec")
        if (existing := self._specs.get(spec.name)) == spec:
            return existing
        if self._frozen:
            raise TierTableFrozenError(
                f"priority tier table is frozen: {spec.name!r}"
            )
        if existing is not None:
            raise DuplicateTierError(
                f"conflicting definition for tier {spec.name!r}"
            )
        self._specs[spec.name] = spec
        self._compiled = None
        return spec

    def register(
        self,
        name: str,
        *,
        display_name: str = "",
        before: Iterable[str] = (),
        after: Iterable[str] = (),
        before_optional: Iterable[str] = (),
        after_optional: Iterable[str] = (),
    ) -> TierSpec:
        """构造并登记命名层级规格。"""
        raw = (before, after, before_optional, after_optional)
        b, a, bo, ao = (
            _coerce(v, f) for v, f in zip(raw, _ANCHOR_FIELDS, strict=True)
        )
        return self.register_spec(TierSpec(name, display_name, b, a, bo, ao))

    def get(self, name: str) -> TierSpec | None:
        return self._specs.get(name)

    def specs(self) -> tuple[TierSpec, ...]:
        return tuple(self._specs.values())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    def copy(self) -> "PriorityTierTable":
        """返回保留步长与登记顺序的全新未冻结独立副本。"""
        cloned = PriorityTierTable(include_presets=False, step=self._step)
        cloned._specs = dict(self._specs)
        return cloned

    def compile(self) -> CompiledPriorityTiers:
        """编译并缓存当前层级表快照，不冻结表本身。"""
        if self._compiled is None:
            self._compiled = compile_tiers(self.specs(), step=self._step)
        return self._compiled

    def freeze(self) -> CompiledPriorityTiers:
        """编译当前层级表并置为冻结态，返回不可变快照。"""
        compiled = self.compile()
        self._frozen = True
        return compiled

    def resolve(self, tier: str) -> int:
        """冻结层级表并返回指定层级的精确整数优先级。"""
        compiled = self.compile()
        priority = compiled.resolve(tier)
        self._frozen = True
        return priority
