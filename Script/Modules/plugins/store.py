"""
可选插件选择的本地持久化存储
============================
把主菜单中的插件开关与由内到外排序偏好以 JSON 存放在游戏根目录的 plugins.json。
解析阶段对缺损或类型异常的字段做边界容错，写入采用同目录临时文件落盘再原子替换。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from Script.Core import game_path_config
from Script.Modules.plugins.registry import PluginSelection

SCHEMA_VERSION = 1
""" plugins.json 的持久化结构版本号 """

DEFAULT_FILENAME = "plugins.json"
""" 默认落盘文件名，位于游戏根目录 """


def parse_selection(raw: object) -> PluginSelection:
    """校验并解析反序列化后的原始 JSON 对象，任何非法或缺失字段均安全降级为默认值"""
    if not isinstance(raw, dict):
        return PluginSelection()

    raw_enabled = raw.get("enabled")
    enabled: dict[str, bool] = {}
    if isinstance(raw_enabled, dict):
        for key, value in raw_enabled.items():
            if isinstance(key, str) and key.strip() and isinstance(value, bool):
                enabled[key.strip()] = value

    raw_order = raw.get("order")
    order: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_order, list):
        for item in raw_order:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    order.append(cleaned)

    return PluginSelection(enabled=enabled, order=tuple(order))


def dump_selection(selection: PluginSelection) -> dict[str, object]:
    """将插件选择快照序列化为可写入 JSON 的字典"""
    return {
        "version": SCHEMA_VERSION,
        "enabled": dict(selection.enabled),
        "order": list(selection.order),
    }


def _format_payload(selection: PluginSelection) -> str:
    return (
        json.dumps(
            dump_selection(selection),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


class PluginStore:
    """管理 plugins.json 的读取、内存缓存与原子写盘"""

    def __init__(self, path: Path | str | None = None) -> None:
        """初始化存储实例；未传 path 时默认指向游戏根目录下的 plugins.json"""
        self._path: Path | None = Path(path) if path is not None else None
        self._cached: PluginSelection | None = None
        self._cached_path: Path | None = None
        self._saved_payload: str | None = None

    @property
    def path(self) -> Path:
        """返回当前生效的持久化文件路径"""
        if self._path is not None:
            return self._path
        return Path(game_path_config.game_path) / DEFAULT_FILENAME

    def load(self) -> PluginSelection:
        """返回缓存中的插件选择；尚未读取或目标路径变化时从磁盘加载"""
        target = self.path
        if self._cached is not None and self._cached_path == target:
            return self._cached
        return self.reload()

    def reload(self) -> PluginSelection:
        """强制从磁盘重新读取 plugins.json；文件缺失或损坏时回退为空选择"""
        target = self.path
        try:
            raw_text = target.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except (OSError, ValueError, UnicodeDecodeError):
            selection = PluginSelection()
            self._cached = selection
            self._cached_path = target
            self._saved_payload = None
            return selection
        selection = parse_selection(raw)
        formatted = _format_payload(selection)
        self._cached = selection
        self._cached_path = target
        self._saved_payload = formatted if raw_text == formatted else None
        return selection

    def save(self, selection: PluginSelection) -> PluginSelection:
        """以临时文件 fsync 加 os.replace 原子写入插件选择，内容未变且文件已存在时跳过写盘"""
        target = self.path
        text = _format_payload(selection)
        if (
            self._cached_path == target
            and self._saved_payload == text
            and target.is_file()
        ):
            self._cached = selection
            return selection

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = handle.name
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        self._cached = selection
        self._cached_path = target
        self._saved_payload = text
        return selection

    def reset(self) -> PluginSelection:
        """清空用户覆盖与排序偏好并立即落盘"""
        return self.save(PluginSelection())


STORE = PluginStore()
""" 全局默认可选插件持久化存储 """
