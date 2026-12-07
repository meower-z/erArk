"""
通用声明式条件自适应筛选引擎单元测试（test_gate_filter）
======================================================
独立验证 ConditionFilter 的领域无关条件原语、NaN 与不可哈希等值语义、
快速容器与自定义子类包含语义、叶节点与聚类阈值上下一致性、重复条件组合并、
单次查询属性/谓词记忆化与剪枝零求值以及与暴力参照实现的全量等价性。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    Condition,
    ConditionFilter,
    Pred,
)
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _State:
    """领域无关测试快照，不含任何口上概念。"""

    zone: Any = "A"
    phase: Any = 0
    flags: Any = ()
    pred_map: dict[str, bool] | None = None

    def eval_predicate(self, name: str) -> bool:
        """默认谓词回退求值器。"""
        if self.pred_map is None:
            return False
        return bool(self.pred_map.get(name, False))


@dataclass(frozen=True, slots=True)
class _PlainState:
    """不实现 eval_predicate 的极简快照。"""

    code: Any = 0
    items: Any = ()


@dataclass(frozen=True, slots=True)
class _RulePayload:
    """任意非口上业务载荷对象。"""

    rule_id: str
    priority: int


class _CountingState:
    """记录每个属性被读取次数的快照，用于验证单次查询属性缓存。"""

    def __init__(self, zone: str, flags: tuple[str, ...]) -> None:
        """初始化属性值与读取计数器。"""
        self._zone = zone
        self._flags = flags
        self.reads: dict[str, int] = {"zone": 0, "flags": 0}

    @property
    def zone(self) -> str:
        """读取 zone 属性并累加计数。"""
        self.reads["zone"] += 1
        return self._zone

    @property
    def flags(self) -> tuple[str, ...]:
        """读取 flags 属性并累加计数。"""
        self.reads["flags"] += 1
        return self._flags


class _CaseInsensitiveList(list[str]):
    """重写 __contains__ 的列表子类，用于验证包含语义不被快速路径破坏。"""

    def __contains__(self, item: object) -> bool:
        """忽略大小写判定字符串成员关系。"""
        if isinstance(item, str):
            low = item.lower()
            return any(x.lower() == low for x in self)
        return super().__contains__(item)


class _MultiEqUnhashable:
    """不可哈希且与多个整数相等的测试值，用于验证 AttrEq 回退扫描。"""

    def __init__(self, matches: set[int]) -> None:
        """记录所有视为相等的目标整数集合。"""
        self._matches = matches

    def __eq__(self, other: object) -> bool:
        """判断目标是否落在相等集合内。"""
        return other in self._matches


def _brute_match[S, T](
    items: list[tuple[tuple[Condition, ...], T]],
    snap: S,
    pred_eval: Any,
) -> list[T]:
    """逐条线性求值的参照实现，用于验证聚类筛选结果的完备性与零误报。"""
    out: list[T] = []
    for gates, payload in items:
        ok = True
        for g in gates:
            if isinstance(g, AttrEq):
                if not (getattr(snap, g.attr) == g.value):
                    ok = False
                    break
            elif isinstance(g, AttrContains):
                if g.value not in getattr(snap, g.attr):
                    ok = False
                    break
            elif not pred_eval(snap, g.name):
                ok = False
                break
        if ok:
            out.append(payload)
    return out


class GateFilterUnitTest(FastTestCase):
    """验证 ConditionFilter 作为通用条件筛选引擎的正确性、边界语义与剪枝特性。"""

    def test_empty_and_ungated_filters(self) -> None:
        """空索引返回空列表且不访问快照，无条件条目无条件命中。"""
        empty: ConditionFilter[_RulePayload] = ConditionFilter.build(())
        self.assertEqual(len(empty), 0)
        self.assertFalse(empty)
        self.assertEqual(empty.match(object()), [])

        p1 = _RulePayload("always_1", 1)
        p2 = _RulePayload("always_2", 2)
        gf = ConditionFilter.build([((), p1), (frozenset(), p2)])
        self.assertEqual(len(gf), 2)
        self.assertTrue(gf)
        self.assertEqual(gf.match(object()), [p1, p2])

    def test_basic_gates_and_predicate_fallback_error(self) -> None:
        """验证 AttrEq、AttrContains、Pred 及显式/回退/缺失谓词求值器语义。"""
        r_eq = _RulePayload("eq", 1)
        r_in = _RulePayload("in", 2)
        r_pred = _RulePayload("pred", 3)
        r_all = _RulePayload("all", 4)
        gf = ConditionFilter.build(
            [
                ((AttrEq("zone", "B"),), r_eq),
                ((AttrContains("flags", "vip"),), r_in),
                ((Pred("ready"),), r_pred),
                (
                    (
                        AttrEq("zone", "B"),
                        AttrContains("flags", "vip"),
                        Pred("ready"),
                    ),
                    r_all,
                ),
            ]
        )

        snap = _State(
            zone="B", flags=("vip", "night"), pred_map={"ready": True}
        )
        self.assertEqual(
            set(gf.match(snap)),
            {r_eq, r_in, r_pred, r_all},
        )
        self.assertEqual(
            set(gf.match(snap, lambda _s, n: n != "ready")),
            {r_eq, r_in},
        )

        no_eval_gf = ConditionFilter.build([((Pred("need_eval"),), "hit")])
        with self.assertRaises(TypeError):
            no_eval_gf.match(_PlainState())

    def test_duplicate_gate_sets_grouped_and_evaluated_once(self) -> None:
        """相同条件集合的多条载荷自动归并，保留插入序且单次查询仅求值一次。"""
        calls: list[str] = []

        def eval_pred(_s: _PlainState, name: str) -> bool:
            calls.append(name)
            return True

        gates = (AttrEq("code", 7), Pred("shared"))
        payloads = [_RulePayload(f"r{i}", i) for i in range(25)]
        gf = ConditionFilter.build([(gates, p) for p in payloads])
        self.assertEqual(len(gf), 25)

        matched = gf.match(_PlainState(code=7), eval_pred)
        self.assertEqual(matched, payloads)
        self.assertEqual(calls, ["shared"])

    def test_attr_eq_nan_and_unhashable_below_and_above_threshold(self) -> None:
        """NaN 在叶节点与聚类路径均拒绝自等，不可哈希对象收集全部相等键。"""
        nan = float("nan")
        for extra in (0, 25):
            with self.subTest(case="nan", extra=extra):
                items: list[tuple[tuple[Condition, ...], str]] = [
                    ((AttrEq("code", nan),), "nan_hit")
                ]
                items.extend(
                    ((AttrEq("code", i),), f"v{i}") for i in range(extra)
                )
                gf = ConditionFilter.build(items)
                self.assertEqual(gf.match(_PlainState(code=nan)), [])

        for total in (10, 30):
            with self.subTest(case="unhashable", total=total):
                gf = ConditionFilter.build(
                    [((AttrEq("code", i),), i) for i in range(total)]
                )
                hits = gf.match(_PlainState(code=_MultiEqUnhashable({2, 8})))
                self.assertEqual(sorted(hits), [2, 8])

    def test_attr_contains_fast_boxes_unhashable_and_subclass(self) -> None:
        """验证 set/frozenset/dict/tuple/list 含重复或不可哈希项及自定义子类的包含语义。"""
        for extra in (0, 25):
            with self.subTest(extra=extra):
                items: list[tuple[tuple[Condition, ...], str]] = [
                    ((AttrContains("items", "A"),), "hit_a"),
                    ((AttrContains("items", "B"),), "hit_b"),
                ]
                items.extend(
                    ((AttrContains("items", f"K_{i}"),), f"k_{i}")
                    for i in range(extra)
                )
                gf = ConditionFilter.build(items)

                for box in (
                    {"A"},
                    frozenset({"A"}),
                    {"A": 1},
                    ("A", "A"),
                    ["A", "A"],
                    [["unhashable"], "A"],
                    _CaseInsensitiveList(["a"]),
                ):
                    with self.subTest(box_type=type(box).__name__):
                        self.assertEqual(
                            gf.match(_PlainState(items=box)), ["hit_a"]
                        )

                self.assertEqual(
                    sorted(gf.match(_PlainState(items={"A", "B"}))),
                    ["hit_a", "hit_b"],
                )

    def test_memoization_and_pruning_skip_unnecessary_evaluations(self) -> None:
        """单次查询对同一属性与谓词仅求值一次，被剪枝分支零谓词求值。"""
        for n in (10, 30):
            with self.subTest(case="attr_prunes_pred", n=n):
                pred_calls: list[str] = []

                def eval_pred(
                    _s: _CountingState,
                    name: str,
                    *,
                    log: list[str] = pred_calls,
                ) -> bool:
                    log.append(name)
                    return True

                gf = ConditionFilter.build(
                    [
                        (
                            (
                                AttrEq("zone", "TARGET"),
                                AttrContains("flags", f"f{i}"),
                                Pred(f"p{i}"),
                            ),
                            i,
                        )
                        for i in range(n)
                    ]
                )
                snap = _CountingState(zone="OTHER", flags=("f0", "f1"))
                self.assertEqual(gf.match(snap, eval_pred), [])
                self.assertEqual(snap.reads["zone"], 1)
                self.assertEqual(pred_calls, [])

        pred_calls_common: list[str] = []

        def eval_common(_s: _PlainState, name: str) -> bool:
            pred_calls_common.append(name)
            return name != "gate_off"

        gf_pred = ConditionFilter.build(
            [((Pred("gate_off"), Pred(f"leaf_{i}")), i) for i in range(40)]
        )
        self.assertEqual(gf_pred.match(_PlainState(), eval_common), [])
        self.assertEqual(pred_calls_common, ["gate_off"])

        shared_attr_cache: dict[str, Any] = {}
        shared_pred_cache: dict[str, bool] = {}
        snap_cached = _CountingState(zone="Z", flags=("x",))
        eval_count = 0

        def counting_eval(_s: _CountingState, name: str) -> bool:
            nonlocal eval_count
            eval_count += 1
            return name == "ok"

        gf_a = ConditionFilter.build([((AttrEq("zone", "Z"), Pred("ok")), "a")])
        gf_b = ConditionFilter.build(
            [
                (
                    (
                        AttrEq("zone", "Z"),
                        AttrContains("flags", "x"),
                        Pred("ok"),
                    ),
                    "b",
                )
            ]
        )
        self.assertEqual(
            gf_a.match(
                snap_cached,
                counting_eval,
                attr_cache=shared_attr_cache,
                pred_cache=shared_pred_cache,
            ),
            ["a"],
        )
        self.assertEqual(
            gf_b.match(
                snap_cached,
                counting_eval,
                attr_cache=shared_attr_cache,
                pred_cache=shared_pred_cache,
            ),
            ["b"],
        )
        self.assertEqual(snap_cached.reads["zone"], 1)
        self.assertEqual(snap_cached.reads["flags"], 1)
        self.assertEqual(eval_count, 1)

    def test_randomized_parity_with_brute_force_oracle(self) -> None:
        """随机多条件组合在叶节点与多层聚类规模下与线性参照实现完全等价且确定。"""
        rng = random.Random(202612)
        zones = ("Z0", "Z1", "Z2", "Z3")
        phases = (0, 1, 2)
        flag_pool = tuple(f"F{i}" for i in range(8))
        pred_pool = tuple(f"P{i}" for i in range(6))

        for count in (12, 48, 120):
            with self.subTest(count=count):
                items: list[tuple[tuple[Condition, ...], _RulePayload]] = []
                for idx in range(count):
                    gates: list[Condition] = []
                    if rng.random() < 0.7:
                        gates.append(AttrEq("zone", rng.choice(zones)))
                    if rng.random() < 0.5:
                        gates.append(AttrEq("phase", rng.choice(phases)))
                    if rng.random() < 0.6:
                        gates.append(
                            AttrContains("flags", rng.choice(flag_pool))
                        )
                    if rng.random() < 0.5:
                        gates.append(Pred(rng.choice(pred_pool)))
                    if rng.random() < 0.3:
                        gates.append(Pred(rng.choice(pred_pool)))
                    items.append((tuple(gates), _RulePayload(f"id_{idx}", idx)))

                gf1 = ConditionFilter.build(items)
                shuffled = list(items)
                rng.shuffle(shuffled)
                gf2 = ConditionFilter.build(shuffled)

                for _ in range(30):
                    pmap = {p: rng.random() < 0.5 for p in pred_pool}
                    snap = _State(
                        zone=rng.choice(zones),
                        phase=rng.choice(phases),
                        flags=frozenset(
                            f for f in flag_pool if rng.random() < 0.35
                        ),
                        pred_map=pmap,
                    )
                    expected = {
                        p.rule_id
                        for p in _brute_match(
                            items, snap, lambda s, n: s.eval_predicate(n)
                        )
                    }
                    got1 = {p.rule_id for p in gf1.match(snap)}
                    got2 = {p.rule_id for p in gf2.match(snap)}
                    self.assertEqual(got1, expected)
                    self.assertEqual(got2, expected)
