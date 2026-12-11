"""
可选插件登记表与加载顺序求解器
==============================
纯标准库实现，不导入任何游戏领域或界面模块，确保登记与查询可选插件清单时零副作用。
支持按插槽锚点（after_inner / before_outer / before_reset / outermost）、玩家自定义顺序与
显式 before/after 约束进行拓扑求解，并在组装阶段按需延迟导入已启用插件模块。
"""

from __future__ import annotations

import heapq
import importlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType, ModuleType
from typing import Literal

PluginSlot = Literal[
    "after_inner",
    "before_outer",
    "before_reset",
    "outermost",
]
""" 可选插件相对基础加载顺序的默认锚点插槽 """

SLOT_RANK: Mapping[PluginSlot, int] = MappingProxyType(
    {
        "after_inner": 0,
        "before_outer": 1,
        "before_reset": 2,
        "outermost": 3,
    }
)
""" 插槽由内到外的排序权重 """

_RESET_MODULE = "Script.Modules.save_load.reset"
_OUTER_ANCHOR = "Script.Modules.gameplay_resolution.cloth_see"
_TK_UI_PREFIX = "Script.Modules.tk_ui."


class PluginOrderError(ValueError):
    """可选插件声明的 before/after 顺序约束存在环路或与基础模块冲突时抛出"""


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


