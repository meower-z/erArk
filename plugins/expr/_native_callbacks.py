"""
表达式按需原生回调封装层（_native_callbacks）：
面向纯 Python 玩法插件提供 compile_action_end_hook、compile_time_elapse_hook
与 compile_character_predicate 三个按需编译工厂；原生扩展可用时将固定签名
BoolExpr / FormulaExpr 规格动态注册到内核 NativeCallbackRegistry 以实现零 Python
循环与零内核插件耦合，不可用或注销后透明回退至完全等价的纯 Python 实现。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import sys
from types import TracebackType
from typing import Any, Self

from Script.Kernel import core
from Script.Kernel._native import load_native
from plugins.expr._change_rule import (
    ChangeRule as ChangeRule,
    RoundMode as RoundMode,
    RuleMode as RuleMode,
    RuleScope as RuleScope,
    has_dup_targets_py,
    normalize_action_ids,
    rule_to_wire,
    spec_has_callbacks,
    validate_rules_seq,
)
from plugins.expr._expr import BoolExpr
from plugins.expr._native_callbacks_py import (
    StateExprEvaluator,
    eval_action_end_py,
    eval_time_elapse_py,
    global_ids_for_rules,
)
from plugins.expr._py_codegen import compile_time_elapse_char_py

_rust = load_native()


def _caller_module(depth: int = 2) -> str:
    """获取调用工厂函数的模块名，使返回的钩子对象默认归属调用插件模块。"""
    try:
        frame = sys._getframe(depth)
        mod = frame.f_globals.get("__name__")
        if isinstance(mod, str) and mod:
            return mod
    except ValueError:
        pass
    return __name__


class _CompiledHookBase:
    """按需编译原生内核钩子公共基类，提供 native_id、显式挂接、注销与上下文管理。"""

    __module__: str
    __name__: str
    _enabled: bool
    _handle: Any
    _name: str | None
    _native_id: str | None
    _rules: tuple[ChangeRule, ...]

    def __init__(
        self,
        rules: tuple[ChangeRule, ...],
        handle: Any,
        name: str | None,
        module_name: str,
        default_name: str,
    ) -> None:
        """初始化钩子规则集、原生句柄、所属模块名与可追踪名称。"""
        self._rules = rules
        self._handle = handle
        self._enabled = True
        self._name = name
        self._native_id = None if handle is None else handle.native_id
        self.__module__ = module_name
        self.__name__ = name or default_name

    @property
    def enabled(self) -> bool:
        """返回本钩子当前是否启用。"""
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """切换本钩子启用状态（同时同步到底层 Rust 原子标志）。"""
        flag = bool(enabled)
        self._enabled = flag
        if self._handle is not None:
            self._handle.set_enabled(flag)

    @property
    def native_id(self) -> str | None:
        """返回当前生效的原生回调标识；未编译或已注销时返回 None。"""
        return self._native_id

    @property
    def active(self) -> bool:
        """当前原生回调是否仍处于已注册激活状态。"""
        return self._handle is not None and bool(self._handle.active)

    @property
    def rules(self) -> tuple[ChangeRule, ...]:
        """返回不可变变更规则元组。"""
        return self._rules

    @property
    def name(self) -> str | None:
        """返回可选钩子名称。"""
        return self._name

    def __call__(self, effects: core.Effects) -> core.Effects:
        """子类实现纯 Python 回退输出钩子调用。"""
        raise NotImplementedError

    def register_output(
        self, target: core.HookOnly[*tuple[Any, ...], core.Effects]
    ) -> Self:
        """显式通过内核 native_id= 扩展点将本钩子挂接到指定输出钩子点。"""
        core.output_hook(target, native_id=self.native_id)(self)
        return self

    def unregister(self) -> bool:
        """从原生回调注册表移除此钩子并清空 native_id，重复调用幂等安全。"""
        handle = self._handle
        self._handle = None
        self._native_id = None
        if handle is None:
            return False
        return bool(handle.unregister())

    def __enter__(self) -> Self:
        """进入上下文管理器返回自身。"""
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        """退出上下文管理器时自动注销原生回调，防止注册表残留。"""
        self.unregister()


class CompiledActionEndHook(_CompiledHookBase):
    """配合 @core.output_hook(core.end_action, native_id=hook.native_id) 的按需编译行动结束钩子。"""

    def __init__(
        self,
        rules: tuple[ChangeRule, ...],
        action_ids: frozenset[str] | None,
        handle: Any,
        name: str | None,
        module_name: str,
    ) -> None:
        """初始化行动结束钩子及其顶层 action_ids 快速过滤集合。"""
        super().__init__(
            rules, handle, name, module_name, "compiled_action_end_hook"
        )
        self._action_ids = action_ids
        self._has_dup_targets = has_dup_targets_py(rules)

    @property
    def action_ids(self) -> frozenset[str] | None:
        """返回可选顶层 action_ids 过滤集合。"""
        return self._action_ids

    def __call__(self, effects: core.Effects) -> core.Effects:
        """纯 Python 回退实现：按当前结束行动与状态求值规则并追加效果。"""
        if not self._enabled:
            return effects
        act = core.current_action()
        if act is None:
            return effects
        emitted = eval_action_end_py(
            core.state(),
            act,
            self._rules,
            self._action_ids,
            self._has_dup_targets,
        )
        return effects if not emitted else (*effects, *emitted)


class CompiledTimeElapseHook(_CompiledHookBase):
    """配合 @core.output_hook(core.time_elapse, native_id=hook.native_id) 的按需编译连续时间演化钩子。"""

    def __init__(
        self,
        rules: tuple[ChangeRule, ...],
        handle: Any,
        name: str | None,
        module_name: str,
    ) -> None:
        """按作用域拆分角色规则与全局规则并初始化时间演化钩子。"""
        super().__init__(
            rules, handle, name, module_name, "compiled_time_elapse_hook"
        )
        self._char_rules = tuple(r for r in rules if r.scope == "character")
        self._global_rules = tuple(r for r in rules if r.scope == "global")
        self._has_dup_char_targets = has_dup_targets_py(self._char_rules)
        self._has_dup_global_targets = has_dup_targets_py(self._global_rules)
        self._py_global_ids = global_ids_for_rules(self._char_rules)
        self._py_char_fn = compile_time_elapse_char_py(
            self._char_rules, self._has_dup_char_targets
        )

    def evaluate(
        self, game: core.GameState, start: int, end: int
    ) -> core.Effects:
        """在指定快照与 [start, end] 窗口上直接求值本钩子产出的效果元组。"""
        if self._py_char_fn is not None:
            delta = end - start
            if delta <= 0:
                return ()
            emitted: list[core.Effect | None] = []
            self._py_char_fn(game, start, end, delta, emitted)
            char_effects = tuple(e for e in emitted if e is not None)
            if not self._global_rules:
                return char_effects
            global_effects = eval_time_elapse_py(
                game,
                start,
                end,
                (),
                self._global_rules,
                False,
                self._has_dup_global_targets,
                frozenset(),
            )
            return (
                char_effects
                if not global_effects
                else (*char_effects, *global_effects)
            )
        return eval_time_elapse_py(
            game,
            start,
            end,
            self._char_rules,
            self._global_rules,
            self._has_dup_char_targets,
            self._has_dup_global_targets,
            self._py_global_ids,
        )

    def __call__(self, effects: core.Effects) -> core.Effects:
        """纯 Python 回退实现：读取内核当前时间窗口与状态并追加演化效果。"""
        if not self._enabled:
            return effects
        window = core.current_time_window()
        if window is None:
            return effects
        emitted = self.evaluate(core.state(), window[0], window[1])
        return effects if not emitted else (*effects, *emitted)


class CompiledCharacterPredicate:
    """按需编译的角色布尔谓词，支持单角色判定与 Rust 批量筛选。"""

    def __init__(
        self,
        expr: BoolExpr,
        native: Any,
        name: str | None,
        module_name: str,
    ) -> None:
        """初始化布尔表达式、可选 Rust 谓词句柄与所属模块信息。"""
        self._expr = expr
        self._native = native
        self._name = name
        self.__module__ = module_name
        self.__name__ = name or "compiled_character_predicate"

    @property
    def expr(self) -> BoolExpr:
        """返回编译的声明式布尔表达式。"""
        return self._expr

    @property
    def name(self) -> str | None:
        """返回可选谓词名称。"""
        return self._name

    @property
    def active(self) -> bool:
        """当前是否持有激活的 Rust 原生谓词句柄。"""
        return self._native is not None

    def unregister(self) -> bool:
        """释放原生谓词句柄并回退至纯 Python 求值，重复调用幂等安全。"""
        was_active = self._native is not None
        self._native = None
        return was_active

    def __enter__(self) -> Self:
        """进入上下文管理器返回自身。"""
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        """退出上下文管理器时释放原生句柄。"""
        self.unregister()

    def __call__(self, game: core.GameState, who: str) -> bool:
        """对指定角色判定布尔谓词，角色不存在时安全返回 False。"""
        if self._native is not None:
            return bool(self._native.evaluate(game, who))
        ch = game.characters.get(who)
        if ch is None:
            return False
        return StateExprEvaluator(game, "character", who, ch).eval_bool(
            self._expr.spec
        )

    def evaluate_all(self, game: core.GameState) -> tuple[str, ...]:
        """按字典序批量筛选所有满足谓词的角色 ID 元组。"""
        if self._native is not None:
            return tuple(self._native.evaluate_all(game))
        global_data = game.data
        matched: list[str] = []
        for who in sorted(game.characters):
            ch = game.characters[who]
            ev = StateExprEvaluator(
                game, "character", who, ch, preloaded_global=global_data
            )
            if ev.eval_bool(self._expr.spec):
                matched.append(who)
        return tuple(matched)


def compile_action_end_hook(
    rules: Sequence[ChangeRule],
    *,
    action_ids: frozenset[str] | Iterable[str] | None = None,
    name: str | None = None,
) -> CompiledActionEndHook:
    """编译行动结束变更规则为可通过 native_id= 显式挂接至 core.end_action 的原生回调。"""
    norm_rules = validate_rules_seq(rules)
    norm_action_ids = normalize_action_ids(action_ids)
    if name is not None and not isinstance(name, str):
        raise TypeError("name must be str or None")
    handle = (
        None
        if _rust is None
        else _rust.expr_register_action_end_hook(
            tuple(rule_to_wire(r) for r in norm_rules),
            None if norm_action_ids is None else tuple(sorted(norm_action_ids)),
            name,
        )
    )
    return CompiledActionEndHook(
        norm_rules, norm_action_ids, handle, name, _caller_module()
    )


def compile_time_elapse_hook(
    rules: Sequence[ChangeRule],
    *,
    name: str | None = None,
) -> CompiledTimeElapseHook:
    """编译连续时间演化规则为可通过 native_id= 显式挂接至 core.time_elapse 的原生回调。"""
    norm_rules = validate_rules_seq(rules)
    for rule in norm_rules:
        if rule.scope == "global" and rule.action_ids is not None:
            raise ValueError(
                "global-scoped ChangeRule in time_elapse cannot specify "
                "action_ids"
            )
    if name is not None and not isinstance(name, str):
        raise TypeError("name must be str or None")
    handle = (
        None
        if _rust is None
        else _rust.expr_register_time_elapse_hook(
            tuple(rule_to_wire(r) for r in norm_rules),
            name,
        )
    )
    return CompiledTimeElapseHook(norm_rules, handle, name, _caller_module())


def compile_character_predicate(
    expr: BoolExpr,
    *,
    name: str | None = None,
) -> CompiledCharacterPredicate:
    """将 BoolExpr 编译为支持单角色判定与批量匹配的高速 Rust 角色谓词。"""
    if not isinstance(expr, BoolExpr):
        raise TypeError("expr must be a BoolExpr")
    if spec_has_callbacks(expr.spec):
        raise ValueError(
            "compiled character predicate does not support dynamic callback "
            "nodes"
        )
    if name is not None and not isinstance(name, str):
        raise TypeError("name must be str or None")
    native = (
        None
        if _rust is None
        else _rust.RustCharacterPredicate.compile(
            expr._native if expr._native is not None else expr.spec,
            name,
        )
    )
    return CompiledCharacterPredicate(expr, native, name, _caller_module())


class CompiledMapPatchRule:
    """按需编译的通用映射字段补丁/提交批处理规则句柄，配合 @core.rule(key, native_id=...) 使用。"""

    def __init__(self, key: str, handle: Any) -> None:
        """初始化目标数据键与可选原生规则句柄。"""
        self._key = key
        self._handle = handle
        self._native_id: str | None = (
            None if handle is None else handle.native_id
        )

    @property
    def key(self) -> str:
        """返回绑定的数据键名。"""
        return self._key

    @property
    def native_id(self) -> str | None:
        """返回当前生效的原生批处理规则标识；未编译或已注销时返回 None。"""
        return self._native_id

    @property
    def active(self) -> bool:
        """当前原生批处理规则是否仍处于激活状态。"""
        return self._handle is not None and bool(self._handle.active)

    def unregister(self) -> bool:
        """从原生回调注册表移除此批处理规则并清空 native_id，重复调用幂等安全。"""
        handle = self._handle
        self._handle = None
        self._native_id = None
        if handle is None:
            return False
        return bool(handle.unregister())

    def __enter__(self) -> Self:
        """进入上下文管理器返回自身。"""
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        """退出上下文管理器时自动注销原生规则。"""
        self.unregister()


def compile_map_patch_rule(
    key: str,
    defaults: Mapping[str, Any],
) -> CompiledMapPatchRule:
    """注册面向映射键的通用 Rust 批处理规则（原生加速 patch/commit，不匹配回退 Python）。"""
    if not isinstance(key, str) or not key:
        raise ValueError("map patch rule key must be a non-empty str")
    if not isinstance(defaults, Mapping):
        raise TypeError("map patch rule defaults must be a Mapping")
    handle = (
        None
        if _rust is None
        else _rust.expr_register_map_patch_rule(key, defaults)
    )
    return CompiledMapPatchRule(key, handle)
