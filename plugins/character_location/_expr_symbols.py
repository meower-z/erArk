"""
角色所在地点插件的可选 expr_symbols 集成子模块（_expr_symbols）
==============================================================
仅在调用 bind_expr_symbols 时延迟导入 plugins.expr_symbols，
使 character_location 在未启用 expr_symbols 时保持零运行时依赖。
基于冻结后的 LocationCatalog 快照与显式状态在场查询，
向 SymbolRegistryBuilder 暴露角色当前地点、区域、标签、人数、容量与满员查询符号，
并支持按需绑定特定地点的全局静态折叠与动态在场查询符号。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from plugins.character_location._catalog import EMPTY_CATALOG, LocationCatalog
from plugins.character_location._index import (
    LOCATION_KEY,
    read_headcount,
    read_location_of,
)

if TYPE_CHECKING:
    from plugins.expr_symbols import SymbolRegistryBuilder

_PLUGIN_ID = "character_location"

SYMBOL_PREFIX = "character_location."
""" character_location 在 expr_symbols 中的统一符号命名空间前缀 """
SYM_LOCATION = "character_location.location"
""" 角色当前所在地点标识符号（scalar，character 作用域，缺省 None） """
SYM_REGION = "character_location.region"
""" 角色当前所在地点所属区域符号（scalar，character 作用域，缺省 None） """
SYM_TAGS = "character_location.tags"
""" 角色当前所在地点静态标签元组符号（container，character 作用域，缺省空元组） """
SYM_CAPACITY = "character_location.capacity"
""" 角色当前所在地点静态容量上限符号（scalar，character 作用域，缺省 None） """
SYM_HEADCOUNT = "character_location.headcount"
""" 角色当前所在地点实时在场人数符号（rational，character 作用域，缺省 0） """
SYM_REMAINING_CAPACITY = "character_location.remaining_capacity"
""" 角色当前所在地点剩余容量符号（scalar，character 作用域，缺省 None） """
SYM_IS_FULL = "character_location.is_full"
""" 角色当前所在地点是否已满员符号（bool，character 作用域，缺省 False） """

LOCATION_SYMBOL_NAMES: tuple[str, ...] = (
    SYM_LOCATION,
    SYM_REGION,
    SYM_TAGS,
    SYM_CAPACITY,
    SYM_HEADCOUNT,
    SYM_REMAINING_CAPACITY,
    SYM_IS_FULL,
)
""" character_location 默认向 expr_symbols 注册的全部角色作用域符号名 """

EXPR_SYMBOL_ABSENT_VALUES: Mapping[str, Any] = MappingProxyType(
    {
        SYM_LOCATION: None,
        SYM_REGION: None,
        SYM_TAGS: (),
        SYM_CAPACITY: None,
        SYM_HEADCOUNT: 0,
        SYM_REMAINING_CAPACITY: None,
        SYM_IS_FULL: False,
    }
)
""" character_location 角色作用域符号在未绑定时的静态缺省值表 """


def declare_expr_symbol_fallbacks(
    builder: SymbolRegistryBuilder,
) -> SymbolRegistryBuilder:
    """向 SymbolRegistryBuilder 声明 character_location 默认符号的消费侧静态回退缺省值。"""
    from plugins.expr_symbols import SymbolRegistryBuilder as _Builder

    if not isinstance(builder, _Builder):
        raise TypeError(
            f"expected SymbolRegistryBuilder, got {type(builder).__name__}"
        )
    for sym_name, absent_val in EXPR_SYMBOL_ABSENT_VALUES.items():
        builder.declare_fallback(sym_name, absent_val)
    return builder


def location_symbol_name(location_id: str, field: str) -> str:
    """构造特定地点全局符号名（character_location.loc.<location_id>.<field>）。"""
    if not isinstance(location_id, str) or not location_id:
        raise ValueError("location_id must be a non-empty string")
    if not isinstance(field, str) or not field:
        raise ValueError("field must be a non-empty string")
    return f"{SYMBOL_PREFIX}loc.{location_id}.{field}"


def _resolve_selected_locations(
    snap: LocationCatalog,
    include_locations: bool | Iterable[str],
) -> tuple[str, ...]:
    if isinstance(include_locations, bool):
        return snap.location_ids() if include_locations else ()
    if isinstance(include_locations, (str, bytes, bytearray)):
        raise TypeError(
            "include_locations must be bool or iterable of str, "
            f"got {type(include_locations).__name__}"
        )
    if not isinstance(include_locations, Iterable):
        raise TypeError(
            "include_locations must be bool or iterable of str, "
            f"got {type(include_locations).__name__}"
        )
    selected: list[str] = []
    seen: set[str] = set()
    for raw_id in include_locations:
        if not isinstance(raw_id, str):
            raise TypeError(
                f"location_id must be str, got {type(raw_id).__name__}"
            )
        loc_id = raw_id if type(raw_id) is str else str.__str__(raw_id)
        if loc_id not in snap:
            raise KeyError(loc_id)
        if loc_id not in seen:
            seen.add(loc_id)
            selected.append(loc_id)
    selected.sort()
    return tuple(selected)


def _bind_single_location(
    builder: SymbolRegistryBuilder,
    snap: LocationCatalog,
    loc_id: str,
) -> None:
    spec = snap[loc_id]
    builder.register_const(
        location_symbol_name(loc_id, "region"),
        spec.region,
        kind="scalar",
        scope="global",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
    )
    builder.register_const(
        location_symbol_name(loc_id, "tags"),
        snap.sorted_tags_of(loc_id),
        kind="container",
        scope="global",
        absent_value=(),
        owner_plugin=_PLUGIN_ID,
    )
    builder.register_const(
        location_symbol_name(loc_id, "capacity"),
        spec.capacity,
        kind="scalar",
        scope="global",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
    )

    def _loc_headcount(state: Any, _who: str | None) -> int:
        return read_headcount(state, loc_id)

    builder.register_formula_callback(
        location_symbol_name(loc_id, "headcount"),
        _loc_headcount,
        scope="global",
        absent_value=0,
        owner_plugin=_PLUGIN_ID,
        reason="query character_location occupancy index headcount",
    )

    if spec.capacity is None:
        builder.register_const(
            location_symbol_name(loc_id, "remaining_capacity"),
            None,
            kind="scalar",
            scope="global",
            absent_value=None,
            owner_plugin=_PLUGIN_ID,
        )
        builder.register_const(
            location_symbol_name(loc_id, "is_full"),
            False,
            kind="bool",
            scope="global",
            absent_value=False,
            owner_plugin=_PLUGIN_ID,
        )
        return

    cap = spec.capacity

    def _loc_remaining(state: Any, _who: str | None) -> int:
        rem = cap - read_headcount(state, loc_id)
        return rem if rem > 0 else 0

    def _loc_is_full(state: Any, _who: str | None) -> bool:
        return read_headcount(state, loc_id) >= cap

    builder.register_value_callback(
        location_symbol_name(loc_id, "remaining_capacity"),
        _loc_remaining,
        kind="scalar",
        scope="global",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
        reason="query static capacity minus live occupancy",
    )
    builder.register_bool_callback(
        location_symbol_name(loc_id, "is_full"),
        _loc_is_full,
        scope="global",
        absent_value=False,
        owner_plugin=_PLUGIN_ID,
        reason="query static capacity fullness against live occupancy",
    )


def bind_expr_symbols(
    builder: SymbolRegistryBuilder,
    catalog: LocationCatalog | None = None,
    *,
    include_locations: bool | Iterable[str] = False,
) -> SymbolRegistryBuilder:
    """将地点与静态目录查询符号绑定至 expr_symbols.SymbolRegistryBuilder（完全可选）。"""
    from plugins.expr_symbols import SymbolRegistryBuilder as _Builder

    if not isinstance(builder, _Builder):
        raise TypeError(
            f"expected SymbolRegistryBuilder, got {type(builder).__name__}"
        )
    if catalog is None:
        snap = EMPTY_CATALOG
    elif isinstance(catalog, LocationCatalog):
        snap = catalog.snapshot()
    else:
        raise TypeError(
            f"catalog must be LocationCatalog or None, got {type(catalog).__name__}"
        )
    selected_locations = _resolve_selected_locations(snap, include_locations)

    def _cb_region(state: Any, who: str | None) -> str | None:
        if who is None:
            return None
        return snap.region_of(read_location_of(state, who))

    def _cb_tags(state: Any, who: str | None) -> tuple[str, ...]:
        if who is None:
            return ()
        return snap.sorted_tags_of(read_location_of(state, who))

    def _cb_capacity(state: Any, who: str | None) -> int | None:
        if who is None:
            return None
        return snap.capacity_of(read_location_of(state, who))

    def _cb_headcount(state: Any, who: str | None) -> int:
        if who is None:
            return 0
        loc = read_location_of(state, who)
        return 0 if loc is None else read_headcount(state, loc)

    def _cb_remaining_capacity(state: Any, who: str | None) -> int | None:
        if who is None:
            return None
        loc = read_location_of(state, who)
        return None if loc is None else snap.remaining_capacity(state, loc)

    def _cb_is_full(state: Any, who: str | None) -> bool:
        if who is None:
            return False
        loc = read_location_of(state, who)
        return False if loc is None else snap.is_full(state, loc)

    builder.register_char_field(
        SYM_LOCATION,
        LOCATION_KEY,
        kind="scalar",
        default=None,
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
    )
    builder.register_value_callback(
        SYM_REGION,
        _cb_region,
        kind="scalar",
        scope="character",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
        reason="lookup character location region in frozen LocationCatalog",
    )
    builder.register_value_callback(
        SYM_TAGS,
        _cb_tags,
        kind="container",
        scope="character",
        absent_value=(),
        owner_plugin=_PLUGIN_ID,
        reason="lookup character location tags in frozen LocationCatalog",
    )
    builder.register_value_callback(
        SYM_CAPACITY,
        _cb_capacity,
        kind="scalar",
        scope="character",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
        reason="lookup character location capacity in frozen LocationCatalog",
    )
    builder.register_formula_callback(
        SYM_HEADCOUNT,
        _cb_headcount,
        scope="character",
        absent_value=0,
        owner_plugin=_PLUGIN_ID,
        reason="lookup character location headcount from occupancy index",
    )
    builder.register_value_callback(
        SYM_REMAINING_CAPACITY,
        _cb_remaining_capacity,
        kind="scalar",
        scope="character",
        absent_value=None,
        owner_plugin=_PLUGIN_ID,
        reason="compute character location remaining capacity",
    )
    builder.register_bool_callback(
        SYM_IS_FULL,
        _cb_is_full,
        scope="character",
        absent_value=False,
        owner_plugin=_PLUGIN_ID,
        reason="check character location fullness against static capacity",
    )

    for loc_id in selected_locations:
        _bind_single_location(builder, snap, loc_id)

    return builder
