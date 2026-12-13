"""
前提会话登记与软引用查询（premise_registry）
============================================
维护按当前对局会话活跃归属就地重建的前提表 Script.Core.constant.handle_premise_data，
并提供 <plugin>.<name> 软引用（未启用时仅读清单 [premises] 离线值，零插件导入）与
target:<premise> 交互对象组合器解析。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from Script.Core import constant
from Script.Kernel import contract

if TYPE_CHECKING:
    from Script.Modules.plugins.catalog import ManifestCatalog
    from Script.Modules.plugins.manifest import PluginManifest

PremiseFunc = TypeVar("PremiseFunc", bound=Callable[[int], float])
""" 前提处理函数：参数为角色id，返回前提权重 """
type PremiseHandler = Callable[[int], float]
""" 已登记或解析得到的前提判定函数类型 """

TARGET_PREFIX = "target:"
""" 交互对象组合器前缀：将内层前提改在 activity.target(character_id) 上求值 """

_always_on: dict[str, PremiseHandler] = {}
_by_owner: dict[str, dict[str, PremiseHandler]] = {}
_owners: dict[str, str] = {}
_managed_active: set[str] = set()
_active_owners: tuple[str, ...] = ()
_active_owner_set: frozenset[str] = frozenset()


def rebuild_active_premises(active_owners: tuple[str, ...]) -> None:
    """按常驻基线与当前会话活跃归属顺序就地重建 constant.handle_premise_data"""
    global _active_owners, _active_owner_set
    deduped = tuple(dict.fromkeys(active_owners))
    _active_owners = deduped
    _active_owner_set = frozenset(deduped)
    desired: dict[str, PremiseHandler] = dict(_always_on)
    for owner in deduped:
        bucket = _by_owner.get(owner)
        if bucket is not None:
            desired.update(bucket)
    for key in _managed_active - desired.keys():
        constant.handle_premise_data.pop(key, None)
    for key, fn in desired.items():
        constant.handle_premise_data[key] = fn
    _managed_active.clear()
    _managed_active.update(desired)


contract.on_activate(rebuild_active_premises)


def register_premise(
    premise: str,
    func: PremiseFunc,
    *,
    owner: str | None = None,
    always_on: bool | None = None,
) -> PremiseFunc:
    """
    按前提id登记前提处理函数并同步到当前会话活跃前提表。
    未显式指定 owner 时默认作为常驻旧版前提登记；显式传入 owner 时按会话活跃归属启停。
    前提id已登记时抛出 ValueError。
    """
    if not isinstance(premise, str) or not premise:
        raise ValueError(f"premise must be non-empty str, got {premise!r}")
    if not callable(func):
        raise TypeError(
            f"premise handler for {premise!r} must be callable, got {func!r}"
        )
    is_always_on = (owner is None) if always_on is None else always_on
    if not isinstance(is_always_on, bool):
        raise TypeError(
            f"always_on for {premise!r} must be bool, got {is_always_on!r}"
        )
    existing_owner = _owners.get(premise)
    existing_fn: PremiseHandler | None = None
    if is_always_on:
        existing_fn = constant.handle_premise_data.get(premise)
        if existing_fn is None and existing_owner is not None:
            existing_fn = _by_owner[existing_owner].get(premise)
    else:
        existing_fn = _always_on.get(premise)
        if existing_fn is None and existing_owner is not None:
            existing_fn = _by_owner[existing_owner].get(premise)
    if existing_fn is not None:
        raise ValueError(
            f"前提id {premise} 已注册给 {existing_fn.__module__}.{existing_fn.__qualname__}，"
            f"不能再注册给 {func.__module__}.{func.__qualname__}"
        )
    if is_always_on:
        _always_on[premise] = func
        constant.handle_premise_data[premise] = func
        _managed_active.add(premise)
        return func
    resolved_owner = func.__module__ if owner is None else owner
    if not isinstance(resolved_owner, str) or not resolved_owner:
        raise ValueError(
            f"premise owner must be non-empty str, got {resolved_owner!r}"
        )
    _owners[premise] = resolved_owner
    _by_owner.setdefault(resolved_owner, {})[premise] = func
    if resolved_owner in _active_owner_set:
        rebuild_active_premises(_active_owners)
    return func


def add_premise(
    premise: str,
    *,
    owner: str | None = None,
) -> Callable[[PremiseFunc], PremiseFunc]:
    """
    按前提id注册前提处理函数的装饰器；每个前提id只能注册一次。
    省略 owner 时以常驻旧版前提登记，传入 owner 时按当前会话活跃归属重建启停。
    """

    def decorator(func: PremiseFunc) -> PremiseFunc:
        return register_premise(premise, func, owner=owner)

    return decorator


def unregister_premise(premise: str) -> None:
    """移除已登记的前提处理函数并在当前会话受影响时同步重建"""
    removed_always = _always_on.pop(premise, None) is not None
    if removed_always:
        constant.handle_premise_data.pop(premise, None)
        _managed_active.discard(premise)
    owner = _owners.pop(premise, None)
    if owner is not None:
        bucket = _by_owner.get(owner)
        if bucket is not None:
            bucket.pop(premise, None)
            if not bucket:
                _by_owner.pop(owner, None)
        if owner in _active_owner_set:
            rebuild_active_premises(_active_owners)


def _is_owner_active(
    plugin_id: str,
    manifest: PluginManifest,
    active_owners: frozenset[str],
) -> bool:
    if plugin_id in active_owners:
        return True
    opt = manifest.optional
    return opt is not None and any(mod in active_owners for mod in opt.modules)


def lookup_premise_off_value(
    premise: str,
    *,
    catalog: ManifestCatalog | None = None,
) -> float | None:
    """
    按 <plugin>.<name> 解析未启用插件在 plugin.toml [premises] 声明的离线默认值。
    仅读取已缓存的清单目录，绝不导入未启用插件；若归属插件已启用或未声明则返回 None。
    """
    if "." not in premise:
        return None
    if catalog is None:
        from Script.Modules.plugins import MANIFESTS

        active_catalog = MANIFESTS
    else:
        active_catalog = catalog
    idx = premise.rfind(".")
    while idx > 0:
        plugin_id = premise[:idx]
        manifest = active_catalog.get(plugin_id)
        if manifest is not None:
            if _is_owner_active(plugin_id, manifest, _active_owner_set):
                return None
            raw = manifest.premise_off_value(premise)
            if raw is None:
                return None
            return int(raw) if isinstance(raw, bool) else raw
        idx = premise.rfind(".", 0, idx)
    return None


def _make_target_handler(inner: PremiseHandler) -> PremiseHandler:
    def _eval_target(character_id: int) -> float:
        from Script.Modules.domains import activity

        return inner(activity.target(character_id))

    return _eval_target


def _make_constant_handler(value: float) -> PremiseHandler:
    def _const(_character_id: int) -> float:
        return value

    return _const


def resolve_premise(
    premise: str,
    *,
    catalog: ManifestCatalog | None = None,
) -> PremiseHandler | None:
    """
    解析前提判定函数：优先直查当前会话活跃前提表，其次处理 target:<premise> 组合器，
    最后对未启用插件的 <plugin>.<name> 软引用读取清单 [premises] 离线默认值。
    """
    handler = constant.handle_premise_data.get(premise)
    if handler is not None:
        return handler
    if premise.startswith(TARGET_PREFIX):
        inner = premise[len(TARGET_PREFIX) :]
        if not inner or inner.startswith(TARGET_PREFIX):
            return None
        inner_handler = constant.handle_premise_data.get(inner)
        if inner_handler is not None:
            return _make_target_handler(inner_handler)
        off_value = lookup_premise_off_value(inner, catalog=catalog)
        if off_value is not None:
            return _make_constant_handler(off_value)
        return None
    off_value = lookup_premise_off_value(premise, catalog=catalog)
    if off_value is not None:
        return _make_constant_handler(off_value)
    return None
