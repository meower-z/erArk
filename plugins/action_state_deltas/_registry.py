"""
行动状态变动白名单注册表、配置状态与快照查询辅助
================================================
维护角色与全局白名单属性规格表、摘要与可见性配置项，
并提供兼容触发器自动读追踪视图的 GameState 纯函数查询与预演差量接口。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
from typing import Any

from Script.Kernel import core
from plugins.action_state_deltas._fallback import (
    WINDOW_KEY,
    ActionDeltaWindow,
    DeltaPair,
    DeltaScope,
    decode_window,
)
from plugins.action_state_deltas._model import (
    AttributeSpec,
    diff_commit_delta,
    diff_snapshots,
)

_char_specs: dict[str, AttributeSpec] = {}
_global_specs: dict[str, AttributeSpec] = {}
_wired_char_keys: set[str] = set()
_wired_global_keys: set[str] = set()
_visibility_predicate: Callable[[core.GameState, str | None], bool] | None = (
    None
)
_summary_stream: Any | None = None
_summary_enabled: bool = True
_summary_title: str = ""


def parse_scope(scope: DeltaScope | str) -> DeltaScope:
    """将作用域参数归一化为 DeltaScope 枚举，拒绝非法类型或未知作用域。"""
    if type(scope) is DeltaScope:
        return scope
    if isinstance(scope, str):
        return DeltaScope(scope)
    raise TypeError(
        f"scope must be DeltaScope or str, got {type(scope).__name__}"
    )


def coerce_spec_batch(
    items: Iterable[str | AttributeSpec], scope: DeltaScope
) -> list[AttributeSpec]:
    """将键或 AttributeSpec 可迭代序列归一化为同作用域规格列表，拒绝裸字符串。"""
    if isinstance(items, (str, bytes, bytearray)):
        raise TypeError("attribute batch must be an iterable of keys, not str")
    out: list[AttributeSpec] = []
    for item in items:
        if isinstance(item, AttributeSpec):
            if item.scope is not scope:
                raise ValueError(
                    f"AttributeSpec {item.key!r} scope {item.scope!r} != {scope!r}"
                )
            out.append(item)
        else:
            out.append(AttributeSpec(key=item, scope=scope))
    return out


def unregister_attribute(
    key: str, *, scope: DeltaScope | str = DeltaScope.CHARACTER
) -> bool:
    """从白名单移除指定作用域属性，返回移除前是否已登记。"""
    target = (
        _char_specs
        if parse_scope(scope) is DeltaScope.CHARACTER
        else _global_specs
    )
    return target.pop(key, None) is not None


def clear_whitelist() -> None:
    """清空全部已登记的角色与全局白名单属性。"""
    _char_specs.clear()
    _global_specs.clear()


def registered_char_attributes() -> frozenset[str]:
    """返回当前已登记的角色作用域白名单键集合。"""
    return frozenset(_char_specs)


def registered_global_attributes() -> frozenset[str]:
    """返回当前已登记的全局作用域白名单键集合。"""
    return frozenset(_global_specs)


def attribute_spec(
    key: str, *, scope: DeltaScope | str = DeltaScope.CHARACTER
) -> AttributeSpec | None:
    """查询指定作用域白名单属性的登记规格，未登记时返回 None。"""
    target = (
        _char_specs
        if parse_scope(scope) is DeltaScope.CHARACTER
        else _global_specs
    )
    return target.get(key)


def set_visibility_predicate(
    predicate: Callable[[core.GameState, str | None], bool] | None,
) -> None:
    """配置或清除默认可见性判定谓词。"""
    global _visibility_predicate
    _visibility_predicate = predicate


def set_summary_stream(stream: Any | None) -> None:
    """配置变动摘要冲刷的目标叙事流，传 None 时回退至默认叙事流。"""
    global _summary_stream
    _summary_stream = stream


def set_summary_enabled(enabled: bool) -> None:
    """开启或关闭清理阶段向叙事流发送变动摘要。"""
    global _summary_enabled
    _summary_enabled = enabled


def set_summary_title(title: str) -> None:
    """设置变动摘要载荷的默认标题文本。"""
    global _summary_title
    if not isinstance(title, str):
        raise TypeError("summary title must be a str")
    _summary_title = title


def has_open_window(game: core.GameState) -> bool:
    """判断快照中是否存在打开的非空行动变动窗口，兼容触发器自动读追踪视图。"""
    raw = game.data.get(WINDOW_KEY)
    return isinstance(raw, Mapping) and bool(raw)


def current_window(game: core.GameState) -> ActionDeltaWindow:
    """读取并解码快照中的当前行动变动窗口，缺失时返回 EMPTY_WINDOW。"""
    return decode_window(game.data.get(WINDOW_KEY))


def char_delta(game: core.GameState, who: str, key: str) -> DeltaPair | None:
    """查询快照当前变动窗口中指定角色某白名单属性的净变动对。"""
    return current_window(game).char_delta(who, key)


def char_numeric_delta(
    game: core.GameState, who: str, key: str
) -> int | float | Fraction | None:
    """查询快照当前变动窗口中指定角色某白名单属性的数值差量。"""
    pair = char_delta(game, who, key)
    return None if pair is None else pair.numeric_delta


def char_deltas(game: core.GameState, who: str) -> Mapping[str, DeltaPair]:
    """查询快照当前变动窗口中指定角色的全部属性变动只读映射。"""
    return current_window(game).char_deltas(who)


def global_delta(game: core.GameState, key: str) -> DeltaPair | None:
    """查询快照当前变动窗口中指定全局白名单属性的净变动对。"""
    return current_window(game).global_delta(key)


def global_numeric_delta(
    game: core.GameState, key: str
) -> int | float | Fraction | None:
    """查询快照当前变动窗口中指定全局白名单属性的数值差量。"""
    pair = global_delta(game, key)
    return None if pair is None else pair.numeric_delta


def affected_characters(game: core.GameState) -> tuple[str, ...]:
    """返回快照当前变动窗口中受影响角色键的升序元组。"""
    return current_window(game).affected_characters()


def peek_action_deltas(
    game: core.GameState, effects: core.Effects
) -> ActionDeltaWindow:
    """经 core.preview 预演效果并仅返回本批效果引发的白名单净变动，不改内核状态。"""
    after = core.preview(game, effects)
    return diff_snapshots(game, after, _char_specs.keys(), _global_specs.keys())


def diff_commit(
    before: core.GameState,
    after: core.GameState,
    delta: core.CommitDelta,
) -> ActionDeltaWindow:
    """按当前已登记白名单与 CommitDelta 触达键计算单次提交净变动窗口。"""
    return diff_commit_delta(
        before, after, delta, _char_specs.keys(), _global_specs.keys()
    )


def diff_game_states(
    before: core.GameState, after: core.GameState
) -> ActionDeltaWindow:
    """按当前已登记白名单对比两份游戏状态快照的净变动窗口。"""
    return diff_snapshots(
        before, after, _char_specs.keys(), _global_specs.keys()
    )
