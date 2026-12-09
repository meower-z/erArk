"""
对话注册表可见性短路与多标签饱和度实现（_registry）
=================================================
纯 Python 实现：在评估任何条件过滤、表达式、饱和度或随机采样前，
强制先执行 O(1) 的 player_context.can_see(game, who) 同房可见性短路；
多标签反重复饱和度与冷却步数完全内聚于本插件，安全渲染后向叙事流发送 StoryPayload。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from fractions import Fraction
from typing import Any

from Script.Kernel import core
from plugins import narrative_stream_protocol as nsp
from plugins import player_context
from plugins.condition_filter import Condition, ConditionFilter
from plugins.dialogue_registry._expr import (
    AttrProxy,
    SymbolResolver,
    coerce_weight,
    derive_seed,
    make_query_context,
)
from plugins.dialogue_registry._models import (
    PLUGIN_ID as PLUGIN_ID,
    CompiledEntry,
    DialogueEntry as DialogueEntry,
    DialogueExplanation as DialogueExplanation,
    DialogueSelection as DialogueSelection,
    RngProvider as RngProvider,
    SaturationPolicy as SaturationPolicy,
    TextBuilder as TextBuilder,
    WeightFn as WeightFn,
    WeightSpec as WeightSpec,
    compile_entry,
    empty_explanation,
    render_entry_text,
)
from plugins.dialogue_registry._saturation import SaturationTracker
from plugins.sampling import SamplingRng

_UNSET = object()


class DialogueRegistry:
    """多标签加权对话门控注册表，强制优先同房可见性短路并维护可清理的反重复饱和度状态。"""

    def __init__(
        self, *, saturation_policy: SaturationPolicy | None = None
    ) -> None:
        """初始化对话条目分模块表、安全包含谓词映射、按触发器分桶索引与饱和度状态。"""
        self._by_module: dict[str, dict[str, CompiledEntry]] = {}
        self._safe_contains_by_spec: dict[tuple[str, type[Any], Any], str] = {}
        self._safe_contains_by_key: dict[str, tuple[str, Any]] = {}
        self._saturation = SaturationTracker(saturation_policy)
        self._stream: nsp.NarrativeStream | None = None
        self._rng_provider: RngProvider | None = None
        self._symbol_resolver: SymbolResolver | None = None
        self._compiled_for: object = _UNSET
        self._active_order: tuple[CompiledEntry, ...] = ()
        self._rank_by_id: dict[str, int] = {}
        self._filters_by_trigger: dict[str, ConditionFilter[CompiledEntry]] = {}

    def _intern_safe_contains(self, attr: str, item: Any) -> str:
        spec_key = (attr, type(item), item)
        pred_key = self._safe_contains_by_spec.get(spec_key)
        if pred_key is None:
            pred_key = f"\x00safe_contains:{len(self._safe_contains_by_key)}"
            self._safe_contains_by_spec[spec_key] = pred_key
            self._safe_contains_by_key[pred_key] = (attr, item)
        return pred_key

    def register_entry(
        self,
        entry: DialogueEntry,
        *,
        default_module: str = "",
    ) -> DialogueEntry:
        """编译并登记对话条目；若未声明 module，依次回退至 callable text.__module__ 与 default_module。"""
        if not isinstance(entry, DialogueEntry):
            raise TypeError(
                f"entry must be DialogueEntry, got {type(entry).__name__}"
            )
        resolved_mod = entry.module
        if not resolved_mod and callable(entry.text):
            fn_mod = getattr(entry.text, "__module__", "")
            if isinstance(fn_mod, str) and fn_mod:
                resolved_mod = fn_mod
        if not resolved_mod and default_module:
            resolved_mod = default_module
        stored = (
            entry
            if resolved_mod == entry.module
            else replace(entry, module=resolved_mod)
        )
        compiled = compile_entry(stored, self._intern_safe_contains)
        bucket = self._by_module.setdefault(stored.module, {})
        bucket[stored.entry_id] = compiled
        self._compiled_for = _UNSET
        return stored

    def unregister_entry(
        self, entry_id: str, *, module: str | None = None
    ) -> bool:
        """按条目标识（及可选模块名）移除已登记对话条目，返回是否至少移除一条。"""
        removed = False
        if module is not None:
            bucket = self._by_module.get(module)
            if bucket is not None and entry_id in bucket:
                del bucket[entry_id]
                if not bucket:
                    del self._by_module[module]
                removed = True
        else:
            empty_mods: list[str] = []
            for mod, bucket in self._by_module.items():
                if entry_id in bucket:
                    del bucket[entry_id]
                    removed = True
                    if not bucket:
                        empty_mods.append(mod)
            for mod in empty_mods:
                del self._by_module[mod]
        if removed:
            self._compiled_for = _UNSET
        return removed

    def clear_entries(self) -> None:
        """清空全部已登记对话条目、安全包含谓词映射及已编译的触发器筛选缓存。"""
        self._by_module.clear()
        self._safe_contains_by_spec.clear()
        self._safe_contains_by_key.clear()
        self.clear_compiled()

    def set_saturation_policy(self, policy: SaturationPolicy) -> None:
        """更新多标签饱和度反重复策略并按新窗口截断历史队列。"""
        self._saturation.set_policy(policy)

    def reset_saturation(self) -> None:
        """清空全部暂态饱和度滑窗历史与冷却步数计数。"""
        self._saturation.reset()

    def set_stream(self, stream: nsp.NarrativeStream | None) -> None:
        """设置或清除对话发射的目标 NarrativeStream，传 None 时回退全局默认流。"""
        if stream is not None and not isinstance(stream, nsp.NarrativeStream):
            raise TypeError(
                "stream must be NarrativeStream or None, "
                f"got {type(stream).__name__}"
            )
        self._stream = stream

    def set_rng_provider(self, provider: RngProvider | None) -> None:
        """设置或清除默认确定性随机流提供器（接收 game, who, trigger）。"""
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
        """按插件加载顺序（或独立全量模式）合并覆盖同 ID 条目并按触发器重建 ConditionFilter。"""
        merged: dict[str, CompiledEntry] = {}
        if plugins is None:
            for bucket in self._by_module.values():
                for eid, entry in bucket.items():
                    merged[eid] = entry
        else:
            seen: set[str] = set()
            for mod in plugins:
                if mod in seen:
                    continue
                seen.add(mod)
                bucket = self._by_module.get(mod)
                if bucket:
                    for eid, entry in bucket.items():
                        merged[eid] = entry
        ordered = tuple(merged.values())
        self._active_order = ordered
        self._rank_by_id = {
            item.entry.entry_id: idx for idx, item in enumerate(ordered)
        }
        by_trigger: dict[
            str, list[tuple[tuple[Condition, ...], CompiledEntry]]
        ] = {}
        for item in ordered:
            if item.always_false:
                continue
            by_trigger.setdefault(item.entry.trigger, []).append(
                (item.filter_conditions, item)
            )
        self._filters_by_trigger = {
            trig: ConditionFilter.build(items)
            for trig, items in by_trigger.items()
        }
        self._compiled_for = plugins

    def clear_compiled(self) -> None:
        """清空已编译活跃条目表与按触发器分桶的 ConditionFilter 缓存。"""
        self._compiled_for = _UNSET
        self._active_order = ()
        self._rank_by_id = {}
        self._filters_by_trigger = {}

    def _ensure_synced(self, plugins: tuple[str, ...] | None) -> None:
        if self._compiled_for != plugins:
            self.sync_loaded(plugins)

    def active_entries(
        self,
        trigger: str | None = None,
        *,
        plugins: tuple[str, ...] | None = None,
    ) -> tuple[DialogueEntry, ...]:
        """返回在当前活跃插件集下可见的对话条目元组，可选按 trigger 过滤。"""
        self._ensure_synced(plugins)
        if trigger is None:
            return tuple(item.entry for item in self._active_order)
        return tuple(
            item.entry
            for item in self._active_order
            if item.entry.trigger == trigger
        )

    def _resolve_rng(
        self,
        game: core.GameState,
        who: str,
        trigger: str,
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
            provided = self._rng_provider(game, who, trigger)
            if not isinstance(provided, SamplingRng):
                raise TypeError(
                    "rng_provider must return SamplingRng, "
                    f"got {type(provided).__name__}"
                )
            return (provided.copy() if copy_rng else provided, None)
        seed = derive_seed(
            game.clock, who, trigger, self._saturation.emission_step
        )
        return (SamplingRng(seed), seed)

    def _evaluate_base_weight(
        self,
        item: CompiledEntry,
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
        trigger: str,
        *,
        context: Mapping[str, Any] | None,
        rng: SamplingRng | None,
        ignore_visibility: bool,
        plugins: tuple[str, ...] | None,
        advance_saturation: bool,
        copy_rng: bool,
    ) -> DialogueExplanation:
        if not ignore_visibility and not player_context.can_see(game, who):
            return empty_explanation(trigger, skipped_invisible=True)
        self._ensure_synced(plugins)
        trig_filter = self._filters_by_trigger.get(trigger)
        if trig_filter is None:
            return empty_explanation(trigger)
        attr_cache: dict[str, Any] = {}
        bool_cache: dict[str, bool] = {}
        formula_cache: dict[str, int | Fraction] = {}
        proxy, eval_predicate, eval_formula = make_query_context(
            game,
            who,
            trigger,
            self._symbol_resolver,
            context,
            self._safe_contains_by_key,
            attr_cache,
        )
        matched = trig_filter.match(
            proxy,
            predicate_eval=eval_predicate,
            attr_cache=attr_cache,
            pred_cache=bool_cache,
        )
        matched.sort(key=lambda item: self._rank_by_id[item.entry.entry_id])
        eligible_items: list[CompiledEntry] = []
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
            base_w = self._evaluate_base_weight(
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
            weights.append(
                self._saturation.effective_weight(item.entry, base_w)
            )
        eligible_entries = tuple(item.entry for item in eligible_items)
        weight_pairs = tuple(
            (item.entry.entry_id, w)
            for item, w in zip(eligible_items, weights, strict=True)
        )
        if not eligible_items:
            return empty_explanation(trigger)
        effective_rng, seed = self._resolve_rng(
            game, who, trigger, rng, copy_rng=copy_rng
        )
        idx = effective_rng.weighted_index(weights)
        if idx is None:
            return empty_explanation(
                trigger,
                eligible=eligible_entries,
                weights=weight_pairs,
                seed=seed,
            )
        chosen = eligible_entries[idx]
        eff_weight = weights[idx]
        rendered = render_entry_text(chosen, game, who, trigger, context)
        if advance_saturation:
            self._saturation.record(chosen)
        sel = DialogueSelection(
            entry=chosen,
            rendered_text=rendered,
            effective_weight=eff_weight,
            skipped_invisible=False,
        )
        return DialogueExplanation(
            trigger=trigger,
            skipped_invisible=False,
            eligible=eligible_entries,
            weights=weight_pairs,
            chosen=chosen,
            rendered_text=rendered,
            seed=seed,
            selection=sel,
        )

    def select_dialogue(
        self,
        game: core.GameState,
        who: str,
        trigger: str,
        *,
        context: Mapping[str, Any] | None = None,
        rng: SamplingRng | None = None,
        ignore_visibility: bool = False,
        plugins: tuple[str, ...] | None = None,
    ) -> DialogueSelection | None:
        """优先执行同房可见性短路，命中时返回 DialogueSelection 并推进饱和度，否则返回 None。"""
        if not ignore_visibility and not player_context.can_see(game, who):
            return None
        exp = self._evaluate(
            game,
            who,
            trigger,
            context=context,
            rng=rng,
            ignore_visibility=True,
            plugins=plugins,
            advance_saturation=True,
            copy_rng=False,
        )
        return None if exp.chosen is None else exp.selection

    def emit_dialogue(
        self,
        game: core.GameState,
        who: str,
        trigger: str,
        *,
        context: Mapping[str, Any] | None = None,
        rng: SamplingRng | None = None,
        ignore_visibility: bool = False,
        plugins: tuple[str, ...] | None = None,
    ) -> DialogueSelection:
        """优先执行同房可见性短路；选中台词时向叙事流发送 StoryPayload 并推进饱和度。"""
        exp = self._evaluate(
            game,
            who,
            trigger,
            context=context,
            rng=rng,
            ignore_visibility=ignore_visibility,
            plugins=plugins,
            advance_saturation=True,
            copy_rng=False,
        )
        sel = exp.selection
        if sel.entry is not None and sel.rendered_text is not None:
            payload = nsp.StoryPayload(
                text=sel.rendered_text,
                speaker=who,
                tags=tuple(sorted(sel.entry.tags)),
            )
            stream = (
                nsp.DEFAULT_STREAM if self._stream is None else self._stream
            )
            stream.emit(payload)
        return sel

    def explain_dialogue(
        self,
        game: core.GameState,
        who: str,
        trigger: str,
        *,
        context: Mapping[str, Any] | None = None,
        rng: SamplingRng | None = None,
        ignore_visibility: bool = False,
        plugins: tuple[str, ...] | None = None,
    ) -> DialogueExplanation:
        """纯只读诊断对话过滤、衰减权重与采样结果，不推进饱和度、不写叙事流且不改外部 rng。"""
        return self._evaluate(
            game,
            who,
            trigger,
            context=context,
            rng=rng,
            ignore_visibility=ignore_visibility,
            plugins=plugins,
            advance_saturation=False,
            copy_rng=True,
        )
