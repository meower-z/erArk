"""
插件清单自定义扩展段校验与只读冻结
==================================
纯标准库实现，负责校验 plugin.toml 中 [extensions.<target_plugin_id>] 的键名与表结构，
将任意嵌套表、数组与标量递归冻结为不可变纯数据对象，绝不导入或执行任何插件代码。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import datetime
from pathlib import Path
import re
from types import MappingProxyType

PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
""" 插件逻辑标识格式：小写下划线分段，允许点号命名空间 """

type ExtensionValue = (
    bool
    | int
    | float
    | str
    | datetime.datetime
    | datetime.date
    | datetime.time
    | tuple[ExtensionValue, ...]
    | Mapping[str, ExtensionValue]
)
type ExtensionSection = Mapping[str, ExtensionValue]
type ExtensionMap = Mapping[str, ExtensionSection]

EMPTY_EXTENSIONS: ExtensionMap = MappingProxyType({})
""" 空扩展段只读映射单例 """


class PluginManifestError(ValueError):
    """插件清单缺失、字段非法、扩展段格式错误、标识冲突或依赖存在缺口与环路时抛出。"""


@dataclass(frozen=True, slots=True)
class ManifestExtensionEntry:
    """面向目标插件的只读清单扩展段查询结果项。"""

    plugin_id: str
    enabled: bool
    section: ExtensionSection


def _format_error(source: Path | None, message: str) -> str:
    if source is None:
        return message
    return f"{source}: {message}"


def validate_plugin_id(
    plugin_id: object,
    *,
    field: str = "id",
    source: Path | None = None,
) -> str:
    """校验插件逻辑标识并返回规范字符串，非法时抛出 PluginManifestError。"""
    if (
        not isinstance(plugin_id, str)
        or not plugin_id
        or plugin_id != plugin_id.strip()
        or not PLUGIN_ID_RE.match(plugin_id)
    ):
        raise PluginManifestError(
            _format_error(
                source,
                f"{field} 必须为小写下划线标识（可含点号命名空间），"
                f"实际为 {plugin_id!r}",
            )
        )
    return plugin_id


def freeze_extension_value(
    raw: object,
    *,
    path: str,
    source: Path | None = None,
) -> ExtensionValue:
    """将扩展段内的原始值递归校验并冻结为只读纯数据对象。"""
    if isinstance(raw, Mapping):
        frozen: dict[str, ExtensionValue] = {}
        for key, value in raw.items():
            if not isinstance(key, str):
                raise PluginManifestError(
                    _format_error(source, f"{path} 的键必须为字符串")
                )
            frozen[key] = freeze_extension_value(
                value, path=f"{path}.{key}", source=source
            )
        return MappingProxyType(frozen)
    if isinstance(raw, (list, tuple)):
        return tuple(
            freeze_extension_value(item, path=f"{path}[{idx}]", source=source)
            for idx, item in enumerate(raw)
        )
    if isinstance(
        raw,
        (
            bool,
            int,
            float,
            str,
            datetime.datetime,
            datetime.date,
            datetime.time,
        ),
    ):
        return raw
    raise PluginManifestError(
        _format_error(
            source,
            f"{path} 包含不支持的扩展数据类型: {type(raw).__name__}",
        )
    )


def parse_extensions(raw: object, source: Path | None = None) -> ExtensionMap:
    """校验并冻结 [extensions.<target_plugin_id>] 命名空间下的全部扩展表。"""
    if raw is EMPTY_EXTENSIONS:
        return EMPTY_EXTENSIONS
    if not isinstance(raw, Mapping):
        raise PluginManifestError(
            _format_error(source, "[extensions] 段必须为表")
        )
    if not raw:
        return EMPTY_EXTENSIONS
    frozen_sections: dict[str, ExtensionSection] = {}
    for target_id, raw_section in raw.items():
        valid_target = validate_plugin_id(
            target_id, field="[extensions] 目标插件 id", source=source
        )
        section_path = f"[extensions.{valid_target}]"
        if not isinstance(raw_section, Mapping):
            raise PluginManifestError(
                _format_error(source, f"{section_path} 段必须为表")
            )
        frozen_section = freeze_extension_value(
            raw_section, path=section_path, source=source
        )
        if not isinstance(frozen_section, Mapping):
            raise PluginManifestError(
                _format_error(source, f"{section_path} 段必须为表")
            )
        frozen_sections[valid_target] = frozen_section
    return MappingProxyType(frozen_sections)
