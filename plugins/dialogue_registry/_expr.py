"""
对话注册表只读代理、安全容器包含、安全模板渲染与确定性种子辅助（_expr）
===================================================================
纯 Python 辅助模块：直接复用 plugins.expr.BoolExpr 与 FormulaExpr，
提供零方法名与槽名碰撞的只读属性代理、安全的 AttrContains 改写与
仅提取 AttrEq 的合取拆分，以及禁止属性遍历与下标求值的安全模板占位符渲染。
"""

from __future__ import annotations

from collections.abc import Callable, Container, Iterable, Mapping
from fractions import Fraction
import hashlib
import math
import string
from typing import Any

from Script.Kernel import core
from plugins.condition_filter import AttrEq
from plugins.expr import BoolExpr, FormulaExpr

type SymbolResolver = Callable[[core.GameState, str, str], Any]
type SafeContainsInterner = Callable[[str, Any], str]

_FORMATTER = string.Formatter()
_MISSING = object()


def derive_seed(clock: int, who: str, trigger: str, step: int) -> int:
    """由 (clock, who, trigger, step) 经 BLAKE2b 确定性派生 64 位无符号种子。"""
    digest = hashlib.blake2b(
        f"dialogue:{clock}:{who}:{trigger}:{step}".encode(), digest_size=8
    ).digest()
    return int.from_bytes(digest, "little")