@dataclass(frozen=True)
class OptionalPluginSpec:
    """单个可选插件的静态清单描述，登记时不导入其任何模块"""

    plugin_id: str
    display_name: str
    description: str = ""
    modules: tuple[str, ...] = ()
    default_enabled: bool = False
    slot: PluginSlot = "outermost"
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验清单字段合法性、插槽枚举与约束无自引用冲突"""
        if (
            not isinstance(self.plugin_id, str)
            or not self.plugin_id
            or self.plugin_id != self.plugin_id.strip()
        ):
            raise ValueError("plugin_id 必须为不含首尾空白的非空字符串")
        if (
            not isinstance(self.display_name, str)
            or not self.display_name.strip()
        ):
            raise ValueError("display_name 必须为非空字符串")
        if not isinstance(self.description, str):
            raise ValueError("description 必须为字符串")
        _validate_token_tuple(self.modules, "modules", allow_empty=False)
        if len(set(self.modules)) != len(self.modules):
            raise ValueError("modules 不能包含重复模块名")
        if self.slot not in SLOT_RANK:
            raise ValueError(f"无效的插件插槽: {self.slot!r}")
        _validate_token_tuple(self.before, "before", allow_empty=True)
        _validate_token_tuple(self.after, "after", allow_empty=True)
        _validate_token_tuple(
            self.dependencies, "dependencies", allow_empty=True
        )
        if self.plugin_id in self.dependencies:
            raise ValueError(f"可选插件 {self.plugin_id} 不能依赖自身")
        self_targets = {self.plugin_id, *self.modules}
        if self_targets & (set(self.before) | set(self.after)):
            raise ValueError(f"可选插件 {self.plugin_id} 不能约束自身顺序")
        if set(self.before) & set(self.after):
            raise ValueError(
                f"可选插件 {self.plugin_id} 的 before 与 after 包含冲突目标"
            )


@dataclass(frozen=True)
class PluginSelection:
    """不可变的可选插件开关与由内到外顺序偏好快照"""

    enabled: Mapping[str, bool] = field(
        default_factory=lambda: MappingProxyType({})
    )
    order: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """冻结开关映射并对顺序元组去重"""
        clean_enabled = {key: value for key, value in self.enabled.items()}
        clean_order = tuple(dict.fromkeys(self.order))
        object.__setattr__(self, "enabled", MappingProxyType(clean_enabled))
        object.__setattr__(self, "order", clean_order)

    def is_enabled(self, spec: OptionalPluginSpec) -> bool:
        """返回指定插件在当前选择下是否启用，未显式配置时回退到清单默认值"""
        return self.enabled.get(spec.plugin_id, spec.default_enabled)

    def with_enabled(self, plugin_id: str, enabled: bool) -> PluginSelection:
        """返回更新单个插件启用状态后的新选择快照"""
        updated = dict(self.enabled)
        updated[plugin_id] = enabled
        return PluginSelection(enabled=updated, order=self.order)

    def with_order(self, order: Sequence[str]) -> PluginSelection:
        """返回替换插件顺序偏好后的新选择快照"""
        return PluginSelection(enabled=self.enabled, order=tuple(order))


def _base_anchors(base: tuple[str, ...]) -> dict[PluginSlot, int]:
    base_index = {name: idx for idx, name in enumerate(base)}
    outermost = len(base)
    before_reset = base_index.get(_RESET_MODULE, outermost)
    before_outer = base_index.get(_OUTER_ANCHOR, before_reset)
    after_inner = next(
        (
            idx
            for idx, name in enumerate(base)
            if name.startswith(_TK_UI_PREFIX)
        ),
        before_outer,
    )
    return {
        "after_inner": after_inner,
        "before_outer": before_outer,
        "before_reset": before_reset,
        "outermost": outermost,
    }


def _build_active_graph(
    active: tuple[OptionalPluginSpec, ...],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    active_by_id = {spec.plugin_id: spec for spec in active}
    mod_owner = {m: s.plugin_id for s in active for m in s.modules}
    succs: dict[str, set[str]] = {pid: set() for pid in active_by_id}
    preds: dict[str, set[str]] = {pid: set() for pid in active_by_id}
    for spec in active:
        pid = spec.plugin_id
        for targets, is_before in ((spec.before, True), (spec.after, False)):
            for target in targets:
                other = (
                    target if target in active_by_id else mod_owner.get(target)
                )
                if other is None:
                    continue
                if other == pid:
                    raise PluginOrderError(f"可选插件 {pid} 存在自引用顺序约束")
                src, dst = (pid, other) if is_before else (other, pid)
                succs[src].add(dst)
                preds[dst].add(src)
    return succs, preds


def _interleave(
    base: tuple[str, ...], buckets: list[list[str]]
) -> tuple[str, ...]:
    raw = [m for idx, mod in enumerate(base) for m in (*buckets[idx], mod)]
    raw.extend(buckets[len(base)])
    return tuple(dict.fromkeys(raw))


class PluginRegistry:
    """可选插件清单登记表，提供排序查询、拓扑求解与延迟导入组装"""

    def __init__(self) -> None:
        """初始化空登记表"""
        self._specs: dict[str, OptionalPluginSpec] = {}

    def register(self, spec: OptionalPluginSpec) -> OptionalPluginSpec:
        """登记一个可选插件清单；重复 plugin_id 或模块名已被占用时抛出 ValueError"""
        if spec.plugin_id in self._specs:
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

    def unregister(self, plugin_id: str) -> bool:
        """按 plugin_id 注销插件清单，返回是否实际移除了条目"""
        return self._specs.pop(plugin_id, None) is not None

    def get(self, plugin_id: str) -> OptionalPluginSpec | None:
        """按 plugin_id 查询已登记的插件清单"""
        return self._specs.get(plugin_id)

    def specs(self) -> tuple[OptionalPluginSpec, ...]:
        """按登记顺序返回全部已登记的可选插件清单"""
        return tuple(self._specs.values())

    def ordered_specs(
        self, selection: PluginSelection
    ) -> tuple[OptionalPluginSpec, ...]:
        """按用户顺序偏好列出已登记插件，未列出的新插件按登记顺序接在末尾"""
        seen: set[str] = set()
        result: list[OptionalPluginSpec] = []
        for plugin_id in selection.order:
            spec = self._specs.get(plugin_id)
            if spec is not None and plugin_id not in seen:
                seen.add(plugin_id)
                result.append(spec)
        for plugin_id, spec in self._specs.items():
            if plugin_id not in seen:
                seen.add(plugin_id)
                result.append(spec)
        return tuple(result)

    def enabled_specs(
        self, selection: PluginSelection
    ) -> tuple[OptionalPluginSpec, ...]:
        """按 ordered_specs 顺序返回当前启用且硬依赖已满足的可选插件清单"""
        resolved: dict[str, bool] = {}
        visiting: set[str] = set()

        def is_effective(plugin_id: str) -> bool:
            cached = resolved.get(plugin_id)
            if cached is not None:
                return cached
            spec = self._specs.get(plugin_id)
            if spec is None:
                return True
            if plugin_id in visiting or not selection.is_enabled(spec):
                resolved[plugin_id] = False
                return False
            visiting.add(plugin_id)
            deps_ok = all(is_effective(dep) for dep in spec.dependencies)
            visiting.remove(plugin_id)
            resolved[plugin_id] = deps_ok
            return deps_ok

        return tuple(
            spec
            for spec in self.ordered_specs(selection)
            if is_effective(spec.plugin_id)
        )

    def move(
        self, selection: PluginSelection, plugin_id: str, delta: int
    ) -> PluginSelection:
        """在可见已登记插件序列中将 plugin_id 移动 delta 位，并把未知旧 id 保留在尾部"""
        visible = [spec.plugin_id for spec in self.ordered_specs(selection)]
        if plugin_id not in visible or delta == 0:
            return selection
        idx = visible.index(plugin_id)
        target = max(0, min(len(visible) - 1, idx + delta))
        if target == idx:
            return selection
        moved = visible.pop(idx)
        visible.insert(target, moved)
        unknown = [pid for pid in selection.order if pid not in self._specs]
        return selection.with_order((*visible, *unknown))

    def plan_order(
        self, base_modules: Sequence[str], selection: PluginSelection
    ) -> tuple[str, ...]:
        """求解基础模块与已启用可选插件合并后的由内到外模块名序列"""
        base = tuple(base_modules)
        active = self.enabled_specs(selection)
        if not active:
            return base

        base_index = {name: idx for idx, name in enumerate(base)}
        for spec in active:
            overlap = [m for m in spec.modules if m in base_index]
            if overlap:
                dup = ", ".join(overlap)
                raise PluginOrderError(
                    f"可选插件 {spec.plugin_id} 声明的模块已存在于基础加载顺序中: {dup}"
                )
        anchors = _base_anchors(base)
        active_by_id = {spec.plugin_id: spec for spec in active}
        succs, preds = _build_active_graph(active)

        user_index = {spec.plugin_id: idx for idx, spec in enumerate(active)}
        reg_index = {pid: idx for idx, pid in enumerate(self._specs)}
        indegree = {pid: len(ps) for pid, ps in preds.items()}
        heap: list[tuple[int, int, int, str]] = [
            (
                SLOT_RANK[active_by_id[pid].slot],
                user_index[pid],
                reg_index[pid],
                pid,
            )
            for pid, deg in indegree.items()
            if deg == 0
        ]
        heapq.heapify(heap)

        topo: list[str] = []
        while heap:
            _, _, _, pid = heapq.heappop(heap)
            topo.append(pid)
            for nxt in succs[pid]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    nxt_spec = active_by_id[nxt]
                    heapq.heappush(
                        heap,
                        (
                            SLOT_RANK[nxt_spec.slot],
                            user_index[nxt],
                            reg_index[nxt],
                            nxt,
                        ),
                    )
        if len(topo) < len(active):
            raise PluginOrderError("可选插件存在循环依赖，无法确定加载顺序")

        low = {pid: 0 for pid in active_by_id}
        high = {pid: len(base) for pid in active_by_id}
        for spec in active:
            pid = spec.plugin_id
            for target in spec.after:
                if target in base_index:
                    low[pid] = max(low[pid], base_index[target] + 1)
            for target in spec.before:
                if target in base_index:
                    high[pid] = min(high[pid], base_index[target])

        for src in topo:
            for dst in succs[src]:
                low[dst] = max(low[dst], low[src])
        for dst in reversed(topo):
            for src in preds[dst]:
                high[src] = min(high[src], high[dst])
        for pid in topo:
            if low[pid] > high[pid]:
                raise PluginOrderError(
                    f"可选插件 {pid} 的加载顺序约束与基础模块冲突"
                )

        gap: dict[str, int] = {}
        for pid in topo:
            min_allowed = max((low[pid], *(gap[pred] for pred in preds[pid])))
            preferred = anchors[active_by_id[pid].slot]
            gap[pid] = min(max(preferred, min_allowed), high[pid])

        buckets: list[list[str]] = [[] for _ in range(len(base) + 1)]
        for pid in topo:
            buckets[gap[pid]].extend(active_by_id[pid].modules)
        return _interleave(base, buckets)

    def resolve_modules(
        self,
        base_order: Sequence[ModuleType],
        selection: PluginSelection,
        *,
        importer: Callable[[str], ModuleType] = importlib.import_module,
    ) -> tuple[ModuleType, ...]:
        """按求解结果组装模块元组，基础模块直接复用，仅按需导入已启用可选插件模块"""
        base_by_name = {mod.__name__: mod for mod in base_order}
        planned = self.plan_order(
            tuple(mod.__name__ for mod in base_order), selection
        )
        mod_owner = {
            mod_name: spec.plugin_id
            for spec in self.enabled_specs(selection)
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
