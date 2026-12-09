"""
NPC 决策注册表加权选择实现（_registry）
=====================================
纯 Python、无状态、感知插件加载顺序的 NPC 决策门控核心：
将候选条件与可安全提取的 AttrEq 编入 ConditionFilter 粗筛索引，
复用 plugins.expr.BoolExpr / FormulaExpr 评估残余条件与动态权重，
并通过 plugins.sampling.SamplingRng 执行确定性加权抽取。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from typing import Any

from Script.Kernel import core
from plugins.condition_filter import ConditionFilter
from plugins.npc_decision_registry._expr import (
    AttrProxy,
    SymbolResolver,
    coerce_weight,
    derive_seed,
    make_query_context,
)
from plugins.npc_decision_registry._models import (
    PLUGIN_ID as PLUGIN_ID,
    ActionBuilder as ActionBuilder,
    CompiledCandidate,
    DecisionCandidate as DecisionCandidate,
    DecisionExplanation as DecisionExplanation,
    RngProvider as RngProvider,
    WeightFn as WeightFn,
    WeightSpec as WeightSpec,
    build_candidate_action,
    compile_candidate,
)
from plugins.sampling import SamplingRng

_UNSET = object()


class NpcDecisionRegistry:
    """无状态、感知插件加载顺序的 NPC 加权决策注册表，支持内核与独立单测两种用法。"""

    def __init__(self) -> None:
        """初始化候选分模块表、安全包含谓词映射、编译索引缓存与可选配置。"""
        self._by_module: dict[str, dict[str, CompiledCandidate]] = {}
        self._safe_contains_by_spec: dict[tuple[str, type[Any], Any], str] = {}
        self._safe_contains_by_key: dict[str, tuple[str, Any]] = {}
        self._rng_provider: RngProvider | None = None
        self._symbol_resolver: SymbolResolver | None = None
        self._compiled_for: object = _UNSET
        self._active_order: tuple[CompiledCandidate, ...] = ()
        self._rank_by_id: dict[str, int] = {}
        self._filter: ConditionFilter[CompiledCandidate] = (
            ConditionFilter.build(())
        )

    def _intern_safe_contains(self, attr: str, item: Any) -> str:
        spec_key = (attr, type(item), item)
        pred_key = self._safe_contains_by_spec.get(spec_key)
        if pred_key is None:
            pred_key = f"\x00safe_contains:{len(self._safe_contains_by_key)}"
            self._safe_contains_by_spec[spec_key] = pred_key
            self._safe_contains_by_key[pred_key] = (attr, item)
        return pred_key

    def register_candidate(
        self,
        candidate: DecisionCandidate,
        *,
        default_module: str = "",
    ) -> DecisionCandidate:
        """编译并登记候选条目；若未声明 module，依次回退至 build_action.__module__ 与 default_module。"""
        if not isinstance(candidate, DecisionCandidate):
            raise TypeError(
                "candidate must be DecisionCandidate, "
                f"got {type(candidate).__name__}"
            )
        resolved_mod = candidate.module
        if not resolved_mod and candidate.build_action is not None:
            fn_mod = getattr(candidate.build_action, "__module__", "")
            if isinstance(fn_mod, str) and fn_mod:
                resolved_mod = fn_mod
        if not resolved_mod and default_module:
            resolved_mod = default_module
        stored = (
            candidate
            if resolved_mod == candidate.module
            else replace(candidate, module=resolved_mod)
        )
        compiled = compile_candidate(stored, self._intern_safe_contains)
        bucket = self._by_module.setdefault(stored.module, {})
        bucket[stored.candidate_id] = compiled
        self._compiled_for = _UNSET
        return stored

    def unregister_candidate(
        self, candidate_id: str, *, module: str | None = None
    ) -> bool:
        """按候选标识（及可选归属模块）移除已登记候选，返回是否至少移除一条。"""
        removed = False
        if module is not None:
            bucket = self._by_module.get(module)
            if bucket is not None and candidate_id in bucket:
                del bucket[candidate_id]
                if not bucket:
                    del self._by_module[module]
                removed = True
        else:
            empty_mods: list[str] = []
            for mod, bucket in self._by_module.items():
                if candidate_id in bucket:
                    del bucket[candidate_id]
                    removed = True
                    if not bucket:
                        empty_mods.append(mod)
            for mod in empty_mods:
                del self._by_module[mod]
        if removed:
            self._compiled_for = _UNSET
        return removed

    def clear_candidates(self) -> None:
        """清空全部已登记候选、安全包含谓词映射及已编译的 ConditionFilter 缓存。"""
        self._by_module.clear()
        self._safe_contains_by_spec.clear()
        self._safe_contains_by_key.clear()
        self.clear_compiled()

    def set_rng_provider(self, provider: RngProvider | None) -> None:
        """设置或清除默认确定性随机流提供器（接收 game, who 并返回 SamplingRng）。"""
        if provider is not None and not callable(provider):
            raise TypeError(
                "rng_provider must be callable or None, "
                f"got {type(provider).__name__}"
            )
        self._rng_provider = provider

    def set_symbol_resolver(self, resolver: SymbolResolver | None) -> None:
        """设置或清除自定义只读符号解析器（接收 game, who, symbol_name）。"""
        if resolver is not None and not callable(resolver):
            raise TypeError(
                "symbol_resolver must be callable or None, "
                f"got {type(resolver).__name__}"
            )
        self._symbol_resolver = resolver

    def sync_loaded(self, plugins: tuple[str, ...] | None) -> None:
        """按插件加载顺序（或独立模式全量）合并覆盖同 ID 候选并重建 ConditionFilter 索引。"""
        merged: dict[str, CompiledCandidate] = {}
        if plugins is None:
            for bucket in self._by_module.values():
                for cid, entry in bucket.items():
                    merged[cid] = entry
        else:
            seen: set[str] = set()
            for mod in plugins:
                if mod in seen:
                    continue
                seen.add(mod)
                bucket = self._by_module.get(mod)
                if bucket:
                    for cid, entry in bucket.items():
                        merged[cid] = entry
        ordered = tuple(merged.values())
        self._active_order = ordered
        self._rank_by_id = {
            item.candidate.candidate_id: idx for idx, item in enumerate(ordered)
        }
        items = [
            (item.filter_conditions, item)
            for item in ordered
            if not item.always_false
        ]
        self._filter = ConditionFilter.build(items)
        self._compiled_for = plugins

    def clear_compiled(self) -> None:
        """清空当前已编译的活跃候选表与 ConditionFilter 缓存（卸载插件时调用）。"""
        self._compiled_for = _UNSET
        self._active_order = ()
        self._rank_by_id = {}
        self._filter = ConditionFilter.build(())

    def _ensure_synced(self, plugins: tuple[str, ...] | None) -> None:
        if self._compiled_for != plugins:
            self.sync_loaded(plugins)

    def active_candidates(
        self, plugins: tuple[str, ...] | None = None
    ) -> tuple[DecisionCandidate, ...]:
        """返回在当前活跃插件集（或独立模式全量）下可见的候选元组（按加载顺序）。"""
        self._ensure_synced(plugins)
        return tuple(item.candidate for item in self._active_order)

    def _resolve_rng(
        self,
        game: core.GameState,
        who: str,
        rng: SamplingRng | None,
        *,
        copy_rng: bool,
    ) -> tuple[SamplingRng, int | None]:
        if rng is not None:
            if not isinstance(rng, SamplingRng):
                raise TypeError(
                    f"rng must be SamplingRng or None, got {type(rng).__name__}"
                )
            return (rng.copy() if copy_rng else rng, None)
        if self._rng_provider is not None:
            provided = self._rng_provider(game, who)
            if not isinstance(provided, SamplingRng):
                raise TypeError(
                    "rng_provider must return SamplingRng, "
                    f"got {type(provided).__name__}"
                )
            return (provided.copy() if copy_rng else provided, None)
        seed = derive_seed(game.clock, who)
        return (SamplingRng(seed), seed)

    def _evaluate_weight(
        self,
        item: CompiledCandidate,
        game: core.GameState,
        who: str,
        proxy: AttrProxy,
        eval_predicate: Callable[[AttrProxy, str], bool],
        eval_formula: Callable[[AttrProxy, str], int | Fraction],
        attr_cache: dict[str, Any],
        bool_cache: dict[str, bool],
        formula_cache: dict[str, int | Fraction],
    ) -> float:
        if item.static_weight is not None:
            return item.static_weight
        if item.weight_formula is not None:
            raw = item.weight_formula.eval(
                proxy,
                bool_eval=eval_predicate,
                formula_eval=eval_formula,
                attr_cache=attr_cache,
                bool_cache=bool_cache,
                formula_cache=formula_cache,
            )
            return coerce_weight(raw, allow_negative=True)
        assert item.weight_fn is not None
        return coerce_weight(item.weight_fn(game, who), allow_negative=True)

    def _evaluate(
        self,
        game: core.GameState,
        who: str,
        *,
        rng: SamplingRng | None,
        plugins: tuple[str, ...] | None,
        copy_rng: bool,
    ) -> DecisionExplanation:
        self._ensure_synced(plugins)
        if not self._active_order:
            return DecisionExplanation(
                eligible=(), weights=(), chosen=None, action=None, seed=None
            )
        attr_cache: dict[str, Any] = {}
        bool_cache: dict[str, bool] = {}
        formula_cache: dict[str, int | Fraction] = {}
        proxy, eval_predicate, eval_formula = make_query_context(
            game,
            who,
            self._symbol_resolver,
            self._safe_contains_by_key,
            attr_cache,
        )
        matched = self._filter.match(
            proxy,
            predicate_eval=eval_predicate,
            attr_cache=attr_cache,
            pred_cache=bool_cache,
        )
        matched.sort(
            key=lambda item: self._rank_by_id[item.candidate.candidate_id]
        )
        eligible_items: list[CompiledCandidate] = []
        weights: list[float] = []
        for item in matched:
            if item.residual_expr is not None and not item.residual_expr.eval(
                proxy,
                bool_eval=eval_predicate,
                formula_eval=eval_formula,
                attr_cache=attr_cache,
                bool_cache=bool_cache,
                formula_cache=formula_cache,
            ):
                continue
            w = self._evaluate_weight(
                item,
                game,
                who,
                proxy,
                eval_predicate,
                eval_formula,
                attr_cache,
                bool_cache,
                formula_cache,
            )
            eligible_items.append(item)
            weights.append(w)
        eligible_cands = tuple(item.candidate for item in eligible_items)
        weight_pairs = tuple(
            (item.candidate.candidate_id, w)
            for item, w in zip(eligible_items, weights, strict=True)
        )
        if not eligible_items:
            return DecisionExplanation(
                eligible=(), weights=(), chosen=None, action=None, seed=None
            )
        effective_rng, seed = self._resolve_rng(
            game, who, rng, copy_rng=copy_rng
        )
        idx = effective_rng.weighted_index(weights)
        if idx is None:
            return DecisionExplanation(
                eligible=eligible_cands,
                weights=weight_pairs,
                chosen=None,
                action=None,
                seed=seed,
            )
        chosen = eligible_cands[idx]
        action = build_candidate_action(chosen, game, who)
        return DecisionExplanation(
            eligible=eligible_cands,
            weights=weight_pairs,
            chosen=chosen,
            action=action,
            seed=seed,
        )

    def explain_decision(
        self,
        game: core.GameState,
        who: str,
        *,
        rng: SamplingRng | None = None,
        plugins: tuple[str, ...] | None = None,
    ) -> DecisionExplanation:
        """纯只读执行一次完整条件过滤、权重计算与加权抽取解释，不推进外部传入的 rng。"""
        return self._evaluate(
            game, who, rng=rng, plugins=plugins, copy_rng=True
        )

    def decide(
        self,
        game: core.GameState,
        who: str,
        *,
        rng: SamplingRng | None = None,
        plugins: tuple[str, ...] | None = None,
    ) -> core.Action | None:
        """为指定角色执行一次确定性加权 NPC 决策，返回选定 Action 或无可用候选时的 None。"""
        return self._evaluate(
            game, who, rng=rng, plugins=plugins, copy_rng=False
        ).action
