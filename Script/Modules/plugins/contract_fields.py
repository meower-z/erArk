"""
插件清单契约扩展字段解析与校验
==============================
纯标准库实现，解析并严格校验 plugin.toml 中新增的契约字段：
schema_version、[python].entry、[premises] 关闭态默认值、legacy_reads 与 actions。
"""

from __future__ import annotations

from collections.abc import Mapping
import math
from pathlib import Path
import re

from Script.Modules.plugins.extensions import (
    FrozenMapping,
    PluginManifestError,
)

type PremiseOffValue = bool | int | float
type PremiseMap = FrozenMapping

EMPTY_PREMISES: PremiseMap = FrozenMapping({})

_ENTRY_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$"
)
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)*$")
_PREMISE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")


def parse_schema_version(raw: object, source: Path) -> int:
    """校验顶层 schema_version（缺省为 1，须为不小于 1 的精确整数）"""
    if raw is None:
        return 1
    if type(raw) is not int or raw < 1:
        raise PluginManifestError(
            f"{source}: schema_version 必须为不小于 1 的整数，实际为 {raw!r}"
        )
    return raw


def parse_entry(raw: object, source: Path) -> str | None:
    """校验 [python].entry 形如 module.path:ATTR 的契约入口声明"""
    if raw is None:
        return None
    if not isinstance(raw, str) or not _ENTRY_RE.match(raw):
        raise PluginManifestError(
            f"{source}: [python].entry 必须为 'module.path:ATTR' 格式，实际为 {raw!r}"
        )
    return raw


def parse_premises(raw: object, source: Path | None = None) -> PremiseMap:
    """校验并冻结 [premises] 关闭态前提默认真值/数值表"""
    if raw is None:
        return EMPTY_PREMISES
    if not isinstance(raw, Mapping):
        prefix = "" if source is None else f"{source}: "
        raise PluginManifestError(f"{prefix}[premises] 段必须为表")
    out: dict[str, PremiseOffValue] = {}
    for key, value in raw.items():
        prefix = "" if source is None else f"{source}: "
        if not isinstance(key, str) or not _PREMISE_RE.match(key):
            raise PluginManifestError(
                f"{prefix}[premises] 键名格式非法: {key!r}"
            )
        if isinstance(value, bool):
            out[key] = value
        elif isinstance(value, int):
            out[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise PluginManifestError(
                    f"{prefix}[premises].{key} 必须为有限数值，实际为 {value!r}"
                )
            out[key] = value
        else:
            raise PluginManifestError(
                f"{prefix}[premises].{key} 必须为布尔或有限数值，实际为 {value!r}"
            )
    return FrozenMapping(out)


def parse_contract_key_list(
    table: Mapping[str, object], key: str, source: Path
) -> tuple[str, ...]:
    """校验 legacy_reads 或 actions 字符串键列表（去重、非空键名）"""
    raw = table.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PluginManifestError(f"{source}: 字段 {key} 必须为字符串列表")
    items: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str) or not _KEY_RE.match(entry):
            raise PluginManifestError(
                f"{source}: 字段 {key} 包含非法键名 {entry!r}"
            )
        if entry in seen:
            raise PluginManifestError(
                f"{source}: 字段 {key} 包含重复项 {entry!r}"
            )
        seen.add(entry)
        items.append(entry)
    return tuple(items)


def parse_top_default_enabled(raw: object, source: Path) -> bool | None:
    """校验可选顶层 default_enabled 布尔字段"""
    if raw is None:
        return None
    if type(raw) is not bool:
        raise PluginManifestError(
            f"{source}: 顶层 default_enabled 必须为布尔值，实际为 {raw!r}"
        )
    return raw
