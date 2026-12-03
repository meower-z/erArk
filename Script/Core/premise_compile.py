"""静态前提表与配置集合的预编译数据结构：消除运行期重复排序与字符串解析。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
import itertools
from typing import Any, TypeVar, overload

PREMISE_KIND_NORMAL = 0
""" 普通注册函数前提 """
PREMISE_KIND_CVP = 1
""" 综合数值前提（CVP） """
PREMISE_KIND_WEIGHT = 2
""" 固定权重前提（CVP_*_Weight|0_*） """

PremiseHandler = Callable[[int], float]
""" 前提判定函数签名 """
TEntry = TypeVar("TEntry")
_MISSING: object = object()
""" 缺省参数哨兵对象 """
_REGISTRY_VERSION_COUNTER = itertools.count(1)
""" 进程内全局单调递增的注册表版本计数器，避免不同注册表实例或历次变更版本碰撞 """


class OrderedFrozenSet(frozenset[str]):
    """保留插入顺序且支持下标访问与 O(1) 成员判定的不可变字符串集合。"""

    __slots__ = ("_order",)
    _order: tuple[str, ...]

    def __new__(cls, items: Iterable[str] = ()) -> OrderedFrozenSet:
        """按首次出现顺序构造不可变集合并固化顺序元组。"""
        seen: set[str] = set()
        ordered: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                ordered.append(item)
        self = super().__new__(cls, ordered)
        self._order = tuple(ordered)
        return self

    def __iter__(self) -> Iterator[str]:
        """按固化插入顺序迭代元素。"""
        return iter(self._order)

    @overload
    def __getitem__(self, index: int) -> str: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[str, ...]: ...

    def __getitem__(self, index: int | slice) -> str | tuple[str, ...]:
        """按整数下标或切片访问固化顺序中的元素。"""
        return self._order[index]

    def __reduce__(
        self,
    ) -> tuple[type[OrderedFrozenSet], tuple[tuple[str, ...]]]:
        """支持序列化还原，保留元素顺序。"""
        return (type(self), (self._order,))


class PremiseRegistry(dict[str, PremiseHandler]):
    """带版本号追踪的前提处理器注册表，供预编译描述在注册表变更时自动重绑。"""

    version: int

    def __init__(self, *args: object, **kwargs: PremiseHandler) -> None:
        """初始化空或带初始项的前提注册表，并分配全局唯一的初始版本号。"""
        super().__init__(*args, **kwargs)
        self.version = next(_REGISTRY_VERSION_COUNTER)

    def _bump_version(self) -> None:
        """推进全局单调版本号，使所有已绑定前提描述符缓存失效。"""
        self.version = next(_REGISTRY_VERSION_COUNTER)

    def __setitem__(self, key: str, value: PremiseHandler) -> None:
        """写入处理器并递增全局版本号。"""
        super().__setitem__(key, value)
        self._bump_version()

    def __delitem__(self, key: str) -> None:
        """删除处理器并递增全局版本号。"""
        super().__delitem__(key)
        self._bump_version()

    @overload
    def pop(self, key: str, /) -> PremiseHandler: ...

    @overload
    def pop(self, key: str, default: PremiseHandler, /) -> PremiseHandler: ...

    @overload
    def pop(self, key: str, default: TEntry, /) -> PremiseHandler | TEntry: ...

    def pop(
        self, key: str, default: object = _MISSING, /
    ) -> PremiseHandler | object:
        """弹出指定前提并在实际移除时递增全局版本号。"""
        existed = key in self
        if default is _MISSING:
            result = super().pop(key)
        else:
            result = super().pop(key, default)
        if existed:
            self._bump_version()
        return result

    def popitem(self) -> tuple[str, PremiseHandler]:
        """弹出末尾项并递增全局版本号。"""
        item = super().popitem()
        self._bump_version()
        return item

    def clear(self) -> None:
        """清空注册表并在非空时递增全局版本号。"""
        if self:
            super().clear()
            self._bump_version()

    def update(self, *args: object, **kwargs: PremiseHandler) -> None:
        """批量更新注册表并递增全局版本号。"""
        super().update(*args, **kwargs)
        self._bump_version()

    def __ior__(self, other: Any, /) -> PremiseRegistry:
        """原位并集更新注册表并递增全局版本号。"""
        result = super().__ior__(other)
        if result is NotImplemented:
            return NotImplemented
        self._bump_version()
        return self

    @overload
    def setdefault(
        self, key: str, default: PremiseHandler, /
    ) -> PremiseHandler: ...

    @overload
    def setdefault(
        self, key: str, default: None = None, /
    ) -> PremiseHandler | None: ...

    def setdefault(
        self, key: str, default: PremiseHandler | None = None, /
    ) -> PremiseHandler | None:
        """按标准字典语义缺项写入默认值（默认 None），实际插入时递增全局版本号。"""
        if key in self:
            return self[key]
        stored: Any = default
        super().__setitem__(key, stored)
        self._bump_version()
        return default


@dataclass(frozen=True, slots=True)
class CompiledPremise:
    """单条前提的预解析不可变描述符，保存前缀、类型、CVP 分片、固定权重与处理器引用。"""

    name: str
    is_high: bool
    kind: int
    cvp_parts: tuple[str, ...]
    fixed_weight: int
    handler: PremiseHandler | None = None


_SYNTAX_CACHE: dict[str, CompiledPremise] = {}
""" 进程内按前提名驻留的语法级预解析缓存 """
_BOUND_CACHE_VERSION: int = -1
""" 已绑定处理器缓存对应的注册表版本号 """
_BOUND_CACHE: dict[str, CompiledPremise] = {}
""" 当前注册表版本下的已绑定描述符驻留缓存 """


def compile_premise(name: str) -> CompiledPremise:
    """将单条前提字符串预解析为不可变描述符并按名称驻留复用。"""
    cached = _SYNTAX_CACHE.get(name)
    if cached is not None:
        return cached
    is_high = name.startswith("high_")
    if "CVP" in name:
        parts = tuple(name.split("_")[1:])
        if len(parts) > 1 and parts[1] == "Weight|0":
            raw_weight = int(parts[-1])
            clamped = max(1, min(raw_weight, 999))
            entry = CompiledPremise(
                name=name,
                is_high=is_high,
                kind=PREMISE_KIND_WEIGHT,
                cvp_parts=parts,
                fixed_weight=clamped,
            )
        else:
            entry = CompiledPremise(
                name=name,
                is_high=is_high,
                kind=PREMISE_KIND_CVP,
                cvp_parts=parts,
                fixed_weight=0,
            )
    else:
        entry = CompiledPremise(
            name=name,
            is_high=is_high,
            kind=PREMISE_KIND_NORMAL,
            cvp_parts=(),
            fixed_weight=0,
        )
    _SYNTAX_CACHE[name] = entry
    return entry


def _bind_item(
    item: CompiledPremise,
    registry: Mapping[str, PremiseHandler],
    version: int,
) -> CompiledPremise:
    """为单条普通前提绑定处理器引用；在版本化注册表下复用驻留对象。"""
    if item.kind != PREMISE_KIND_NORMAL:
        return item
    if version >= 0:
        global _BOUND_CACHE_VERSION
        if _BOUND_CACHE_VERSION != version:
            _BOUND_CACHE.clear()
            _BOUND_CACHE_VERSION = version
        cached = _BOUND_CACHE.get(item.name)
        if cached is not None:
            return cached
        bound = CompiledPremise(
            name=item.name,
            is_high=item.is_high,
            kind=item.kind,
            cvp_parts=item.cvp_parts,
            fixed_weight=item.fixed_weight,
            handler=registry.get(item.name),
        )
        _BOUND_CACHE[item.name] = bound
        return bound
    return CompiledPremise(
        name=item.name,
        is_high=item.is_high,
        kind=item.kind,
        cvp_parts=item.cvp_parts,
        fixed_weight=item.fixed_weight,
        handler=registry.get(item.name),
    )


class CompiledPremises(frozenset[str]):
    """预排序、预解析的不可变前提集合，兼容 frozenset 运算并缓存预绑定描述符元组。"""

    __slots__ = (
        "items",
        "_bound_version",
        "_bound_items",
    )
    items: tuple[CompiledPremise, ...]
    _bound_version: int
    _bound_items: tuple[CompiledPremise, ...]

    def __new__(cls, raw: Iterable[str] = ()) -> CompiledPremises:
        """从前提名迭代源构建去重且字典序固化的不可变前提集。"""
        sorted_names = sorted(set(raw))
        self = super().__new__(cls, sorted_names)
        items = tuple(compile_premise(name) for name in sorted_names)
        self.items = items
        self._bound_version = -1
        self._bound_items = items
        return self

    def resolve(
        self, registry: Mapping[str, PremiseHandler]
    ) -> tuple[CompiledPremise, ...]:
        """返回已绑定当前注册表处理器的不可变描述符元组。"""
        version = getattr(registry, "version", -1)
        if version >= 0 and self._bound_version == version:
            return self._bound_items
        bound = tuple(
            _bind_item(item, registry, version) for item in self.items
        )
        if version >= 0:
            self._bound_items = bound
            self._bound_version = version
        return bound

    def __reduce__(
        self,
    ) -> tuple[type[CompiledPremises], tuple[tuple[str, ...]]]:
        """支持序列化还原，保留全部预编译字段。"""
        return (type(self), (tuple(item.name for item in self.items),))


EMPTY_COMPILED_PREMISES: CompiledPremises = CompiledPremises(())
""" 空前提集单例 """
_PARSED_STR_CACHE: dict[tuple[str, str], CompiledPremises] = {}
""" 静态前提字符串按 (分隔符, 原串) 驻留的预编译前提集缓存 """


def compile_premises(raw: Iterable[str]) -> CompiledPremises:
    """将前提集合编译为 CompiledPremises；已是预编译对象时直接原样返回。"""
    if type(raw) is CompiledPremises:
        return raw
    if not raw:
        return EMPTY_COMPILED_PREMISES
    return CompiledPremises(raw)


def parse_premise_str(raw: str, sep: str) -> CompiledPremises:
    """按分隔符拆分静态前提串并驻留复用不可变 CompiledPremises。"""
    key = (sep, raw)
    cached = _PARSED_STR_CACHE.get(key)
    if cached is not None:
        return cached
    compiled = CompiledPremises(raw.split(sep) if sep in raw else (raw,))
    _PARSED_STR_CACHE[key] = compiled
    return compiled


def merge_premise_str(
    existing: Iterable[str] | None, raw: str, sep: str
) -> CompiledPremises:
    """将新前提串并入已有前提集后返回不可变 CompiledPremises。"""
    if not existing:
        return parse_premise_str(raw, sep)
    parts = raw.split(sep) if sep in raw else (raw,)
    return CompiledPremises((*existing, *parts))


def split_gain_need(need: str) -> tuple[str, ...]:
    """将素质获得需求串按 & 预拆分为不可变条件元组。"""
    if "&" not in need:
        return (need,)
    return tuple(need.split("&"))
