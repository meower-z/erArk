"""
静态地点目录与元数据查询子模块（_catalog）
==========================================
提供启动期构建、冻结后完全不可变的静态地点目录（LocationCatalog），
维护按地点标识 O(1) 检索及区域/标签反向索引，
并与显式 GameState 快照上的 character_location 在场查询配对提供容量与区域纯函数视图，
不向 GameState 写入任何可变模拟状态，零图拓扑与路径移动依赖。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from Script.Kernel import core, state as kernel_state
from plugins.character_location._index import (
    read_headcount,
    read_location_of,
    read_occupants,
)
from plugins.character_location._spec import (
    CatalogFrozenError,
    DuplicateLocationError,
    LocationSpec,
    normalize_tags,
)

if TYPE_CHECKING:
    from plugins.expr_symbols import SymbolRegistryBuilder


class LocationCatalog:
    """启动期构建、冻结后完全不可变的静态地点目录，提供 O(1) 检索与显式快照配对查询。"""

    __slots__ = (
        "_specs",
        "_by_region",
        "_by_tag",
        "_sorted_tags",
        "_location_ids",
        "_regions",
        "_tags",
        "_indexes_dirty",
        "_frozen",
    )

    def __init__(
        self,
        specs: Iterable[LocationSpec] = (),
        *,
        frozen: bool = False,
    ) -> None:
        """初始化静态地点目录，可批量登记初始规格并按需立即冻结。"""
        if not isinstance(frozen, bool):
            raise TypeError(f"frozen must be bool, got {type(frozen).__name__}")
        self._specs: (
            dict[str, LocationSpec] | MappingProxyType[str, LocationSpec]
        ) = {}
        self._by_region: Mapping[str, tuple[str, ...]] = {}
        self._by_tag: Mapping[str, tuple[str, ...]] = {}
        self._sorted_tags: Mapping[str, tuple[str, ...]] = {}
        self._location_ids: tuple[str, ...] = ()
        self._regions: tuple[str, ...] = ()
        self._tags: tuple[str, ...] = ()
        self._indexes_dirty = False
        self._frozen = False
        self.register_many(specs)
        if frozen:
            self.freeze()

    @classmethod
    def from_specs(cls, specs: Iterable[LocationSpec]) -> LocationCatalog:
        """由静态地点规格集合构造并立即返回已冻结的不可变 LocationCatalog。"""
        return cls(specs, frozen=True)

    @property
    def is_frozen(self) -> bool:
        """返回目录是否已冻结为不可变只读快照。"""
        return self._frozen

    def _ensure_mutable(self) -> dict[str, LocationSpec]:
        if self._frozen or not isinstance(self._specs, dict):
            raise CatalogFrozenError("location catalog is frozen")
        return self._specs

    def _ensure_indexes(self) -> None:
        if not self._indexes_dirty:
            return
        by_region_raw: dict[str, list[str]] = {}
        by_tag_raw: dict[str, list[str]] = {}
        sorted_tags: dict[str, tuple[str, ...]] = {}
        for loc_id, spec in self._specs.items():
            if spec.region is not None:
                by_region_raw.setdefault(spec.region, []).append(loc_id)
            if spec.tags:
                ordered_tags = tuple(sorted(spec.tags))
                sorted_tags[loc_id] = ordered_tags
                for tag in ordered_tags:
                    by_tag_raw.setdefault(tag, []).append(loc_id)
        self._by_region = {
            reg: tuple(sorted(locs)) for reg, locs in by_region_raw.items()
        }
        self._by_tag = {
            tag: tuple(sorted(locs)) for tag, locs in by_tag_raw.items()
        }
        self._sorted_tags = sorted_tags
        self._location_ids = tuple(sorted(self._specs))
        self._regions = tuple(sorted(self._by_region))
        self._tags = tuple(sorted(self._by_tag))
        self._indexes_dirty = False

    def register_spec(self, spec: LocationSpec) -> LocationSpec:
        """登记单条 LocationSpec；目录已冻结或标识重复时抛出对应目录异常。"""
        store = self._ensure_mutable()
        if not isinstance(spec, LocationSpec):
            raise TypeError(
                f"spec must be LocationSpec, got {type(spec).__name__}"
            )
        if spec.location_id in store:
            raise DuplicateLocationError(
                f"location {spec.location_id!r} is already registered"
            )
        store[spec.location_id] = spec
        self._indexes_dirty = True
        return spec

    def register(
        self,
        location_id: str,
        *,
        region: str | None = None,
        tags: Iterable[str] = (),
        capacity: int | None = None,
        attributes: Mapping[str, core.JSON] | None = None,
    ) -> LocationSpec:
        """构造并登记单条静态地点规格，返回归一化后的不可变 LocationSpec。"""
        self._ensure_mutable()
        return self.register_spec(
            LocationSpec(
                location_id=location_id,
                region=region,
                tags=normalize_tags(tags),
                capacity=capacity,
                attributes=(
                    kernel_state.EMPTY_DATA
                    if attributes is None
                    else attributes
                ),
            )
        )

    def register_many(
        self, specs: Iterable[LocationSpec]
    ) -> tuple[LocationSpec, ...]:
        """原子批量登记多条 LocationSpec，任一条非法或重复时保持目录原样不变。"""
        store = self._ensure_mutable()
        if isinstance(specs, (LocationSpec, str, bytes, bytearray)):
            raise TypeError(
                "specs must be an iterable of LocationSpec, "
                f"got {type(specs).__name__}"
            )
        batch: list[LocationSpec] = []
        seen: set[str] = set()
        for spec in specs:
            if not isinstance(spec, LocationSpec):
                raise TypeError(
                    f"spec must be LocationSpec, got {type(spec).__name__}"
                )
            loc_id = spec.location_id
            if loc_id in store or loc_id in seen:
                raise DuplicateLocationError(
                    f"location {loc_id!r} is already registered"
                )
            seen.add(loc_id)
            batch.append(spec)
        if batch:
            for spec in batch:
                store[spec.location_id] = spec
            self._indexes_dirty = True
        return tuple(batch)

    def freeze(self) -> LocationCatalog:
        """构建全部反向索引并将目录原地冻结为不可变只读实例，幂等返回自身。"""
        if self._frozen:
            return self
        self._ensure_indexes()
        self._specs = MappingProxyType(dict(self._specs))
        self._by_region = MappingProxyType(dict(self._by_region))
        self._by_tag = MappingProxyType(dict(self._by_tag))
        self._sorted_tags = MappingProxyType(dict(self._sorted_tags))
        self._frozen = True
        return self

    def snapshot(self) -> LocationCatalog:
        """返回不可变已冻结快照；若自身已冻结则零拷贝直接返回自身。"""
        if self._frozen:
            return self
        return LocationCatalog(self._specs.values(), frozen=True)

    def copy(self) -> LocationCatalog:
        """返回独立的可变未冻结副本，供启动期派生扩展使用。"""
        return LocationCatalog(self._specs.values(), frozen=False)

    def get(self, location_id: str | None) -> LocationSpec | None:
        """以 O(1) 按地点标识查询静态元数据规格，未登记或为 None 时返回 None。"""
        if not isinstance(location_id, str):
            return None
        return self._specs.get(location_id)

    def __getitem__(self, location_id: str) -> LocationSpec:
        if not isinstance(location_id, str):
            raise KeyError(location_id)
        return self._specs[location_id]

    def __contains__(self, location_id: object) -> bool:
        return isinstance(location_id, str) and location_id in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    def __iter__(self) -> Iterator[str]:
        self._ensure_indexes()
        return iter(self._location_ids)

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        assert isinstance(other, LocationCatalog)
        return self._specs == other._specs

    def region_of(self, location_id: str | None) -> str | None:
        """以 O(1) 查询指定地点所属区域标识，未登记、未归属或为 None 时返回 None。"""
        spec = self.get(location_id)
        return None if spec is None else spec.region

    def has_tag(self, location_id: str | None, tag: str) -> bool:
        """以 O(1) 判断指定地点是否携带给定静态标签，未登记或非法参数返回 False。"""
        spec = self.get(location_id)
        return spec is not None and spec.has_tag(tag)

    def tags_of(self, location_id: str | None) -> frozenset[str]:
        """以 O(1) 返回指定地点的不可变标签集合，未登记时返回空 frozenset。"""
        spec = self.get(location_id)
        return frozenset() if spec is None else spec.tags

    def sorted_tags_of(self, location_id: str | None) -> tuple[str, ...]:
        """以 O(1) 返回指定地点按字典序升序排列的标签元组，未登记时返回空元组。"""
        if not isinstance(location_id, str):
            return ()
        self._ensure_indexes()
        return self._sorted_tags.get(location_id, ())

    def capacity_of(self, location_id: str | None) -> int | None:
        """以 O(1) 返回指定地点的静态容量上限，未登记或无上限时返回 None。"""
        spec = self.get(location_id)
        return None if spec is None else spec.capacity

    def attributes_of(self, location_id: str | None) -> core.StateData:
        """以 O(1) 返回指定地点的冻结静态附加属性映射，未登记时返回空映射。"""
        spec = self.get(location_id)
        if spec is None:
            return kernel_state.EMPTY_DATA
        return cast(core.StateData, spec.attributes)

    def locations_in_region(self, region: str) -> tuple[str, ...]:
        """通过反向索引以 O(1) 返回归属指定区域的升序地点标识元组。"""
        if not isinstance(region, str) or not region:
            return ()
        self._ensure_indexes()
        return self._by_region.get(region, ())

    def locations_with_tag(self, tag: str) -> tuple[str, ...]:
        """通过反向索引以 O(1) 返回携带指定标签的升序地点标识元组。"""
        if not isinstance(tag, str) or not tag:
            return ()
        self._ensure_indexes()
        return self._by_tag.get(tag, ())

    def locations_with_all_tags(self, tags: Iterable[str]) -> tuple[str, ...]:
        """返回同时携带给定全部标签的升序地点标识元组，空标签集返回全部地点。"""
        req = normalize_tags(tags)
        self._ensure_indexes()
        if not req:
            return self._location_ids
        buckets: list[tuple[str, ...]] = []
        for tag in req:
            bucket = self._by_tag.get(tag)
            if not bucket:
                return ()
            buckets.append(bucket)
        buckets.sort(key=len)
        matched = set(buckets[0])
        for bucket in buckets[1:]:
            matched.intersection_update(bucket)
            if not matched:
                return ()
        return tuple(sorted(matched))

    def locations_with_any_tag(self, tags: Iterable[str]) -> tuple[str, ...]:
        """返回携带给定任一标签的升序地点标识元组，空标签集返回空元组。"""
        req = normalize_tags(tags)
        if not req:
            return ()
        self._ensure_indexes()
        return tuple(
            sorted({loc for tag in req for loc in self._by_tag.get(tag, ())})
        )

    def location_ids(self) -> tuple[str, ...]:
        """以 O(1) 返回全部已登记地点的升序标识元组。"""
        self._ensure_indexes()
        return self._location_ids

    def regions(self) -> tuple[str, ...]:
        """以 O(1) 返回全部已登记非空区域的升序元组。"""
        self._ensure_indexes()
        return self._regions

    def tags(self) -> tuple[str, ...]:
        """以 O(1) 返回全部已登记标签的升序元组。"""
        self._ensure_indexes()
        return self._tags

    def specs(self) -> tuple[LocationSpec, ...]:
        """按地点标识升序返回全部已登记 LocationSpec 元组。"""
        self._ensure_indexes()
        return tuple(self._specs[loc_id] for loc_id in self._location_ids)

    def remaining_capacity(
        self, game: core.GameState, location_id: str | None
    ) -> int | None:
        """结合显式快照在场人数计算地点剩余容量（无上限或未登记返回 None，超容钳位至 0）。"""
        spec = self.get(location_id)
        if spec is None or spec.capacity is None:
            return None
        assert isinstance(location_id, str)
        return max(0, spec.capacity - read_headcount(game, location_id))

    def is_full(self, game: core.GameState, location_id: str | None) -> bool:
        """结合显式快照在场人数判断地点是否已达静态容量上限，无上限或未登记返回 False。"""
        spec = self.get(location_id)
        if spec is None or spec.capacity is None:
            return False
        assert isinstance(location_id, str)
        return read_headcount(game, location_id) >= spec.capacity

    def occupants_in_region(
        self, game: core.GameState, region: str
    ) -> tuple[str, ...]:
        """结合显式快照查询位于指定区域内全部地点的升序活跃角色元组。"""
        locs = self.locations_in_region(region)
        if not locs:
            return ()
        return tuple(
            sorted(
                who for loc_id in locs for who in read_occupants(game, loc_id)
            )
        )

    def headcount_in_region(self, game: core.GameState, region: str) -> int:
        """结合显式快照统计位于指定区域内全部地点的活跃角色总人数。"""
        return sum(
            read_headcount(game, loc_id)
            for loc_id in self.locations_in_region(region)
        )

    def character_region(self, game: core.GameState, who: str) -> str | None:
        """结合显式快照以 O(1) 查询活跃角色当前所在地点的所属区域。"""
        return self.region_of(read_location_of(game, who))

    def character_has_tag(
        self, game: core.GameState, who: str, tag: str
    ) -> bool:
        """结合显式快照以 O(1) 判断活跃角色当前所在地点是否携带指定标签。"""
        return self.has_tag(read_location_of(game, who), tag)

    def bind_expr_symbols(
        self,
        builder: SymbolRegistryBuilder,
        *,
        include_locations: bool | Iterable[str] = False,
    ) -> SymbolRegistryBuilder:
        """可选绑定至 expr_symbols.SymbolRegistryBuilder，注册地点元数据与满员查询符号。"""
        from plugins.character_location._expr_symbols import (
            bind_expr_symbols as _bind,
        )

        return _bind(builder, self, include_locations=include_locations)


EMPTY_CATALOG: LocationCatalog = LocationCatalog(frozen=True)
""" 共享空冻结静态地点目录单例 """
