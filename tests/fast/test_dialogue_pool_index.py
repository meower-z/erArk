"""
口上池自适应索引边界与回归测试（test_dialogue_pool_index）
==========================================================
覆盖无门控独立函数线性快路径切换、大整数权重分档精度、共享属性优先于谓词短路、
非对称谓词高频粗筛、容器子类自定义 __contains__ 与 NaN/不可哈希等值语义一致性。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrContains,
    AttrEq,
    DialoguePool,
    Pred,
    PriorityLayer,
)
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _Snap:
    """索引边界测试用只读快照。"""

    mode: Any = 0
    tags: Any = ()


class _CaseInsensitiveList(list[str]):
    """重写 __contains__ 的列表子类，用于验证包含门控语义一致。"""

    def __contains__(self, item: object) -> bool:
        if isinstance(item, str):
            low = item.lower()
            return any(x.lower() == low for x in self)
        return super().__contains__(item)


class _MultiEqUnhashable:
    """不可哈希且与多个值相等的测试对象（仅定义 __eq__ 即自动不可哈希）。"""

    def __init__(self, matches: set[int]) -> None:
        self._matches = matches

    def __eq__(self, other: object) -> bool:
        return other in self._matches


class DialoguePoolIndexEdgeTest(FastTestCase):
    """验证三级索引各边界与快路径语义一致。"""

    def test_ungated_distinct_callables_use_linear_fast_path(self) -> None:
        """无门控且各条目使用独立可调用权重时走线性快路径，加入门控后切换索引。"""
        pool: DialoguePool[_Snap, str] = DialoguePool("lin")
        for i in range(10):
            pool.register(
                lambda _s, k=i: float(k + 1),
                lambda _s, k=i: f"e{k}",
                entry_id=f"e{i}",
            )
        snap = _Snap()
        self.assertIsNotNone(pool.sample(snap, random.Random(3), tiered=True))
        self.assertIsNotNone(pool._linear)
        self.assertIsNone(pool._index)

        gated = pool.register(
            5.0,
            lambda _s: "g",
            entry_id="g",
            gates=(AttrEq("mode", 1),),
        )
        self.assertIsNone(pool._linear)
        self.assertIsNotNone(pool.sample(snap, random.Random(3), tiered=True))
        self.assertIsNone(pool._linear)
        self.assertIsNotNone(pool._index)

        self.assertTrue(pool.unregister(gated))
        self.assertIsNotNone(pool.sample(snap, random.Random(3), tiered=True))
        self.assertIsNotNone(pool._linear)
        self.assertIsNone(pool._index)

    def test_large_int_weights_preserve_distinct_tiers(self) -> None:
        """超过 float 精确范围的整数权重在快路径与索引路径下均保持独立分档。"""
        big0 = 2**53
        big1 = 2**53 + 1
        for with_gate in (False, True):
            with self.subTest(with_gate=with_gate):
                pool: DialoguePool[_Snap, str] = DialoguePool("big")
                gs = (AttrEq("mode", 1),) if with_gate else ()
                pool.register(
                    lambda _s: big0, lambda _s: "b0", entry_id="b0", gates=gs
                )
                pool.register(
                    lambda _s: big1, lambda _s: "b1", entry_id="b1", gates=gs
                )
                seen: set[float] = set()
                for seed in range(20):
                    m = pool.sample_match(
                        _Snap(mode=1), random.Random(seed), tiered=True
                    )
                    self.assertIsNotNone(m)
                    assert m is not None
                    seen.add(m.weight)
                self.assertEqual(seen, {big0, big1})

    def test_shared_attr_gate_short_circuits_before_preds_in_large_pool(
        self,
    ) -> None:
        """超过 16 组共享同一属性门控且各带不同谓词时，属性不匹配应零谓词短路且不报错。"""
        for n in (10, 25):
            with self.subTest(n=n):
                pool: DialoguePool[_Snap, str] = DialoguePool("attr_first")
                for i in range(n):
                    pool.register(
                        1.0,
                        lambda _s, k=i: f"p{k}",
                        entry_id=f"p{i}",
                        gates=(AttrEq("mode", 1), Pred(f"p_{i}")),
                    )
                self.assertIsNone(pool.sample(_Snap(mode=2), random.Random(1)))

    def test_asymmetric_pred_pool_prunes_by_common_pred_first(self) -> None:
        """超过 16 组共享一个高频谓词与各自独有谓词时，公共谓词为假仅求值 1 次。"""
        calls: list[str] = []

        def eval_pred(_snap: _Snap, name: str) -> bool:
            calls.append(name)
            return name != "common_false"

        pool: DialoguePool[_Snap, str] = DialoguePool(
            "asym_pred", predicate_eval=eval_pred
        )
        for i in range(50):
            pool.register(
                1.0,
                lambda _s, k=i: f"u{k}",
                entry_id=f"u{i}",
                gates=(Pred("common_false"), Pred(f"unique_{i}")),
            )
        self.assertIsNone(pool.sample(_Snap(), random.Random(1)))
        self.assertEqual(calls, ["common_false"])

    def test_attr_contains_respects_custom_subclass_contains(self) -> None:
        """重写 __contains__ 的列表子类在小池叶节点与大池聚类路径下匹配结果一致。"""
        for extra in (0, 25):
            with self.subTest(extra=extra):
                pool: DialoguePool[_Snap, str] = DialoguePool("sub_box")
                pool.register(
                    1.0,
                    lambda _s: "hit",
                    entry_id="hit",
                    gates=(AttrContains("tags", "A"),),
                )
                for i in range(extra):
                    pool.register(
                        1.0,
                        lambda _s, k=i: f"x{k}",
                        entry_id=f"x{i}",
                        gates=(AttrContains("tags", f"OTHER_{i}"),),
                    )
                snap = _Snap(tags=_CaseInsensitiveList(["a"]))
                self.assertEqual(pool.sample(snap, random.Random(1)), "hit")

    def test_attr_eq_nan_and_unhashable_multi_match_parity(self) -> None:
        """AttrEq 在聚类路径下拒绝同对象 NaN 且为不可哈希值收集全部相等键。"""
        nan = float("nan")
        for extra in (0, 25):
            with self.subTest(case="nan", extra=extra):
                pool: DialoguePool[_Snap, str] = DialoguePool("nan")
                pool.register(
                    1.0,
                    lambda _s: "bad",
                    entry_id="bad",
                    gates=(AttrEq("mode", nan),),
                )
                for i in range(extra):
                    pool.register(
                        1.0,
                        lambda _s, k=i: f"o{k}",
                        entry_id=f"o{i}",
                        gates=(AttrEq("mode", i),),
                    )
                self.assertIsNone(
                    pool.sample(_Snap(mode=nan), random.Random(1))
                )

        pool_u: DialoguePool[_Snap, str] = DialoguePool("unhash")
        for i in range(25):
            pool_u.register(
                1.0,
                lambda _s, k=i: f"m{k}",
                entry_id=f"m{i:02d}",
                gates=(AttrEq("mode", i),),
            )
        snap_u = _Snap(mode=_MultiEqUnhashable({3, 17}))
        seen = {pool_u.sample(snap_u, random.Random(s)) for s in range(30)}
        self.assertEqual(seen, {"m3", "m17"})

    def test_subgroup_key_separates_layer_tags_and_full_saturation(
        self,
    ) -> None:
        """同门控组同权条目仅在分层、标签集与饱和标记全一致时合并等权子组。"""
        pool: DialoguePool[_Snap, str] = DialoguePool("sg_split")
        g = (AttrEq("mode", 1),)
        pool.register(2.0, lambda _s: "a1", entry_id="a1", gates=g, tags=("x",))
        pool.register(2.0, lambda _s: "a2", entry_id="a2", gates=g, tags=("x",))
        pool.register(2.0, lambda _s: "b1", entry_id="b1", gates=g, tags=("y",))
        pool.register(
            2.0,
            lambda _s: "fs",
            entry_id="fs",
            gates=g,
            tags=("x",),
            full_saturation=True,
        )
        pool.register(
            2.0,
            lambda _s: "fb",
            entry_id="fb",
            gates=g,
            tags=("x",),
            layer=PriorityLayer.FALLBACK,
        )
        self.assertIsNotNone(
            pool.sample_balanced(_Snap(mode=1), random.Random(1))
        )
        self.assertIsNotNone(pool._index)
        assert pool._index is not None
        grp = pool._index.match(_Snap(mode=1))[0]
        self.assertIsNone(grp.single_const_subgroup)
        self.assertEqual(len(grp.subgroups), 4)
        self.assertEqual(
            sorted(len(sg.entries) for sg in grp.subgroups), [1, 1, 1, 2]
        )

    def test_balanced_linear_and_indexed_exact_equivalence(self) -> None:
        """线性快路径与自适应索引路径在 sample_balanced_match 下逐种子完全等价。"""
        linear_pool: DialoguePool[_Snap, str] = DialoguePool("bal_lin")
        indexed_pool: DialoguePool[_Snap, str] = DialoguePool("bal_idx")

        specs: tuple[tuple[str, float, int, tuple[str, ...], bool], ...] = (
            ("e0", 1.0, PriorityLayer.NORMAL, ("ex",), False),
            ("e1", 5.0, PriorityLayer.NORMAL, ("ex", "sp"), False),
            ("e2", 2.0, PriorityLayer.NORMAL, (), False),
            ("e3", 1.0, PriorityLayer.NORMAL, ("pd",), True),
            ("e4", 3.0, PriorityLayer.NORMAL, ("off",), False),
            ("e5", 1.0, PriorityLayer.FALLBACK, (), True),
            ("e6", 10.0, PriorityLayer.INTERCEPT, ("int_flag",), False),
        )

        for p in (linear_pool, indexed_pool):
            p.register_tag("ex", 10.0)
            p.register_tag("sp", lambda s: 5.0 if s.mode == 1 else None)
            p.register_tag("pd", lambda s: 0.5 if s.mode != 2 else 0.0)
            p.register_tag("off", lambda _s: 0.0)
            p.register_tag("int_flag", lambda s: 1.0 if s.mode == 3 else 0.0)
            for eid, w, layer, tags, fs in specs:
                p.register(
                    lambda _s, val=w: val,
                    lambda _s, out=eid: out,
                    entry_id=eid,
                    source="s",
                    layer=layer,
                    tags=tags,
                    full_saturation=fs,
                )

        indexed_pool.register(
            1.0,
            lambda _s: "never",
            entry_id="never",
            gates=(AttrEq("mode", 999),),
        )

        for mode in (0, 1, 2, 3):
            snap = _Snap(mode=mode)
            for seed in range(20):
                m_lin = linear_pool.sample_balanced_match(
                    snap, random.Random(seed)
                )
                m_idx = indexed_pool.sample_balanced_match(
                    snap, random.Random(seed)
                )
                self.assertEqual(m_lin, m_idx)
        self.assertIsNotNone(linear_pool._linear)
        self.assertIsNone(linear_pool._index)
        self.assertIsNone(indexed_pool._linear)
        self.assertIsNotNone(indexed_pool._index)
