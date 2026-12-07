"""
口上池多标签分桶与最小熵饱和平衡抽样测试（test_dialogue_pool_sampler）
===================================================================
验证 compute_bucket_probabilities 六项核心数学不变量、混合 full_saturation 桶上限、
PriorityLayer 分层截断、动态 WeightFn 与 TagWeightFn 语义、单次抽样标签缓存、
仅对中选条目惰性调用 render 以及 DialogueRegistry 共享标签注册表。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import random

from Script.Modules.gameplay_resolution.dialogue_pool import (
    BucketStats,
    DialoguePool,
    DialogueRegistry,
    PriorityLayer,
    RenderFn,
    TagRegistry,
    compute_bucket_probabilities,
)
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _Snap:
    """平衡抽样单元测试使用的极简只读快照。"""

    flag_a: bool = False
    flag_b: bool = False
    tag_val: float | None = 1.0
    leaf_w: float = 1.0


class DialoguePoolSamplerTest(FastTestCase):
    """验证多标签分桶、优先级分层与最小熵 50% 单句饱和上限的解析与端到端行为。"""

    def test_compute_bucket_probabilities_six_invariants(self) -> None:
        """六项核心数学不变量在解析函数上精确成立。"""
        p1 = compute_bucket_probabilities(
            (BucketStats(10000.0, 1.0, 1.0), BucketStats(1.0, 30.0, 1.0))
        )
        self.assertAlmostEqual(p1[0], 0.5, places=12)
        self.assertAlmostEqual(p1[1], 0.5, places=12)

        p2 = compute_bucket_probabilities(
            (BucketStats(1000.0, 109.0, 100.0), BucketStats(1.0, 30.0, 1.0))
        )
        self.assertAlmostEqual(p2[0], 0.545, places=12)
        self.assertAlmostEqual(p2[0] * (100.0 / 109.0), 0.5, places=12)
        self.assertAlmostEqual(p2[1], 0.455, places=12)

        p3 = compute_bucket_probabilities(
            (BucketStats(10.0, 10.0, 1.0), BucketStats(1.0, 1000.0, 1.0))
        )
        self.assertAlmostEqual(p3[0], 10.0 / 11.0, places=12)
        self.assertAlmostEqual(p3[1], 1.0 / 11.0, places=12)

        p4 = compute_bucket_probabilities(
            (
                BucketStats(50.0, 1.0, 1.0),
                BucketStats(10.0, 10.0, 1.0),
                BucketStats(1.0, 30.0, 1.0),
            )
        )
        self.assertAlmostEqual(p4[0], 0.5, places=12)
        self.assertAlmostEqual(p4[1], 5.0 / 11.0, places=12)
        self.assertAlmostEqual(p4[2], 0.5 / 11.0, places=12)

        p5_eq = compute_bucket_probabilities(
            (BucketStats(10.0, 2.0, 1.0), BucketStats(1.0, 30.0, 1.0))
        )
        self.assertAlmostEqual(p5_eq[0], 10.0 / 11.0, places=12)
        p5_seven = compute_bucket_probabilities(
            (BucketStats(10.0, 19.0, 7.0), BucketStats(1.0, 30.0, 1.0))
        )
        self.assertAlmostEqual(p5_seven[0], 10.0 / 11.0, places=12)

        p6_no_cap = compute_bucket_probabilities(
            (BucketStats(100.0, 1.0, 1.0), BucketStats(1.0, 30.0, 1.0)),
            max_single_prob=1.0,
        )
        self.assertAlmostEqual(p6_no_cap[0], 100.0 / 101.0, places=12)
        self.assertEqual(
            compute_bucket_probabilities((BucketStats(10.0, 1.0, 1.0),)),
            (1.0,),
        )
        self.assertEqual(compute_bucket_probabilities(()), ())

        p6_rem = compute_bucket_probabilities(
            (BucketStats(10.0, 1.0, 1.0), BucketStats(1.0, 1.0, 1.0)),
            max_single_prob=0.4,
        )
        self.assertAlmostEqual(p6_rem[0], 0.4 + 0.2 * (10.0 / 11.0), places=12)
        self.assertAlmostEqual(p6_rem[1], 0.4 + 0.2 * (1.0 / 11.0), places=12)
        self.assertGreater(p6_rem[0], p6_rem[1])
        self.assertAlmostEqual(sum(p6_rem), 1.0, places=12)

        with self.assertRaises(ValueError):
            compute_bucket_probabilities(
                (BucketStats(1.0, 1.0, 1.0), BucketStats(1.0, 1.0, 1.0)),
                max_single_prob=0.0,
            )

    def test_end_to_end_balanced_sampling_invariants(self) -> None:
        """端到端 sample_balanced_match 在极端单句、偏斜桶、大池防稀释与三桶溢出下频率收敛。"""
        snap = _Snap()

        p_cap: DialoguePool[_Snap, str] = DialoguePool("cap")
        p_cap.register_tag("hot", 10000.0)
        p_cap.register(1.0, lambda _s: "hot", entry_id="h", tags=("hot",))
        for i in range(30):
            p_cap.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(101)
        hits = Counter(p_cap.sample_balanced(snap, rng) for _ in range(4000))
        self.assertAlmostEqual(hits["hot"] / 4000, 0.5, delta=0.03)

        p_skew: DialoguePool[_Snap, str] = DialoguePool("skew")
        p_skew.register_tag("skew", 1000.0)
        p_skew.register(100.0, lambda _s: "top", entry_id="top", tags=("skew",))
        for i in range(9):
            p_skew.register(
                1.0, lambda _s: "minor", entry_id=f"m{i}", tags=("skew",)
            )
        for i in range(30):
            p_skew.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(202)
        skew_hits = Counter(
            p_skew.sample_balanced(snap, rng) for _ in range(4000)
        )
        self.assertAlmostEqual(skew_hits["top"] / 4000, 0.5, delta=0.03)
        self.assertAlmostEqual(skew_hits["gen"] / 4000, 0.455, delta=0.03)

        p_large: DialoguePool[_Snap, str] = DialoguePool("large")
        p_large.register_tag("ex", 10.0)
        for i in range(10):
            p_large.register(
                1.0, lambda _s: "ex", entry_id=f"e{i}", tags=("ex",)
            )
        for i in range(1000):
            p_large.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(303)
        large_hits = Counter(
            p_large.sample_balanced(snap, rng) for _ in range(4000)
        )
        self.assertAlmostEqual(
            large_hits["ex"] / 4000, 10.0 / 11.0, delta=0.025
        )

        p_three: DialoguePool[_Snap, str] = DialoguePool("three")
        p_three.register_tag("rare", 50.0)
        p_three.register_tag("ex", 10.0)
        p_three.register(1.0, lambda _s: "rare", entry_id="r", tags=("rare",))
        for i in range(10):
            p_three.register(
                1.0, lambda _s: "ex", entry_id=f"e{i}", tags=("ex",)
            )
        for i in range(30):
            p_three.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(404)
        three_hits = Counter(
            p_three.sample_balanced(snap, rng) for _ in range(6000)
        )
        self.assertAlmostEqual(three_hits["rare"] / 6000, 0.5, delta=0.025)
        self.assertAlmostEqual(three_hits["ex"] / 6000, 5.0 / 11.0, delta=0.025)
        self.assertAlmostEqual(
            three_hits["gen"] / 6000, 0.5 / 11.0, delta=0.015
        )

    def test_full_saturation_pure_and_mixed_bucket_caps(self) -> None:
        """纯 full_saturation 桶上限为 1.0，混合静态条目桶仍保最热静态单句不超 50%。"""
        snap = _Snap()
        p_pure: DialoguePool[_Snap, str] = DialoguePool("pure_fs")
        p_pure.register_tag("fs", 100.0)
        p_pure.register(
            1.0,
            lambda _s: "fs",
            entry_id="fs",
            tags=("fs",),
            full_saturation=True,
        )
        for i in range(10):
            p_pure.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(505)
        pure_hits = Counter(
            p_pure.sample_balanced(snap, rng) for _ in range(3000)
        )
        self.assertAlmostEqual(
            pure_hits["fs"] / 3000, 100.0 / 101.0, delta=0.015
        )

        p_mix: DialoguePool[_Snap, str] = DialoguePool("mix_fs")
        p_mix.register_tag("mix", 1000.0)
        p_mix.register(10.0, lambda _s: "static", entry_id="s", tags=("mix",))
        p_mix.register(
            5.0,
            lambda _s: "dyn",
            entry_id="d",
            tags=("mix",),
            full_saturation=True,
        )
        for i in range(10):
            p_mix.register(1.0, lambda _s: "gen", entry_id=f"g{i}")
        rng = random.Random(606)
        mix_hits = Counter(
            p_mix.sample_balanced(snap, rng) for _ in range(6000)
        )
        self.assertAlmostEqual(mix_hits["static"] / 6000, 0.5, delta=0.025)
        self.assertAlmostEqual(mix_hits["dyn"] / 6000, 0.25, delta=0.025)
        self.assertAlmostEqual(mix_hits["gen"] / 6000, 0.25, delta=0.025)

    def test_priority_layer_cutoff_and_disabled_tag_fallthrough(self) -> None:
        """INTERCEPT 严格截断并按叶权无上限抽样，NORMAL 被标签禁用时回退至 FALLBACK。"""
        pool: DialoguePool[_Snap, str] = DialoguePool("layers")
        pool.register_tag("switch", lambda s: s.tag_val)
        pool.register(
            1.0,
            lambda _s: "fb",
            entry_id="fb",
            layer=PriorityLayer.FALLBACK,
        )
        pool.register(
            1.0,
            lambda _s: "norm",
            entry_id="norm",
            layer=PriorityLayer.NORMAL,
            tags=("switch",),
        )
        pool.register(
            lambda s: 9.0 if s.flag_a else 0.0,
            lambda _s: "int_high",
            entry_id="ih",
            layer=PriorityLayer.INTERCEPT,
        )
        pool.register(
            lambda s: 1.0 if s.flag_b else 0.0,
            lambda _s: "int_low",
            entry_id="il",
            layer=PriorityLayer.INTERCEPT,
        )

        self.assertEqual(
            pool.sample_balanced(_Snap(flag_a=True), random.Random(1)),
            "int_high",
        )
        rng = random.Random(707)
        int_hits = Counter(
            pool.sample_balanced(_Snap(flag_a=True, flag_b=True), rng)
            for _ in range(3000)
        )
        self.assertEqual(set(int_hits.keys()), {"int_high", "int_low"})
        self.assertAlmostEqual(int_hits["int_high"] / 3000, 0.9, delta=0.025)

        self.assertEqual(
            pool.sample_balanced(_Snap(tag_val=1.0), random.Random(2)),
            "norm",
        )
        self.assertEqual(
            pool.sample_balanced(_Snap(tag_val=0.0), random.Random(2)),
            "fb",
        )
        self.assertEqual(
            pool.sample_balanced(_Snap(tag_val=-2.0), random.Random(2)),
            "fb",
        )

        empty_pool: DialoguePool[_Snap, str] = DialoguePool("empty")
        self.assertIsNone(empty_pool.sample_balanced(_Snap(), random.Random(1)))

        p_int_tag: DialoguePool[_Snap, str] = DialoguePool("int_tags")
        p_int_tag.register_tag("ex", 10.0)
        p_int_tag.register(
            1.0,
            lambda _s: "ex_int",
            entry_id="ex_int",
            layer=PriorityLayer.INTERCEPT,
            tags=("ex",),
        )
        for i in range(5):
            p_int_tag.register(
                1.0,
                lambda _s: "gen_int",
                entry_id=f"g_int_{i}",
                layer=PriorityLayer.INTERCEPT,
            )
        rng = random.Random(708)
        int_tag_hits = Counter(
            p_int_tag.sample_balanced(_Snap(), rng) for _ in range(4000)
        )
        self.assertAlmostEqual(
            int_tag_hits["ex_int"] / 4000, 10.0 / 11.0, delta=0.025
        )

    def test_dynamic_tag_semantics_caching_lazy_render_and_registry(
        self,
    ) -> None:
        """动态标签支持 None 不拆桶、1.0 独立成桶、单次缓存、惰性渲染与注册表共享。"""
        tag_calls: list[str] = []
        render_calls: list[str] = []

        def make_render(label: str) -> RenderFn[_Snap, str]:
            def _r(_s: _Snap) -> str:
                render_calls.append(label)
                return label

            return _r

        reg: DialogueRegistry[_Snap, str] = DialogueRegistry()
        reg.register_tag(
            "dyn", lambda s: (tag_calls.append("dyn"), s.tag_val)[1]
        )
        reg.register_tag("one", lambda _s: 1.0)
        p = reg.pool("shared")
        self.assertIs(p.tag_registry, reg.tag_registry)

        p.register(
            lambda s: s.leaf_w,
            make_render("a"),
            entry_id="a",
            tags=("dyn", "unregistered"),
        )
        p.register(10.0, make_render("b"), entry_id="b", tags=("dyn",))
        p.register(1.0, make_render("c"), entry_id="c")

        rng = random.Random(808)
        hits_none = Counter(
            p.sample_balanced(_Snap(tag_val=None, leaf_w=1.0), rng)
            for _ in range(2400)
        )
        self.assertAlmostEqual(hits_none["b"] / 2400, 10.0 / 12.0, delta=0.03)
        self.assertAlmostEqual(hits_none["a"] / 2400, 1.0 / 12.0, delta=0.025)
        self.assertAlmostEqual(hits_none["c"] / 2400, 1.0 / 12.0, delta=0.025)

        tag_calls.clear()
        render_calls.clear()
        res = p.sample_balanced_match(
            _Snap(tag_val=1.0, leaf_w=0.0), random.Random(9)
        )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(tag_calls, ["dyn"])
        self.assertEqual(len(render_calls), 1)
        self.assertEqual(render_calls[0], res.text)
        self.assertNotEqual(res.text, "a")

        p_one = reg.pool("one_split")
        for i in range(10):
            p_one.register(
                1.0, lambda _s: "tagged_one", entry_id=f"t{i}", tags=("one",)
            )
        for i in range(100):
            p_one.register(1.0, lambda _s: "plain", entry_id=f"p{i}")
        rng = random.Random(909)
        split_hits = Counter(
            p_one.sample_balanced(_Snap(), rng) for _ in range(4000)
        )
        self.assertAlmostEqual(split_hits["tagged_one"] / 4000, 0.5, delta=0.03)

        self.assertTrue(reg.unregister_tag("one"))
        self.assertFalse(reg.unregister_tag("one"))
        tr: TagRegistry[_Snap] = TagRegistry()
        tr.register("k", 2)
        cache: dict[str, float | None] = {}
        self.assertEqual(tr.resolve("k", _Snap(), cache), 2.0)
        self.assertIsNone(tr.resolve("missing", _Snap(), cache))
        tr.clear()
        self.assertIsNone(tr.resolve("k", _Snap(), {}))
