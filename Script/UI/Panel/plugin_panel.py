"""
主菜单可选插件管理面板
====================
在标题界面提供可选插件的三态启用管理（已启用 / 自动启用 / 未启用）、依赖级联禁用确认与恢复默认操作。
所有改动立即写入 PluginStore，不触发任何未启用插件的模块导入。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import FunctionType

from Script.Core import constant, flow_handle, get_text, py_cmd
from Script.Modules import plugins
from Script.Modules.plugins import (
    ActivationState,
    OptionalPluginSpec,
    PluginActivation,
    PluginOrderError,
    PluginRegistry,
    PluginSelection,
    PluginStore,
)
from Script.UI.Moudle import draw, view

_: FunctionType = get_text._
""" 翻译api """


def enter_session_for_load() -> str | None:
    """按当前可选插件配置挂载对局插件，失败时回退基础插件并返回可读错误原因"""
    from Script.Modules import load_order

    try:
        plugins.SESSION.enter_session(
            load_order.LOAD_ORDER,
            outer_order=load_order.OUTER_BACKEND_ORDER,
        )
    except plugins.PluginOrderError as exc:
        plugins.SESSION.leave_session(load_order.LOAD_ORDER)
        return _("插件依赖或加载顺序异常：{reason}").format(reason=exc)
    except plugins.PluginLoadError as exc:
        plugins.SESSION.leave_session(load_order.LOAD_ORDER)
        return _("可选插件 {plugin_id} 加载失败（{module_name}）").format(
            plugin_id=exc.plugin_id,
            module_name=exc.module_name,
        )
    except Exception as exc:
        plugins.SESSION.leave_session(load_order.LOAD_ORDER)
        return _("可选插件初始化失败：{reason}").format(reason=exc)
    return None


def leave_session_after_failed_load() -> None:
    """标题界面读档被拒绝后卸载已挂载的可选插件，回到基础插件集合"""
    from Script.Modules import load_order

    plugins.SESSION.leave_session(load_order.LOAD_ORDER)


def enter_session_or_abort(width: int) -> bool:
    """进入新游戏前挂载对局插件；若失败则提示原因并回到标题面板"""
    reason = enter_session_for_load()
    if reason is None:
        return True
    err_draw = draw.WaitDraw()
    err_draw.text = f"\n{reason}\n"
    err_draw.width = width
    err_draw.draw()
    view.now_panel_id = constant.Panel.TITLE
    return False


def _print_newline() -> None:
    line_feed = draw.NormalDraw()
    line_feed.text = "\n"
    line_feed.width = 1
    line_feed.draw()


def _parse_indexed_command(answer: str, prefix: str) -> int | None:
    if not answer.startswith(prefix):
        return None
    raw = answer[len(prefix) :]
    if not raw.isdigit():
        return None
    return int(raw)


def _status_badge(state: ActivationState) -> tuple[str, str]:
    if state == "explicit_on":
        return _("[已启用]"), "gold_enrod"
    if state == "auto_on":
        return _("[自动启用]"), "gold_enrod"
    return _("[未启用]"), "standard"


def _plugin_label(registry: PluginRegistry, plugin_id: str) -> str:
    spec = registry.get(plugin_id)
    return spec.display_name if spec is not None else plugin_id


def _format_detail_line(
    registry: PluginRegistry,
    spec: OptionalPluginSpec,
    activation: PluginActivation | None,
) -> str:
    parts: list[str] = []
    if spec.description:
        parts.append(spec.description)
    if spec.dependencies:
        dep_names = "、".join(
            _plugin_label(registry, dep) for dep in spec.dependencies
        )
        parts.append(_("前置依赖：{0}").format(dep_names))
    if activation is not None and activation.required_by:
        req_names = "、".join(
            _plugin_label(registry, pid) for pid in activation.required_by
        )
        parts.append(_("被以下插件依赖：{0}").format(req_names))
    if not parts:
        return ""
    return "    " + " | ".join(parts) + "\n"


class PluginManagePanel:
    """标题界面可选插件管理面板"""

    def __init__(
        self,
        width: int,
        *,
        registry: PluginRegistry | None = None,
        store: PluginStore | None = None,
        base_modules: Sequence[str] = (),
        outer_modules: Sequence[str] = (),
        page_size: int = 8,
    ) -> None:
        """初始化插件管理面板并绑定登记表、存储、基础模块序、外层后缀与分页大小"""
        self.width = width
        self.registry: PluginRegistry = (
            registry if registry is not None else plugins.REGISTRY
        )
        self.store: PluginStore = store if store is not None else plugins.STORE
        self.base_modules: tuple[str, ...] = tuple(base_modules)
        self.outer_modules: tuple[str, ...] = tuple(outer_modules)
        self.page_size = max(1, page_size)
        self.current_page = 0

    def _draw_plugin_row(
        self,
        idx: int,
        spec: OptionalPluginSpec,
        selection: PluginSelection,
        activations: Mapping[str, PluginActivation] | None,
        return_list: list[str],
    ) -> None:
        activation = (
            None if activations is None else activations.get(spec.plugin_id)
        )
        state: ActivationState = (
            activation.state
            if activation is not None
            else ("explicit_on" if selection.is_enabled(spec) else "off")
        )
        toggle_id = f"toggle:{idx}"
        status_text, status_style = _status_badge(state)
        toggle_btn = draw.LeftButton(
            status_text,
            toggle_id,
            12,
            normal_style=status_style,
            tooltip=spec.description,
        )
        toggle_btn.draw()
        return_list.append(toggle_id)

        title_draw = draw.FullDraw()
        title_draw.text = f" {idx + 1}. {spec.display_name} "
        title_draw.width = self.width
        title_draw.draw()
        _print_newline()

        detail_text = _format_detail_line(self.registry, spec, activation)
        if detail_text:
            detail_draw = draw.NormalDraw()
            detail_draw.text = detail_text
            detail_draw.width = self.width
            detail_draw.style = "deep_gray"
            detail_draw.draw()

    def _draw_footer(
        self,
        spec_count: int,
        total_pages: int,
        return_list: list[str],
    ) -> None:
        draw.LineDraw("=", self.width).draw()
        btn_width = max(10, self.width // 6)
        buttons: list[draw.CenterButton] = []
        if spec_count > self.page_size:
            if self.current_page > 0:
                buttons.append(
                    draw.CenterButton(_("[上一页]"), "prev", btn_width)
                )
                return_list.append("prev")
            if self.current_page < total_pages - 1:
                buttons.append(
                    draw.CenterButton(_("[下一页]"), "next", btn_width)
                )
                return_list.append("next")
        if spec_count > 0:
            buttons.append(
                draw.CenterButton(_("[恢复默认]"), "reset", btn_width)
            )
            return_list.append("reset")
        buttons.append(draw.CenterButton(_("[返回]"), "back", btn_width))
        return_list.append("back")
        for btn in buttons:
            btn.draw()
        _print_newline()

    def _confirm_cascade_disable(
        self, spec: OptionalPluginSpec, dependents: tuple[str, ...]
    ) -> bool:
        py_cmd.clr_cmd()
        draw.TitleLineDraw(_("确认禁用插件"), self.width).draw()
        dep_lines = "\n".join(
            f"  - {_plugin_label(self.registry, pid)}" for pid in dependents
        )
        warn_draw = draw.NormalDraw()
        warn_draw.text = _(
            "禁用「{target}」将同时禁用以下依赖它的插件：\n{deps}\n\n是否继续？\n"
        ).format(target=spec.display_name, deps=dep_lines)
        warn_draw.width = self.width
        warn_draw.style = "warning"
        warn_draw.draw()
        _print_newline()
        draw.LineDraw("=", self.width).draw()
        btn_width = max(12, self.width // 4)
        draw.CenterButton(_("[确认禁用]"), "confirm_disable", btn_width).draw()
        draw.CenterButton(_("[取消]"), "cancel_disable", btn_width).draw()
        _print_newline()
        ans = flow_handle.askfor_all(["confirm_disable", "cancel_disable"])
        return ans == "confirm_disable"

    def _handle_toggle(
        self,
        spec: OptionalPluginSpec,
        selection: PluginSelection,
        activations: Mapping[str, PluginActivation] | None,
    ) -> None:
        if activations is None:
            self.store.save(
                selection.with_enabled(
                    spec.plugin_id, not selection.is_enabled(spec)
                )
            )
            return
        activation = activations[spec.plugin_id]
        if not activation.is_active:
            self.store.save(selection.with_enabled(spec.plugin_id, True))
            return
        if not activation.required_by:
            self.store.save(selection.with_enabled(spec.plugin_id, False))
            return
        if self._confirm_cascade_disable(spec, activation.required_by):
            self.store.save(
                self.registry.disable_with_dependents(selection, spec.plugin_id)
            )

    def draw(self) -> None:
        """进入插件管理模态循环，即时持久化每次开关、级联禁用与重置操作"""
        while True:
            py_cmd.clr_cmd()
            selection = self.store.load()
            specs = self.registry.specs()
            total_pages = max(
                1, (len(specs) + self.page_size - 1) // self.page_size
            )
            self.current_page = max(0, min(self.current_page, total_pages - 1))

            draw.TitleLineDraw(_("插件管理"), self.width).draw()

            hint_draw = draw.NormalDraw()
            hint_draw.text = _(
                "○此处管理开局前启用的可选插件，未启用的插件不会被加载。\n"
                "○启用插件时会自动开启其前置依赖，改动会立即保存并在进入新游戏或读档时生效。\n"
            )
            hint_draw.width = self.width
            hint_draw.draw()

            activations: Mapping[str, PluginActivation] | None = None
            dep_error: str | None = None
            try:
                activations = self.registry.resolve_activations(selection)
                self.registry.plan_order(
                    self.base_modules,
                    selection,
                    outer_modules=self.outer_modules,
                )
            except PluginOrderError as exc:
                dep_error = str(exc)
            if dep_error is not None:
                warn_draw = draw.NormalDraw()
                warn_draw.text = _("⚠插件依赖警告：{0}\n").format(dep_error)
                warn_draw.width = self.width
                warn_draw.style = "warning"
                warn_draw.draw()

            _print_newline()
            return_list: list[str] = []

            if not specs:
                empty_draw = draw.CenterDraw()
                empty_draw.text = _("当前没有已登记的可选插件")
                empty_draw.width = self.width
                empty_draw.draw()
                _print_newline()
            else:
                draw.LineDraw("-", self.width).draw()
                start_idx = self.current_page * self.page_size
                end_idx = min(start_idx + self.page_size, len(specs))
                for offset, spec in enumerate(specs[start_idx:end_idx]):
                    self._draw_plugin_row(
                        start_idx + offset,
                        spec,
                        selection,
                        activations,
                        return_list,
                    )
                if total_pages > 1:
                    page_draw = draw.CenterDraw()
                    page_draw.text = _("\n第 {0} / {1} 页").format(
                        self.current_page + 1, total_pages
                    )
                    page_draw.width = self.width
                    page_draw.draw()
                    _print_newline()

            self._draw_footer(len(specs), total_pages, return_list)
            ans = flow_handle.askfor_all(return_list)
            if ans == "back":
                break
            if ans == "prev":
                self.current_page = max(0, self.current_page - 1)
                continue
            if ans == "next":
                self.current_page = min(total_pages - 1, self.current_page + 1)
                continue
            if ans == "reset":
                self.store.reset()
                self.current_page = 0
                continue

            toggle_idx = _parse_indexed_command(ans, "toggle:")
            if toggle_idx is not None and 0 <= toggle_idx < len(specs):
                self._handle_toggle(specs[toggle_idx], selection, activations)
