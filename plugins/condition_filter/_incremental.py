from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable
from typing import Any

from plugins.condition_filter._filter import (
    AttrEq,
    Condition,
    ConditionFilter,
    PredicateEvalFn,
)


class IncrementalFilter[T]:
    def __init__(
        self,
        items: Iterable[tuple[Iterable[Condition], T]],
        tracked: Iterable[str],
    ) -> None:
        names = frozenset(tracked)
        groups: dict[
            frozenset[AttrEq], list[tuple[tuple[Condition, ...], T]]
        ] = defaultdict(list)
        for conditions, payload in items:
            conditions = tuple(conditions)
            guards = frozenset(
                c
                for c in conditions
                if isinstance(c, AttrEq) and c.attr in names
            )
            groups[guards].append(
                (tuple(c for c in conditions if c not in guards), payload)
            )

        self._by_attr: dict[str, dict[Hashable, list[int]]] = {}
        self._filters: dict[int, ConditionFilter[T]] = {}
        self._parent = [0]
        edges: dict[tuple[int, AttrEq], int] = {}
        frequency = Counter(c for guards in groups for c in guards)
        for guards, rules in groups.items():
            node = 0
            for guard in sorted(
                guards, key=lambda c: (-frequency[c], c.sort_key())
            ):
                edge = node, guard
                if edge not in edges:
                    edges[edge] = len(self._parent)
                    self._parent.append(node)
                    by_value = self._by_attr.setdefault(guard.attr, {})
                    by_value.setdefault(guard.value, []).append(edges[edge])
                node = edges[edge]
            self._filters[node] = ConditionFilter.build(rules)

    def bind(self) -> FilterCursor[T]:
        return FilterCursor(self)


class FilterCursor[T]:
    def __init__(self, index: IncrementalFilter[T]) -> None:
        self._index = index
        self._enabled: set[int] = set()
        self._children: dict[int, dict[int, None]] = {}
        self._hits: dict[str, list[int]] = {}
        self._dirty = set(index._by_attr)

    def _refresh(self, node: int) -> None:
        while node:
            parent = self._index._parent[node]
            siblings = self._children.get(parent)
            visible = node in self._enabled and (
                node in self._index._filters or node in self._children
            )
            if visible:
                if siblings is not None:
                    siblings[node] = None
                    return
                self._children[parent] = {node: None}
            else:
                if siblings is None or node not in siblings:
                    return
                del siblings[node]
                if siblings:
                    return
                del self._children[parent]
            node = parent

    def match[S](
        self,
        snapshot: S,
        predicate_eval: PredicateEvalFn[S] | None = None,
        *,
        changed: Iterable[str] = (),
        attr_cache: dict[str, Any] | None = None,
        pred_cache: dict[str, bool] | None = None,
    ) -> list[T]:
        attrs = {} if attr_cache is None else attr_cache
        preds = {} if pred_cache is None else pred_cache
        index = self._index
        self._dirty.update(changed)
        for name in self._dirty:
            choices = index._by_attr.get(name)
            if choices is None:
                continue
            if name not in attrs:
                attrs[name] = getattr(snapshot, name)
            value = attrs[name]
            try:
                hits = choices.get(value, []) if value == value else []
            except TypeError:
                hits = [
                    i for k, ids in choices.items() if value == k for i in ids
                ]
            old = self._hits.get(name)
            if old is hits:
                continue
            for node in old or ():
                self._enabled.remove(node)
                self._refresh(node)
            self._hits[name] = hits
            for node in hits:
                self._enabled.add(node)
                self._refresh(node)

        self._dirty.clear()
        result: list[T] = []
        stack = [0]
        while stack:
            node = stack.pop()
            stack.extend(self._children.get(node, ()))
            if (group := index._filters.get(node)) is not None:
                result.extend(
                    group.match(
                        snapshot,
                        predicate_eval,
                        attr_cache=attrs,
                        pred_cache=preds,
                    )
                )
        return result
