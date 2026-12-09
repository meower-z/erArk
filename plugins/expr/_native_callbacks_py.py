"""
按需编译原生回调的纯 Python 状态快照求值器与回退执行逻辑（_native_callbacks_py）：
在未加载 Rust 扩展或原生回调注销回退时，通过无属性名冲突代理直接复用
plugins.expr._fallback.PyEvaluator，提供与 expr_bridge.rs 逐位一致的
行动结束、时间流逝与角色谓词求值行为。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import Any

from Script.Kernel import core, state as kernel_state
from plugins.expr._change_rule import (
    ChangeRule,
    RuleScope,
    coerce_rational_py,
)
from plugins.expr._fallback import PyEvaluator, to_fraction

_MISSING = object()
_ACTION_ATTRS = frozenset(
    (
        "action_id",
        "action_status",
        "action_duration",
        "action_elapsed",
        "action_start",
        "action_end_time",
    )
)


def _reject_bool_callback(_snap: Any, name: str) -> bool:
    """编译期原生回调禁止动态布尔回调节点，运行期兜底拒绝。"""
    raise TypeError(
        f"compiled callback does not support dynamic bool callback {name!r}"
    )


def _reject_formula_callback(_snap: Any, name: str) -> Fraction:
    """编译期原生回调禁止动态公式回调节点，运行期兜底拒绝。"""
    raise TypeError(
        f"compiled callback does not support dynamic formula callback {name!r}"
    )


class _StateAttrProxy:
    """无属性名冲突的极简属性代理：将全部 getattr 转发至只读状态解析函数。"""

    __slots__ = ("_resolve",)

    def __init__(self, resolve: Callable[[str], Any]) -> None:
        """绑定属性解析函数，避免任何普通方法或字段名遮蔽数据键。"""
        object.__setattr__(self, "_resolve", resolve)

    def __getattribute__(self, name: str) -> Any:
        """拦截一切属性访问并直接委托给状态解析函数。"""
        return object.__getattribute__(self, "_resolve")(name)


_GLOBAL_ONLY_ATTRS = frozenset(("clock", "start", "end", "delta"))
_RULE_GLOBAL_IDS_CACHE: dict[tuple[int, ...], frozenset[int]] = {}


def _is_global_attr_name(name: str) -> bool:
    return name.startswith("global.") or name in _GLOBAL_ONLY_ATTRS


def _collect_global_formula_ids(
    spec: tuple[Any, ...],
    out: set[int],
) -> bool:
    tag = spec[0]
    if tag == "const":
        return True
    if tag == "attr":
        return _is_global_attr_name(spec[1])
    if tag == "map_attr":
        if _is_global_attr_name(spec[1]):
            out.add(id(spec))
            return True
        return False
    if tag in ("callback", "jitter"):
        return False
    if tag in ("neg", "abs", "floor", "trunc"):
        ok = _collect_global_formula_ids(spec[1], out)
        if ok:
            out.add(id(spec))
        return ok
    if tag in ("sub", "div"):
        ok1 = _collect_global_formula_ids(spec[1], out)
        ok2 = _collect_global_formula_ids(spec[2], out)
        if ok1 and ok2:
            out.add(id(spec))
            return True
        return False
    if tag in ("add", "mul", "min", "max"):
        all_ok = True
        for child in spec[1]:
            if not _collect_global_formula_ids(child, out):
                all_ok = False
        if all_ok:
            out.add(id(spec))
        return all_ok
    if tag == "clamp":
        ok1 = _collect_global_formula_ids(spec[1], out)
        ok2 = _collect_global_formula_ids(spec[2], out)
        ok3 = _collect_global_formula_ids(spec[3], out)
        if ok1 and ok2 and ok3:
            out.add(id(spec))
            return True
        return False
    if tag == "if_else":
        ok1 = _collect_global_bool_ids(spec[1], out)
        ok2 = _collect_global_formula_ids(spec[2], out)
        ok3 = _collect_global_formula_ids(spec[3], out)
        if ok1 and ok2 and ok3:
            out.add(id(spec))
            return True
        return False
    return False


def _collect_global_bool_ids(
    spec: tuple[Any, ...],
    out: set[int],
) -> bool:
    tag = spec[0]
    if tag == "const":
        return True
    if tag == "not":
        ok = _collect_global_bool_ids(spec[1], out)
        if ok:
            out.add(id(spec))
        return ok
    if tag in ("and", "or"):
        all_ok = True
        for child in spec[1]:
            if not _collect_global_bool_ids(child, out):
                all_ok = False
        if all_ok:
            out.add(id(spec))
        return all_ok
    if tag == "cmp":
        ok1 = _collect_global_formula_ids(spec[2], out)
        ok2 = _collect_global_formula_ids(spec[3], out)
        if ok1 and ok2:
            out.add(id(spec))
            return True
        return False
    if tag in (
        "attr_eq",
        "attr_in",
        "attr_contains",
        "map_eq",
        "map_in",
        "map_present",
    ):
        if _is_global_attr_name(spec[1]):
            out.add(id(spec))
            return True
        return False
    if tag == "map_has_attr_key":
        if _is_global_attr_name(spec[1]) and _is_global_attr_name(spec[2]):
            out.add(id(spec))
            return True
        return False
    return False


def _global_ids_for_rules(rules: Sequence[ChangeRule]) -> frozenset[int]:
    cache_key = tuple(id(r) for r in rules)
    cached = _RULE_GLOBAL_IDS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    out: set[int] = set()
    for rule in rules:
        if rule.condition is not None:
            _collect_global_bool_ids(rule.condition.spec, out)
        _collect_global_formula_ids(rule.formula.spec, out)
    result = frozenset(out)
    if len(_RULE_GLOBAL_IDS_CACHE) > 64:
        _RULE_GLOBAL_IDS_CACHE.clear()
    _RULE_GLOBAL_IDS_CACHE[cache_key] = result
    return result


class StateExprEvaluator:
    """面向 GameState/Character 的纯 Python 只读表达式求值器，复用 PyEvaluator。"""

    __slots__ = (
        "_char_action_loaded",
        "_char_action_obj",
        "_char_data",
        "_char_data_loaded",
        "_char_obj",
        "_clock",
        "_clock_loaded",
        "_explicit_action",
        "_game",
        "_global_data",
        "_global_data_loaded",
        "_py_eval",
        "_scope",
        "_time_window",
        "_who",
    )

    def __init__(
        self,
        game: Any,
        scope: RuleScope,
        who: str | None,
        char_obj: Any,
        explicit_action: Any = None,
        preloaded_global: Mapping[str, Any] | None = None,
        time_window: tuple[int, int, int] | None = None,
        shared_ids: frozenset[int] | None = None,
        shared_bool_memo: dict[int, bool] | None = None,
        shared_formula_memo: dict[int, int | Fraction] | None = None,
        preloaded_clock: int | None = None,
    ) -> None:
        """初始化只读状态上下文，并构造委托 PyEvaluator 的无冲突代理。"""
        self._game = game
        self._scope = scope
        self._who = who
        self._char_obj = char_obj
        self._explicit_action = explicit_action
        self._global_data: Mapping[str, Any] | None = preloaded_global
        self._global_data_loaded = preloaded_global is not None
        self._char_data: Mapping[str, Any] | None = None
        self._char_data_loaded = False
        self._char_action_obj: Any = None
        self._char_action_loaded = False
        self._clock: int = 0 if preloaded_clock is None else preloaded_clock
        self._clock_loaded = preloaded_clock is not None
        self._time_window = time_window
        self._py_eval = PyEvaluator(
            _StateAttrProxy(self._compute_raw),
            _reject_bool_callback,
            _reject_formula_callback,
            None,
            None,
            None,
            default_none=True,
            jitter_ctx=self._jitter_context,
            bool_memo={},
            formula_memo={},
            shared_ids=shared_ids,
            shared_bool_memo=shared_bool_memo,
            shared_formula_memo=shared_formula_memo,
        )

    def _jitter_context(self) -> tuple[int, int, int, str]:
        if not self._clock_loaded:
            self._clock = int(self._game.clock)
            self._clock_loaded = True
        if self._time_window is not None:
            start, end = self._time_window[0], self._time_window[1]
        else:
            start, end = 0, 0
        return (self._clock, start, end, "" if self._who is None else self._who)

    def lookup_char_data(self, key: str) -> Any:
        """从目标角色 data 映射读取键，缺失时返回内部哨兵 _MISSING。"""
        if not self._char_data_loaded:
            self._char_data = (
                None if self._char_obj is None else self._char_obj.data
            )
            self._char_data_loaded = True
        if self._char_data is None:
            return _MISSING
        return self._char_data.get(key, _MISSING)

    def lookup_global_data(self, key: str) -> Any:
        """从全局 game.data 映射读取键，缺失时返回内部哨兵 _MISSING。"""
        if not self._global_data_loaded:
            self._global_data = self._game.data
            self._global_data_loaded = True
        assert self._global_data is not None
        return self._global_data.get(key, _MISSING)

    def _get_action(self) -> Any:
        if self._explicit_action is not None:
            return self._explicit_action
        if not self._char_action_loaded:
            self._char_action_obj = (
                None if self._char_obj is None else self._char_obj.action
            )
            self._char_action_loaded = True
        return self._char_action_obj

    def _compute_raw(self, attr: str) -> Any:
        if attr.startswith("char."):
            hit = self.lookup_char_data(attr[5:])
            return None if hit is _MISSING else hit
        if attr.startswith("global."):
            hit = self.lookup_global_data(attr[7:])
            return None if hit is _MISSING else hit
        if attr == "clock":
            if not self._clock_loaded:
                self._clock = int(self._game.clock)
                self._clock_loaded = True
            return self._clock
        if attr == "who":
            return self._who
        if self._time_window is not None:
            if attr == "delta":
                return self._time_window[2]
            if attr == "start":
                return self._time_window[0]
            if attr == "end":
                return self._time_window[1]
        if attr in _ACTION_ATTRS:
            act = self._get_action()
            if act is None:
                return None
            if attr == "action_id":
                return act.action_id
            if attr == "action_status":
                status = act.status
                return (
                    None if status is None else getattr(status, "value", status)
                )
            if attr == "action_duration":
                return act.duration
            if attr == "action_elapsed":
                return act.elapsed
            if attr == "action_start":
                return act.start
            return act.end_time
        if self._scope == "character":
            hit = self.lookup_char_data(attr)
            if hit is not _MISSING:
                return hit
        ghit = self.lookup_global_data(attr)
        return None if ghit is _MISSING else ghit

    def eval_formula(self, spec: tuple[Any, ...]) -> Fraction:
        """委托 PyEvaluator 递归求值公式规格元组并返回精确 Fraction。"""
        return self._py_eval.formula(spec)

    def eval_bool(self, spec: tuple[Any, ...]) -> bool:
        """委托 PyEvaluator 递归求值布尔条件规格元组，缺失属性安全回退。"""
        return self._py_eval.boolean(spec)


def eval_single_rule_py(
    rule: ChangeRule,
    target_who: str | None,
    evaluator: StateExprEvaluator,
    overrides: dict[tuple[str | None, str], int | Fraction] | None,
) -> core.Effect | None:
    """在纯 Python 回退路径中先判定条件，再求值单条 ChangeRule 并产出内核效果。"""
    if rule.condition is not None and not evaluator.eval_bool(
        rule.condition.spec
    ):
        return None

    ov_key = (target_who, rule.key)
    old_raw: Any = None
    current_num: Fraction | None = None
    if rule.mode == "add" or rule.op is None:
        if overrides is not None and ov_key in overrides:
            prev = overrides[ov_key]
            old_raw = prev
            if rule.mode == "add":
                current_num = to_fraction(prev)
        else:
            hit = (
                evaluator.lookup_char_data(rule.key)
                if rule.scope == "character"
                else evaluator.lookup_global_data(rule.key)
            )
            old_raw = None if hit is _MISSING else hit
            if rule.mode == "add" and old_raw is not None:
                current_num = to_fraction(old_raw)

    computed = evaluator.eval_formula(rule.formula.spec)
    base_num = Fraction(0, 1) if current_num is None else current_num
    raw = base_num + computed if rule.mode == "add" else computed
    if rule.min_value is not None:
        lo = to_fraction(rule.min_value)
        if raw < lo:
            raw = lo
    if rule.max_value is not None:
        hi = to_fraction(rule.max_value)
        if raw > hi:
            raw = hi
    coerced = coerce_rational_py(raw, rule.round_mode)
    if rule.mode == "add":
        if rule.skip_unchanged and to_fraction(coerced) == base_num:
            return None
    else:
        if rule.skip_zero and coerced == 0:
            return None
        if (
            rule.op is None
            and rule.skip_unchanged
            and type(old_raw) is type(coerced)
            and old_raw == coerced
        ):
            return None

    if rule.op is None:
        if overrides is not None:
            overrides[ov_key] = coerced
        return core.StateChange(target_who, rule.key, old_raw, coerced)
    return core.Change(target_who, rule.key, rule.op, coerced, rule.reason)


def _eval_field_rule_py(
    rule: ChangeRule,
    target_who: str | None,
    evaluator: StateExprEvaluator,
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ],
    emitted: list[core.Effect | None],
) -> None:
    """求值带 field 的映射字段规则，并将同 (who, key) 更新合并进单条 patch Change。"""
    assert rule.field is not None
    if rule.condition is not None and not evaluator.eval_bool(
        rule.condition.spec
    ):
        return

    field_name = rule.field
    current_num: Fraction | None = None
    if rule.mode == "add" or rule.skip_unchanged:
        found_pending = False
        for p_who, p_key, _reason, p_updates, _idx in pending_patches:
            if p_who == target_who and p_key == rule.key:
                if field_name in p_updates:
                    current_num = to_fraction(p_updates[field_name])
                    found_pending = True
                break
        if not found_pending:
            hit = (
                evaluator.lookup_char_data(rule.key)
                if rule.scope == "character"
                else evaluator.lookup_global_data(rule.key)
            )
            if hit is not _MISSING and hit is not None:
                get_fn = getattr(hit, "get", None)
                if callable(get_fn):
                    leaf = get_fn(field_name, _MISSING)
                    if leaf is not _MISSING and leaf is not None:
                        current_num = to_fraction(leaf)

    computed = evaluator.eval_formula(rule.formula.spec)
    base_num = Fraction(0, 1) if current_num is None else current_num
    raw = base_num + computed if rule.mode == "add" else computed
    if rule.min_value is not None:
        lo = to_fraction(rule.min_value)
        if raw < lo:
            raw = lo
    if rule.max_value is not None:
        hi = to_fraction(rule.max_value)
        if raw > hi:
            raw = hi
    coerced = coerce_rational_py(raw, rule.round_mode)
    if rule.mode == "add":
        if rule.skip_unchanged and to_fraction(coerced) == base_num:
            return
    else:
        if rule.skip_zero and coerced == 0:
            return
        if (
            rule.skip_unchanged
            and current_num is not None
            and to_fraction(coerced) == current_num
        ):
            return

    for p_who, p_key, _reason, p_updates, _idx in pending_patches:
        if p_who == target_who and p_key == rule.key:
            p_updates[field_name] = coerced
            return
    emitted_idx = len(emitted)
    emitted.append(None)
    pending_patches.append(
        (target_who, rule.key, rule.reason, {field_name: coerced}, emitted_idx)
    )


def _flush_pending_patches_py(
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ],
    emitted: list[core.Effect | None],
) -> None:
    """将待合并字段更新冻结为单条 op='patch' 的 Change 效果并填回原序槽位。"""
    for p_who, p_key, reason, updates, idx in pending_patches:
        emitted[idx] = core.Change(
            p_who,
            p_key,
            "patch",
            kernel_state.frozen_data(updates),
            reason,
        )
    pending_patches.clear()


def eval_action_end_py(
    game: core.GameState,
    act: core.Action,
    rules: Sequence[ChangeRule],
    action_ids: frozenset[str] | None,
    has_dup_targets: bool,
) -> tuple[core.Effect, ...]:
    """在纯 Python 回退路径上按结束行动与规则集产出变更效果元组。"""
    if action_ids is not None and act.action_id not in action_ids:
        return ()
    ch = game.characters.get(act.who)
    char_eval = StateExprEvaluator(
        game, "character", act.who, ch, explicit_action=act
    )
    global_eval = StateExprEvaluator(
        game, "global", None, ch, explicit_action=act
    )
    overrides: dict[tuple[str | None, str], int | Fraction] | None = (
        {} if has_dup_targets else None
    )
    emitted: list[core.Effect | None] = []
    pending_patches: list[
        tuple[str | None, str, Any, dict[str, int | Fraction], int]
    ] = []
    for rule in rules:
        if rule.action_ids is not None and act.action_id not in rule.action_ids:
            continue
        if rule.scope == "character":
            if ch is None:
                continue
            if rule.field is not None:
                _eval_field_rule_py(
                    rule, act.who, char_eval, pending_patches, emitted
                )
            else:
                eff = eval_single_rule_py(rule, act.who, char_eval, overrides)
                if eff is not None:
                    emitted.append(eff)
        else:
            if rule.field is not None:
                _eval_field_rule_py(
                    rule, None, global_eval, pending_patches, emitted
                )
            else:
                eff = eval_single_rule_py(rule, None, global_eval, overrides)
                if eff is not None:
                    emitted.append(eff)
    if pending_patches:
        _flush_pending_patches_py(pending_patches, emitted)
    return tuple(e for e in emitted if e is not None)


def eval_time_elapse_py(
    game: core.GameState,
    start: int,
    end: int,
    char_rules: Sequence[ChangeRule],
    global_rules: Sequence[ChangeRule],
    has_dup_char: bool,
    has_dup_global: bool,
) -> tuple[core.Effect, ...]:
    """在纯 Python 回退路径上按 [start, end] 时间窗口批量求值角色与全局演化效果。"""
    delta = end - start
    if delta <= 0:
        return ()
    window = (start, end, delta)
    global_data = game.data
    emitted: list[core.Effect | None] = []
    if char_rules:
        any_filter = any(r.action_ids is not None for r in char_rules)
        clock_val = int(game.clock)
        shared_ids = _global_ids_for_rules(char_rules)
        shared_bool: dict[int, bool] = {}
        shared_form: dict[int, int | Fraction] = {}
        for who in sorted(game.characters):
            ch = game.characters[who]
            act_id = (
                None
                if (not any_filter or ch.action is None)
                else ch.action.action_id
            )
            if any_filter and not any(
                r.action_ids is None
                or (act_id is not None and act_id in r.action_ids)
                for r in char_rules
            ):
                continue
            ev = StateExprEvaluator(
                game,
                "character",
                who,
                ch,
                preloaded_global=global_data,
                time_window=window,
                shared_ids=shared_ids if shared_ids else None,
                shared_bool_memo=shared_bool if shared_ids else None,
                shared_formula_memo=shared_form if shared_ids else None,
                preloaded_clock=clock_val,
            )
            overrides: dict[tuple[str | None, str], int | Fraction] | None = (
                {} if has_dup_char else None
            )
            pending_patches: list[
                tuple[str | None, str, Any, dict[str, int | Fraction], int]
            ] = []
            for rule in char_rules:
                if rule.action_ids is not None and (
                    act_id is None or act_id not in rule.action_ids
                ):
                    continue
                if rule.field is not None:
                    _eval_field_rule_py(rule, who, ev, pending_patches, emitted)
                else:
                    eff = eval_single_rule_py(rule, who, ev, overrides)
                    if eff is not None:
                        emitted.append(eff)
            if pending_patches:
                _flush_pending_patches_py(pending_patches, emitted)
    if global_rules:
        ev = StateExprEvaluator(
            game,
            "global",
            None,
            None,
            preloaded_global=global_data,
            time_window=window,
        )
        overrides = {} if has_dup_global else None
        pending_patches = []
        for rule in global_rules:
            if rule.field is not None:
                _eval_field_rule_py(rule, None, ev, pending_patches, emitted)
            else:
                eff = eval_single_rule_py(rule, None, ev, overrides)
                if eff is not None:
                    emitted.append(eff)
        if pending_patches:
            _flush_pending_patches_py(pending_patches, emitted)
    return tuple(e for e in emitted if e is not None)
