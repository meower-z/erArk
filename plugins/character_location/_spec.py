"""
静态地点规格与参数校验子模块（_spec）
====================================
定义不可变可哈希的静态地点元数据规格（LocationSpec / LocationMeta）及目录异常层级，
对地点标识、可选区域、静态标签集、可选容量与冻结附加属性执行启动期严格归一化校验。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from Script.Kernel import core, state as kernel_state


class LocationCatalogError(ValueError):
    """静态地点目录登记、冻结或规格校验错误的公共基类。"""


class DuplicateLocationError(LocationCatalogError):
    """向地点目录重复登记同一地点标识时抛出。"""


class CatalogFrozenError(LocationCatalogError):
    """地点目录冻结后尝试新增或修改地点规格时抛出。"""


def validate_non_empty_str(value: object, field: str) -> str:
    """校验并归一化为非空精确字符串。"""
    if not isinstance(value, str):
        raise TypeError(f"{field} must be str, got {type(value).__name__}")
    normalized = value if type(value) is str else str.__str__(value)
    if not normalized:
        raise ValueError(f"{field} must be a non-empty string")
    return normalized


def normalize_region(value: object) -> str | None:
    """校验并归一化可选区域标识，允许 None 或非空字符串。"""
    if value is None:
        return None
    return validate_non_empty_str(value, "region")


def normalize_tags(raw: object) -> frozenset[str]:
    """校验并归一化静态标签集合，拒绝裸字符串或字节串，返回 frozenset[str]。"""
    if isinstance(raw, (str, bytes, bytearray)):
        raise TypeError(
            f"tags must be an iterable of str, got {type(raw).__name__}"
        )
    if not isinstance(raw, Iterable):
        raise TypeError(
            f"tags must be an iterable of str, got {type(raw).__name__}"
        )
    return frozenset(validate_non_empty_str(item, "tag") for item in raw)


def normalize_capacity(value: object) -> int | None:
    """校验并归一化可选容量上限（None 表示无限，非负整数有效，拒绝 bool）。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"capacity must be int or None, got {type(value).__name__}"
        )
    cap = value if type(value) is int else int(value)
    if cap < 0:
        raise ValueError(f"capacity must be >= 0, got {cap}")
    return cap


def normalize_attributes(raw: object) -> core.StateData:
    """校验并递归冻结静态附加属性映射为可哈希持久化 StateData。"""
    if raw is None:
        return kernel_state.EMPTY_DATA
    if not isinstance(raw, Mapping):
        raise TypeError(
            f"attributes must be a Mapping or None, got {type(raw).__name__}"
        )
    if not raw:
        return kernel_state.EMPTY_DATA
    cleaned: dict[str, core.JSON] = {}
    for key, val in raw.items():
        norm_key = validate_non_empty_str(key, "attribute key")
        cleaned[norm_key] = val
    return core.frozen_data(cleaned)


@dataclass(frozen=True, slots=True)
class LocationSpec:
    """单个地点的不可变静态元数据规格（标识、可选区域、标签集、可选容量与静态属性）。"""

    location_id: str
    region: str | None = None
    tags: frozenset[str] = frozenset()
    capacity: int | None = None
    attributes: Mapping[str, core.JSON] = kernel_state.EMPTY_DATA

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "location_id",
            validate_non_empty_str(self.location_id, "location_id"),
        )
        object.__setattr__(self, "region", normalize_region(self.region))
        object.__setattr__(self, "tags", normalize_tags(self.tags))
        object.__setattr__(self, "capacity", normalize_capacity(self.capacity))
        object.__setattr__(
            self, "attributes", normalize_attributes(self.attributes)
        )

    def has_tag(self, tag: str) -> bool:
        """以 O(1) 判断该地点是否携带指定静态标签。"""
        return isinstance(tag, str) and tag in self.tags

    def attr(self, key: str, default: core.JSON = None) -> core.JSON:
        """以 O(1) 读取该地点的静态附加属性，缺失时返回 default。"""
        if not isinstance(key, str):
            return default
        return self.attributes.get(key, default)


LocationMeta = LocationSpec
""" LocationSpec 的语义别名，表示单个地点的不可变静态元数据 """