def coerce_weight(value: object, *, allow_negative: bool = False) -> float:
    """校验并将权重转换为有限浮点，拒绝布尔与非有限数，可选将负动态权重钳零。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise TypeError(
            f"weight must be a real number, got {type(value).__name__}"
        )
    weight = float(value)
    if not math.isfinite(weight):
        raise ValueError(f"weight must be finite, got {value!r}")
    if weight < 0.0:
        if allow_negative:
            return 0.0
        raise ValueError(f"weight must be non-negative, got {value!r}")
    return weight


def to_rational(value: object, name: str) -> int | Fraction:
    """将精确整数、Fraction 或有限浮点转换为 plugins.expr 可用的精确有理数。"""
    if isinstance(value, bool):
        raise TypeError(f"numeric symbol {name!r} cannot be bool")
    if isinstance(value, (int, Fraction)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"numeric symbol {name!r} must be finite")
        return Fraction(str(value))
    raise TypeError(
        f"numeric symbol {name!r} must be numeric, got {type(value).__name__}"
    )


def safe_contains(container: Any, item: Any) -> bool:
    """安全判定 item 是否位于 container 中；属性缺失、为 None 或不可迭代时返回 False。"""
    if container is None or not isinstance(container, (Container, Iterable)):
        return False
    try:
        return bool(item in container)
    except TypeError:
        return False


def render_template(template: str, values: Mapping[str, Any]) -> str:
    """使用严格受限的占位符解析渲染模板，禁止属性遍历、索引访问与嵌套格式字段。"""
    parts: list[str] = []
    for literal, field_name, format_spec, conversion in _FORMATTER.parse(
        template
    ):
        if literal:
            parts.append(literal)
        if field_name is None:
            continue
        if (
            not field_name
            or "." in field_name
            or "[" in field_name
            or "]" in field_name
            or not field_name.isidentifier()
        ):
            raise ValueError(
                f"unsafe or invalid placeholder field {field_name!r}"
            )
        if format_spec and ("{" in format_spec or "}" in format_spec):
            raise ValueError(
                f"nested format_spec is forbidden: {format_spec!r}"
            )
        if field_name not in values:
            raise KeyError(field_name)
        val = values[field_name]
        if conversion is not None:
            if conversion == "s":
                val = str(val)
            elif conversion == "r":
                val = repr(val)
            elif conversion == "a":
                val = ascii(val)
            else:
                raise ValueError(f"unsupported conversion {conversion!r}")
        parts.append(format(val, format_spec or ""))
    return "".join(parts)


def _rewrite_formula_spec(
    spec: tuple[Any, ...], intern_contains: SafeContainsInterner
) -> tuple[Any, ...]:
    tag = spec[0]
    if tag == "if_else":
        return (
            "if_else",
            _rewrite_bool_spec(spec[1], intern_contains),
            _rewrite_formula_spec(spec[2], intern_contains),
            _rewrite_formula_spec(spec[3], intern_contains),
        )
    if tag in ("neg", "abs"):
        return (tag, _rewrite_formula_spec(spec[1], intern_contains))
    if tag in ("sub", "div"):
        return (
            tag,
            _rewrite_formula_spec(spec[1], intern_contains),
            _rewrite_formula_spec(spec[2], intern_contains),
        )
    if tag in ("add", "mul", "min", "max"):
        return (
            tag,
            tuple(
                _rewrite_formula_spec(sub, intern_contains) for sub in spec[1]
            ),
        )
    if tag == "clamp":
        return (
            "clamp",
            _rewrite_formula_spec(spec[1], intern_contains),
            _rewrite_formula_spec(spec[2], intern_contains),
            _rewrite_formula_spec(spec[3], intern_contains),
        )
    return spec


def _rewrite_bool_spec(
    spec: tuple[Any, ...], intern_contains: SafeContainsInterner
) -> tuple[Any, ...]:
    tag = spec[0]
    if tag == "attr_contains":
        return ("callback", intern_contains(spec[1], spec[2]))
    if tag == "not":
        return ("not", _rewrite_bool_spec(spec[1], intern_contains))
    if tag in ("and", "or"):
        return (
            tag,
            tuple(_rewrite_bool_spec(sub, intern_contains) for sub in spec[1]),
        )
    if tag == "cmp":
        return (
            "cmp",
            spec[1],
            _rewrite_formula_spec(spec[2], intern_contains),
            _rewrite_formula_spec(spec[3], intern_contains),
        )
    return spec


def rewrite_formula_contains(
    expr: FormulaExpr, intern_contains: SafeContainsInterner
) -> FormulaExpr:
    """将 FormulaExpr 条件分支内的 attr_contains 改写为安全的包含检查回调。"""
    rewritten = _rewrite_formula_spec(expr.spec, intern_contains)
    return expr if rewritten == expr.spec else FormulaExpr.from_spec(rewritten)


def split_condition_expr(
    expr: BoolExpr, intern_contains: SafeContainsInterner
) -> tuple[tuple[AttrEq, ...], BoolExpr | None, bool]:
    """仅从顶层合取提取对 None 安全的 AttrEq，其余条件保序留作残余并安全改写 attr_contains。"""
    terms: list[tuple[Any, ...]] = []
    stack: list[tuple[Any, ...]] = [expr.spec]
    while stack:
        node = stack.pop()
        if node[0] == "and":
            stack.extend(reversed(node[1]))
        else:
            terms.append(node)
    lifted: list[AttrEq] = []
    seen: set[tuple[str, type[Any], Any]] = set()
    residual: list[tuple[Any, ...]] = []
    for term in terms:
        tag = term[0]
        if tag == "const":
            if not term[1]:
                return ((), None, True)
            continue
        if tag == "attr_eq" or (tag == "attr_in" and len(term[2]) == 1):
            val = term[2] if tag == "attr_eq" else term[2][0]
            key = (term[1], type(val), val)
            if key not in seen:
                seen.add(key)
                lifted.append(AttrEq(term[1], val))
        else:
            residual.append(_rewrite_bool_spec(term, intern_contains))
    if not residual:
        return (tuple(lifted), None, False)
    if len(residual) == 1:
        return (tuple(lifted), BoolExpr.from_spec(residual[0]), False)
    return (tuple(lifted), BoolExpr.from_spec(("and", tuple(residual))), False)


class AttrProxy:
    """零公开方法与零槽名碰撞的只读属性代理，供 ConditionFilter 与 plugins.expr 读取游戏属性。"""

    __slots__ = ("_0",)

    def __init__(self, resolve_fn: Callable[[str], Any]) -> None:
        """绑定内部属性解析闭包，不向外部暴露任何可碰撞属性或方法名。"""
        object.__setattr__(self, "_0", resolve_fn)

    def __getattribute__(self, name: str) -> Any:
        """将任意属性读取直接转发给内部解析闭包，避免与方法或槽名冲突。"""
        return object.__getattribute__(self, "_0")(name)


def make_query_context(
    game: core.GameState,
    who: str,
    trigger: str,
    resolver: SymbolResolver | None,
    context: Mapping[str, Any] | None,
    safe_contains_map: Mapping[str, tuple[str, Any]],
    attr_cache: dict[str, Any],
) -> tuple[
    AttrProxy,
    Callable[[AttrProxy, str], bool],
    Callable[[AttrProxy, str], int | Fraction],
]:
    """构造单次对话查询的无碰撞属性代理及独立的布尔谓词与数值公式回调求值器。"""
    char = game.characters.get(who)

    def _resolve(name: str) -> Any:
        hit = attr_cache.get(name, _MISSING)
        if hit is not _MISSING:
            return hit
        val: Any = _MISSING
        if resolver is not None:
            try:
                val = resolver(game, who, name)
            except KeyError:
                val = _MISSING
        if val is _MISSING:
            if char is not None and name in char.data:
                val = char.data[name]
            elif name in game.data:
                val = game.data[name]
            elif context is not None and name in context:
                val = context[name]
            elif name == "who":
                val = who
            elif name == "trigger":
                val = trigger
            elif name == "clock":
                val = game.clock
            else:
                val = None
        attr_cache[name] = val
        return val

    def _eval_predicate(_proxy: AttrProxy, name: str) -> bool:
        pair = safe_contains_map.get(name)
        if pair is not None:
            attr, item = pair
            return safe_contains(_resolve(attr), item)
        return bool(_resolve(name))

    def _eval_formula(_proxy: AttrProxy, name: str) -> int | Fraction:
        return to_rational(_resolve(name), name)

    return (AttrProxy(_resolve), _eval_predicate, _eval_formula)
