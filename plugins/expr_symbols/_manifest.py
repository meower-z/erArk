"""
插件清单 [extensions.expr_symbols] 缺省值与作用域解析器（_manifest）：
负责将 plugin.toml 中的静态缺省值表解析为精确 Python 符号值（支持 rational/null/序列），
严格拒绝浮点值与非法表结构。
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from plugins.pure_expr import ScalarValue

from plugins.expr_symbols._types import (
    VALID_SCOPES,
    ExprSymbolsError,
    SymbolScope,
    SymbolValue,
)
from plugins.expr_symbols._values import (
    check_scalar_strict,
    validate_symbol_name,
)


def _parse_manifest_value(
    raw: Any, *, plugin_id: str, sym_name: str
) -> SymbolValue:
    if isinstance(raw, Mapping):
        keys = set(raw.keys())
        if keys == {"null"}:
            if type(raw["null"]) is not bool or not raw["null"]:
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} symbol {sym_name!r} requires {{null = true}}"
                )
            return None
        if keys == {"num", "den"}:
            num, den = raw["num"], raw["den"]
            if (
                isinstance(num, bool)
                or isinstance(den, bool)
                or not isinstance(num, int)
                or not isinstance(den, int)
            ):
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} symbol {sym_name!r} requires int num/den"
                )
            if den == 0:
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} symbol {sym_name!r} denominator cannot be 0"
                )
            return Fraction(int(num), int(den))
        raise ExprSymbolsError(
            f"plugin {plugin_id!r} symbol {sym_name!r} unsupported table {sorted(keys)!r}"
        )
    if isinstance(raw, float):
        raise ExprSymbolsError(
            f"plugin {plugin_id!r} symbol {sym_name!r} cannot use float"
        )
    if isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, int):
        return int(raw)
    if isinstance(raw, str):
        return str.__str__(raw)
    if isinstance(raw, (tuple, list)):
        items: list[ScalarValue] = []
        for elem in raw:
            if isinstance(elem, float) or not (
                elem is None or isinstance(elem, (bool, int, str))
            ):
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} symbol {sym_name!r} sequence must hold scalars"
                )
            items.append(check_scalar_strict(elem))
        return tuple(items)
    raise ExprSymbolsError(
        f"plugin {plugin_id!r} symbol {sym_name!r} unsupported value type {type(raw).__name__}"
    )


def parse_manifest_absent_values(
    section: Mapping[str, Any], *, plugin_id: str
) -> tuple[dict[str, SymbolValue], dict[str, SymbolScope]]:
    """解析 [extensions.expr_symbols] 扩展段中的 absent_values 与可选 scopes。"""
    if not isinstance(section, Mapping):
        raise ExprSymbolsError(
            f"plugin {plugin_id!r} expr_symbols extension must be a mapping"
        )
    if "absent_values" not in section:
        if "scopes" in section:
            raise ExprSymbolsError(
                f"plugin {plugin_id!r} declares scopes without absent_values"
            )
        return ({}, {})
    raw_absent = section["absent_values"]
    if not isinstance(raw_absent, Mapping):
        raise ExprSymbolsError(
            f"plugin {plugin_id!r} absent_values must be a mapping"
        )
    absent_values: dict[str, SymbolValue] = {
        (name := validate_symbol_name(k)): _parse_manifest_value(
            v, plugin_id=plugin_id, sym_name=name
        )
        for k, v in raw_absent.items()
    }
    scopes: dict[str, SymbolScope] = {}
    if "scopes" in section:
        raw_scopes = section["scopes"]
        if not isinstance(raw_scopes, Mapping):
            raise ExprSymbolsError(
                f"plugin {plugin_id!r} scopes must be a mapping"
            )
        for raw_name, raw_scope in raw_scopes.items():
            name = validate_symbol_name(raw_name)
            if name not in absent_values:
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} scope declared for unknown symbol {name!r}"
                )
            if not isinstance(raw_scope, str) or raw_scope not in VALID_SCOPES:
                raise ExprSymbolsError(
                    f"plugin {plugin_id!r} symbol {name!r} invalid scope {raw_scope!r}"
                )
            scopes[name] = "character" if raw_scope == "character" else "global"
    return (absent_values, scopes)
