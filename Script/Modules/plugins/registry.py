"""
可选插件登记表与依赖 DAG 求解器
===============================
纯标准库实现，不导入任何游戏领域或界面模块，确保登记与查询可选插件清单时零副作用。
提供三态激活解析（explicit_on / auto_on / off）、传递前置依赖自动启用、按依赖 DAG
拓扑排序与延迟导入组装。
"""

from __future__ import annotations

import heapq
import importlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType, ModuleType
from typing import Literal

PluginKind = Literal["gameplay", "infra", "tool"]
""" 插件类别：玩法、基础设施或诊断工具 """

PLUGIN_KINDS: frozenset[str] = frozenset(("gameplay", "infra", "tool"))
""" 允许的插件类别集合 """

ActivationState = Literal["explicit_on", "auto_on", "off"]
""" 插件三态激活结果：显式启用、因依赖自动启用或未启用 """


class PluginOrderError(ValueError):
    """插件依赖缺失、存在环路、层级非法或模块与基础加载序冲突时抛出"""


class PluginLoadError(RuntimeError):
    """导入已启用的可选插件模块失败时抛出，携带插件 id 与失败模块名"""

    def __init__(
        self,
        plugin_id: str,
        module_name: str,
        message: str | None = None,
    ) -> None:
        """初始化加载失败异常并记录插件标识与模块全名"""
        self.plugin_id = plugin_id
        self.module_name = module_name
        super().__init__(
            message or f"加载可选插件 {plugin_id} 的模块 {module_name} 失败"
        )


def _validate_token_tuple(
    values: tuple[str, ...], field_name: str, *, allow_empty: bool
) -> None:
    if not isinstance(values, tuple) or (not allow_empty and not values):
        raise ValueError(
            f"{field_name} 必须为{'非空' if not allow_empty else ''}字符串元组"
        )
    for item in values:
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"{field_name} 必须为不含首尾空白的非空字符串")
    if len(set(values)) != len(values):
        raise ValueError(f"{field_name} 不能包含重复项")


def _validate_identity_and_deps(
    plugin_id: str, kind: PluginKind, dependencies: tuple[str, ...]
) -> None:
    if (
        not isinstance(plugin_id, str)
        or not plugin_id
        or plugin_id != plugin_id.strip()
    ):
        raise ValueError("plugin_id 必须为不含首尾空白的非空字符串")
    if kind not in PLUGIN_KINDS:
        raise ValueError(f"无效的插件类别: {kind!r}")
    _validate_token_tuple(dependencies, "dependencies", allow_empty=True)
    if plugin_id in dependencies:
        raise ValueError(f"插件 {plugin_id} 不能依赖自身")


@dataclass(frozen=True, slots=True)
class PluginActivation:
    """单个插件经依赖 DAG 求解后的三态激活状态及依赖它的活跃插件集合"""

    plugin_id: str
    state: ActivationState
    required_by: tuple[str, ...] = ()

    @property
    def is_active(self) -> bool:
        """返回插件本次对局是否实际启用（显式启用或自动启用）"""
        return self.state != "off"


@dataclass(frozen=True, slots=True)
class DagNode:
    """依赖 DAG 求解器的纯数据节点输入"""

    plugin_id: str
    kind: PluginKind
    dependencies: tuple[str, ...]
    direct_enabled: bool
    optional: bool


@dataclass(frozen=True, slots=True)
class AlwaysOnSpec:
    """非可选常驻插件的依赖元数据，供可选插件依赖校验使用"""

    plugin_id: str
    kind: PluginKind = "infra"
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验常驻插件标识、类别与依赖元组"""
        _validate_identity_and_deps(
            self.plugin_id, self.kind, self.dependencies
        )


@dataclass(frozen=True)
class OptionalPluginSpec:
    """单个可选插件的静态清单描述，登记时不导入其任何模块"""

    plugin_id: str
    display_name: str
    description: str = ""
    kind: PluginKind = "gameplay"
    modules: tuple[str, ...] = ()
    default_enabled: bool = False
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验清单字段合法性、类别枚举与依赖无自引用"""
        _validate_identity_and_deps(
            self.plugin_id, self.kind, self.dependencies
        )
        if (
            not isinstance(self.display_name, str)
            or not self.display_name.strip()
        ):
            raise ValueError("display_name 必须为非空字符串")
        if not isinstance(self.description, str):
            raise ValueError("description 必须为字符串")
        _validate_token_tuple(self.modules, "modules", allow_empty=False)


@dataclass(frozen=True)
class PluginSelection:
    """不可变的可选插件显式开关偏好快照"""

    enabled: Mapping[str, bool] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        """冻结开关映射"""
        object.__setattr__(
            self, "enabled", MappingProxyType(dict(self.enabled))
        )

    def is_enabled(self, spec: OptionalPluginSpec) -> bool:
        """返回指定插件在当前选择下是否直接启用，未显式配置时回退到清单默认值"""
        return self.enabled.get(spec.plugin_id, spec.default_enabled)

    def with_enabled(self, plugin_id: str, enabled: bool) -> PluginSelection:
        """返回更新单个插件启用状态后的新选择快照"""
        updated = dict(self.enabled)
        updated[plugin_id] = enabled
        return PluginSelection(enabled=updated)


def resolve_dag(
    nodes: Mapping[str, DagNode],
) -> tuple[Mapping[str, PluginActivation], tuple[str, ...]]:
    """校验插件依赖 DAG 并返回三态激活映射及按依赖拓扑序排列的活跃插件 id 元组"""
    for pid, node in nodes.items():
        for dep in node.dependencies:
            if dep == pid:
                raise PluginOrderError(f"插件 {pid!r} 不能依赖自身")
            dep_node = nodes.get(dep)
            if dep_node is None:
                raise PluginOrderError(
                    f"插件 {pid!r} 依赖的插件 {dep!r} 未注册"
                )
            if not node.optional and dep_node.optional:
                raise PluginOrderError(
                    f"非可选插件 {pid!r} 不能硬依赖可选插件 {dep!r}"
                )
            if node.kind == "infra" and dep_node.kind != "infra":
                raise PluginOrderError(
                    f"基础插件 {pid!r} 不能依赖非基础插件 {dep!r}"
                )

    in_degree = {pid: len(node.dependencies) for pid, node in nodes.items()}
    dependents: dict[str, list[str]] = {pid: [] for pid in nodes}
    for pid, node in nodes.items():
        for dep in node.dependencies:
            dependents[dep].append(pid)

    ready = [pid for pid, deg in in_degree.items() if deg == 0]
    heapq.heapify(ready)
    topo_all: list[str] = []
    while ready:
        pid = heapq.heappop(ready)
        topo_all.append(pid)
        for child in dependents[pid]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                heapq.heappush(ready, child)

    if len(topo_all) != len(nodes):
        cycle_nodes = sorted(pid for pid, deg in in_degree.items() if deg > 0)
        raise PluginOrderError(
            f"插件依赖存在环路，无法确定加载顺序: {', '.join(cycle_nodes)}"
        )

    direct_on = {pid for pid, node in nodes.items() if node.direct_enabled}
    active = set(direct_on)
    for pid in reversed(topo_all):
        if pid in active:
            active.update(nodes[pid].dependencies)

    descendants: dict[str, set[str]] = {pid: set() for pid in active}
    for pid in reversed(topo_all):
        if pid not in active:
            continue
        for dep in nodes[pid].dependencies:
            descendants[dep].add(pid)
            descendants[dep].update(descendants[pid])

    activations: dict[str, PluginActivation] = {}
    for pid in topo_all:
        if pid in active:
            state: ActivationState = (
                "explicit_on" if pid in direct_on else "auto_on"
            )
            req_by = tuple(sorted(descendants[pid]))
        else:
            state = "off"
            req_by = ()
        activations[pid] = PluginActivation(pid, state, req_by)
    return MappingProxyType(activations), tuple(
        pid for pid in topo_all if pid in active
    )


class PluginRegistry:
    """可选插件清单登记表，提供三态激活求解、DAG 拓扑排序与延迟导入组装"""

    def __init__(self) -> None:
        """初始化空登记表"""
        self._specs: dict[str, OptionalPluginSpec] = {}
        self._always_on: dict[str, AlwaysOnSpec] = {}

    def register(self, spec: OptionalPluginSpec) -> OptionalPluginSpec:
        """登记一个可选插件清单；重复 plugin_id 或模块名已被占用时抛出 ValueError"""
        if spec.plugin_id in self._specs or spec.plugin_id in self._always_on:
            raise ValueError(f"可选插件已登记: {spec.plugin_id}")
        spec_mods = set(spec.modules)
        for existing in self._specs.values():
            overlap = spec_mods & set(existing.modules)
            if overlap:
                dup = ", ".join(sorted(overlap))
                raise ValueError(
                    f"可选插件 {spec.plugin_id} 与 {existing.plugin_id} 声明了重复模块: {dup}"
                )
        self._specs[spec.plugin_id] = spec
        return spec

    def register_always_on(
        self,
        plugin_id: str,
        *,
        kind: PluginKind = "infra",
        dependencies: tuple[str, ...] = (),
    ) -> AlwaysOnSpec:
        """登记常驻非可选插件的依赖元数据；完全一致时幂等，冲突时抛出 ValueError"""
        entry = AlwaysOnSpec(plugin_id, kind, dependencies)
        if plugin_id in self._specs:
            raise ValueError(f"插件 {plugin_id} 已登记为可选插件")
        existing = self._always_on.get(plugin_id)
        if existing is not None:
            if existing == entry:
                return existing
            raise ValueError(f"常驻插件已登记且定义冲突: {plugin_id}")
        self._always_on[plugin_id] = entry
        return entry

    def always_on_spec(self, plugin_id: str) -> AlwaysOnSpec | None:
        """按 plugin_id 查询已登记的常驻插件依赖元数据"""
        return self._always_on.get(plugin_id)

    def unregister(self, plugin_id: str) -> bool:
        """按 plugin_id 注销插件清单，返回是否实际移除了条目"""
        removed_spec = self._specs.pop(plugin_id, None) is not None
        removed_always = self._always_on.pop(plugin_id, None) is not None
        return removed_spec or removed_always

    def get(self, plugin_id: str) -> OptionalPluginSpec | None:
        """按 plugin_id 查询已登记的可选插件清单"""
        return self._specs.get(plugin_id)

    def specs(self) -> tuple[OptionalPluginSpec, ...]:
        """按登记顺序返回全部已登记的可选插件清单"""
        return tuple(self._specs.values())

    def base(self) -> PluginRegistry:
        """返回仅包含常驻插件登记项的副本，供基础会话回退使用"""
        base = PluginRegistry()
        base._always_on = dict(self._always_on)
        return base

    def _dag_nodes(self, selection: PluginSelection) -> dict[str, DagNode]:
        nodes: dict[str, DagNode] = {
            pid: DagNode(pid, e.kind, e.dependencies, True, False)
            for pid, e in self._always_on.items()
        }
        for pid, s in self._specs.items():
            nodes[pid] = DagNode(
                pid, s.kind, s.dependencies, selection.is_enabled(s), True
            )
        return nodes

    def resolve_activations(
        self, selection: PluginSelection
    ) -> Mapping[str, PluginActivation]:
        """返回全部已登记可选插件的三态激活状态（自动启用传递前置依赖）"""
        activations, _ = resolve_dag(self._dag_nodes(selection))
        return MappingProxyType({pid: activations[pid] for pid in self._specs})

    def active_plugin_ids(self, selection: PluginSelection) -> tuple[str, ...]:
        """按依赖拓扑序返回全部活跃插件 id 元组（含常驻与已启用可选插件）"""
        _, active_order = resolve_dag(self._dag_nodes(selection))
        return active_order

    def enabled_specs(
        self, selection: PluginSelection
    ) -> tuple[OptionalPluginSpec, ...]:
        """按依赖拓扑序（同级按 plugin_id 排序）返回本次生效的全部可选插件清单"""
        active_order = self.active_plugin_ids(selection)
        return tuple(
            self._specs[pid] for pid in active_order if pid in self._specs
        )

    def disable_with_dependents(
        self, selection: PluginSelection, plugin_id: str
    ) -> PluginSelection:
        """禁用指定插件及其全部活跃依赖方，返回新的选择快照"""
        activation = self.resolve_activations(selection).get(plugin_id)
        updated = dict(selection.enabled)
        updated[plugin_id] = False
        for dep_id in () if activation is None else activation.required_by:
            updated[dep_id] = False
        return PluginSelection(enabled=updated)

    def _plan_from_active(
        self,
        base_modules: Sequence[str],
        active: tuple[OptionalPluginSpec, ...],
        *,
        outer_modules: Sequence[str] = (),
    ) -> tuple[str, ...]:
        base = tuple(base_modules)
        outer = tuple(outer_modules)
        if outer:
            if len(outer) > len(base) or base[-len(outer) :] != outer:
                raise PluginOrderError(
                    "outer_modules 必须为基础加载顺序的连续外层后缀"
                )
            split = len(base) - len(outer)
        else:
            split = len(base)
        if not active:
            return base
        base_set = set(base)
        extra: list[str] = []
        for spec in active:
            overlap = [m for m in spec.modules if m in base_set]
            if overlap:
                dup = ", ".join(overlap)
                raise PluginOrderError(
                    f"可选插件 {spec.plugin_id} 声明的模块已存在于基础加载顺序中: {dup}"
                )
            extra.extend(spec.modules)
        return (*base[:split], *extra, *base[split:])

    def plan_order(
        self,
        base_modules: Sequence[str],
        selection: PluginSelection,
        *,
        outer_modules: Sequence[str] = (),
    ) -> tuple[str, ...]:
        """求解基础模块与已启用可选插件合并后的由内到外模块名序列"""
        return self._plan_from_active(
            base_modules,
            self.enabled_specs(selection),
            outer_modules=outer_modules,
        )

    def resolve_modules(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection,
        *,
        outer_order: Sequence[ModuleType] = (),
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[ModuleType, ...]:
        """按 DAG 拓扑序组装模块元组，基础模块直接复用，仅按需导入已启用可选插件模块"""
        active = self.enabled_specs(selection)
        base_by_name = {mod.__name__: mod for mod in base_order}
        planned = self._plan_from_active(
            tuple(mod.__name__ for mod in base_order),
            active,
            outer_modules=tuple(mod.__name__ for mod in outer_order),
        )
        mod_owner = {
            mod_name: spec.plugin_id
            for spec in active
            for mod_name in spec.modules
        }
        resolved: list[ModuleType] = []
        for mod_name in planned:
            existing = base_by_name.get(mod_name)
            if existing is not None:
                resolved.append(existing)
                continue
            try:
                resolved.append(importer(mod_name))
            except Exception as exc:
                owner = mod_owner.get(mod_name, "")
                raise PluginLoadError(owner, mod_name) from exc
        return tuple(resolved)


REGISTRY = PluginRegistry()
""" 全局默认可选插件登记表 """


def register(spec: OptionalPluginSpec) -> OptionalPluginSpec:
    """向全局默认登记表注册一个可选插件清单"""
    return REGISTRY.register(spec)
