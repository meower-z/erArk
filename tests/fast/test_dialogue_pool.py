"""
纯函数口上池单元测试（test_dialogue_pool）
==========================================
验证 DialoguePool 与 DialogueRegistry 的两阶段登记、多插件共建、池隔离、
零权与负权过滤、仅对中选条目惰性调用 render、确定性加权抽样、
分层模式保留重名与匿名条目以及按来源隔离清理。
"""

from __future__ import annotations

from dataclasses import dataclass
import random

from Script.Modules.gameplay_resolution.dialogue_pool import (
    AttrContains,
    AttrEq,
    DialoguePool,
    DialogueRegistry,
    Pred,
    RenderFn,
)
from tests.fast.base import FastTestCase


@dataclass(frozen=True, slots=True)
class _FakeSnapshot:
    """单元测试使用的极简只读状态快照。"""

    actor: str
    mood: int
    allow_special: bool = False


class DialoguePoolUnitTest(FastTestCase):
    """纯函数 DialoguePool 与 DialogueRegistry 的行为测试。"""

    def test_multi_plugin_registration_and_pool_isolation(self) -> None:
        """多个插件向同一行为池登记且单插件跨池登记时，池间完全隔离且同池均可命中。"""
        registry: DialogueRegistry[_FakeSnapshot, str] = DialogueRegistry()
        chat_pool = registry.pool("chat")
        move_pool = registry.pool("move")

        chat_pool.register(
            lambda snap: 1.0 if snap.mood > 0 else 0.0,
            lambda snap: f"a:{snap.actor}",
            entry_id="plugin_a:chat",
            source="plugin_a",
        )
        chat_pool.register(
            lambda snap: 1.0 if snap.mood > 0 else 0.0,
            lambda snap: f"b:{snap.actor}",
            entry_id="plugin_b:chat",
            source="plugin_b",
        )
        move_pool.register(
            lambda snap: 1.0,
            lambda snap: f"move:{snap.actor}",
            entry_id="plugin_a:move",
            source="plugin_a",
        )

        self.assertEqual(set(registry.hook_ids()), {"chat", "move"})
        self.assertIsNone(registry.get("missing"))

        snap = _FakeSnapshot(actor="Amiya", mood=5)
        rng = random.Random(2026)
        seen_chat = {chat_pool.sample(snap, rng) for _ in range(40)}
        self.assertEqual(seen_chat, {"a:Amiya", "b:Amiya"})
        self.assertEqual(move_pool.sample(snap, rng), "move:Amiya")

    def test_zero_and_negative_weights_excluded_without_rendering(self) -> None:
        """权重小于等于 0 的条目永不中选，全零或空池返回 None 且零次调用 render。"""
        pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("empty_check")
        render_calls: list[str] = []
        snap = _FakeSnapshot(actor="Doctor", mood=0)
        rng = random.Random(7)

        self.assertIsNone(pool.sample(snap, rng))
        self.assertIsNone(pool.sample(snap, rng, tiered=True))

        def record_render(tag: str) -> RenderFn[_FakeSnapshot, str]:
            def _render(_snap: _FakeSnapshot) -> str:
                render_calls.append(tag)
                return tag

            return _render

        pool.register(
            lambda _s: 0.0, record_render("zero"), entry_id="e0", source="t"
        )
        pool.register(
            lambda _s: -3.5, record_render("neg"), entry_id="e1", source="t"
        )
        self.assertIsNone(pool.sample(snap, rng))
        self.assertIsNone(pool.sample(snap, rng, tiered=True))
        self.assertEqual(render_calls, [])

        pool.register(
            lambda s: 2.0 if s.allow_special else 0.0,
            record_render("active"),
            entry_id="e2",
            source="t",
        )
        self.assertIsNone(pool.sample(snap, rng))
        self.assertEqual(render_calls, [])

        active_snap = _FakeSnapshot(actor="Doctor", mood=0, allow_special=True)
        self.assertEqual(pool.sample(active_snap, rng), "active")
        self.assertEqual(render_calls, ["active"])

    def test_render_called_lazily_only_for_selected_entry(self) -> None:
        """多条正权重候选参与抽样时，比例与分层模式均只对唯一中选条目调用一次 render。"""

        def make_render(
            tag: str, bucket: dict[str, int]
        ) -> RenderFn[_FakeSnapshot, str]:
            def _render(item_snap: _FakeSnapshot) -> str:
                bucket[tag] += 1
                return f"{tag}:{item_snap.actor}"

            return _render

        for tiered in (False, True):
            with self.subTest(tiered=tiered):
                pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("lazy")
                counts = {f"item_{idx}": 0 for idx in range(5)}
                for idx in range(5):
                    key = f"item_{idx}"
                    pool.register(
                        lambda _s, w=float(idx + 1): w,
                        make_render(key, counts),
                        entry_id=key,
                    )
                cur_snap = _FakeSnapshot(actor="Kaltsit", mood=1)
                match = pool.sample_match(
                    cur_snap, random.Random(42), tiered=tiered
                )
                self.assertIsNotNone(match)
                assert match is not None
                self.assertEqual(sum(counts.values()), 1)
                self.assertEqual(counts[match.entry_id], 1)
                self.assertEqual(match.text, f"{match.entry_id}:Kaltsit")

    def test_deterministic_weighted_sampling_and_tiered_order_invariance(
        self,
    ) -> None:
        """同种子抽样完全可复现，权重比生效，且分层模式唯一标识桶不受登记顺序影响。"""
        pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("weighted")
        pool.register(lambda _s: 1.0, lambda _s: "low", entry_id="low")
        pool.register(lambda _s: 9.0, lambda _s: "high", entry_id="high")
        snap = _FakeSnapshot(actor="P", mood=1)

        seq_a = [pool.sample(snap, random.Random(i)) for i in range(200)]
        seq_b = [pool.sample(snap, random.Random(i)) for i in range(200)]
        self.assertEqual(seq_a, seq_b)
        high_hits = seq_a.count("high")
        self.assertGreater(high_hits, 160)
        self.assertLess(high_hits, 198)

        pool_fwd: DialoguePool[_FakeSnapshot, str] = DialoguePool("tier_fwd")
        pool_rev: DialoguePool[_FakeSnapshot, str] = DialoguePool("tier_rev")
        ids = ("c_line", "a_line", "b_line")
        for eid in ids:
            pool_fwd.register(lambda _s: 5.0, lambda _s, t=eid: t, entry_id=eid)
        for eid in reversed(ids):
            pool_rev.register(lambda _s: 5.0, lambda _s, t=eid: t, entry_id=eid)
        for seed in range(30):
            self.assertEqual(
                pool_fwd.sample(snap, random.Random(seed), tiered=True),
                pool_rev.sample(snap, random.Random(seed), tiered=True),
            )

    def test_tiered_preserves_duplicate_and_anonymous_entry_ids(self) -> None:
        """分层模式下重名非空 entry_id 与匿名条目均全部保留并按 (entry_id, idx) 确定排序。"""
        pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("dup_tiered")
        pool.register(lambda _s: 5.0, lambda _s: "dup_first", entry_id="same")
        pool.register(lambda _s: 5.0, lambda _s: "dup_second", entry_id="same")
        pool.register(lambda _s: 5.0, lambda _s: "anon_first", entry_id="")
        pool.register(lambda _s: 5.0, lambda _s: "anon_second", entry_id="")
        snap = _FakeSnapshot(actor="P", mood=1)

        rng = random.Random(1234)
        hits = {pool.sample(snap, rng, tiered=True) for _ in range(120)}
        self.assertEqual(
            hits, {"dup_first", "dup_second", "anon_first", "anon_second"}
        )

        ordered = ["anon_first", "anon_second", "dup_first", "dup_second"]
        for seed in range(25):
            expected_rng = random.Random(seed)
            expected_rng.choices([5.0], weights=[5.0], k=1)
            expected = expected_rng.choice(ordered)
            actual = pool.sample(snap, random.Random(seed), tiered=True)
            self.assertEqual(actual, expected)

    def test_unregister_and_source_scoped_cleanup(self) -> None:
        """单条注销与按来源注销互不影响其他插件登记的条目。"""
        registry: DialogueRegistry[_FakeSnapshot, str] = DialogueRegistry()
        chat = registry.pool("chat")
        e_cfg = chat.register(
            lambda _s: 1.0,
            lambda _s: "cfg",
            entry_id="cfg_1",
            source="config_talk",
        )
        e_mod = chat.register(
            lambda _s: 1.0,
            lambda _s: "mod",
            entry_id="mod_1",
            source="my_mod",
        )
        self.assertEqual(len(chat), 2)
        self.assertEqual(registry.unregister_source("config_talk"), 1)
        self.assertEqual(chat.entries, (e_mod,))
        self.assertFalse(chat.unregister(e_cfg))
        self.assertTrue(chat.unregister(e_mod))
        self.assertEqual(len(chat), 0)

    def test_gates_normalization_memoization_and_short_circuit(self) -> None:
        """门控去重排序、整数常权规范化、单次查询记忆化、短路与谓词回退均生效。"""
        reads: dict[str, int] = {}
        pcalls: dict[str, int] = {}

        class _Snap:
            def __init__(self, data: dict[str, object]) -> None:
                self._d = data

            def __getattr__(self, name: str) -> object:
                if name in self._d:
                    reads[name] = reads.get(name, 0) + 1
                    return self._d[name]
                raise AttributeError(name)

            def eval_predicate(self, name: str) -> bool:
                pcalls[name] = pcalls.get(name, 0) + 1
                return name == "ok"

        reg: DialogueRegistry[_Snap, str] = DialogueRegistry(
            predicate_eval=lambda s, n: s.eval_predicate(n)
        )
        p = reg.pool("talk")
        g_mix = [
            Pred("ok"),
            AttrEq("actor", "Amiya"),
            Pred("ok"),
            AttrContains("participants", 10),
            AttrContains("tag", "sub"),
        ]
        e1 = p.register(3, lambda _s: "hit", entry_id="e1", gates=g_mix)
        self.assertIsInstance(e1.weight, float)
        self.assertEqual(e1.weight, 3.0)
        self.assertEqual(
            e1.gates,
            (
                AttrEq("actor", "Amiya"),
                AttrContains("participants", 10),
                AttrContains("tag", "sub"),
                Pred("ok"),
            ),
        )
        g_am = (AttrEq("actor", "Amiya"),)
        p.register(0, lambda _s: "zero", entry_id="z", gates=g_am)
        p.register(-2, lambda _s: "neg", entry_id="n", gates=g_am)
        p.register(
            2.0,
            lambda _s: "short",
            entry_id="s1",
            gates=(AttrEq("actor", "Other"), Pred("never")),
        )
        p.register(
            2.0,
            lambda _s: "dup",
            entry_id="s2",
            gates=(AttrEq("actor", "Amiya"), AttrEq("mood", 5), Pred("ok")),
        )

        snap = _Snap(
            {
                "actor": "Amiya",
                "mood": 5,
                "participants": (10, 10),
                "tag": "xxsubyy",
            }
        )
        res = p.sample_match(snap, random.Random(1))
        self.assertIsNotNone(res)
        assert res is not None
        self.assertIn(res.text, {"hit", "dup"})
        self.assertEqual(reads.get("actor"), 1)
        self.assertEqual(reads.get("participants"), 1)
        self.assertEqual(pcalls, {"ok": 1})

        fb: DialoguePool[_Snap, str] = DialoguePool("fb")
        fb.register(1, lambda _s: "fb_ok", gates=(Pred("ok"),))
        self.assertEqual(fb.sample(snap, random.Random(2)), "fb_ok")

        bad: DialoguePool[_FakeSnapshot, str] = DialoguePool("no_eval")
        bad.register(1.0, lambda _s: "x", gates=(Pred("missing"),))
        with self.assertRaises(TypeError):
            bad.sample(_FakeSnapshot("A", 1), random.Random(3))

    def test_recursive_clustering_prunes_many_groups_sublinearly(self) -> None:
        """超过 16 组时递归聚类在多维属性与纯谓词池上均实现亚线性剪枝。"""
        pcalls: list[str] = []

        @dataclass(frozen=True, slots=True)
        class _Grid:
            actor: int
            mood: int
            participants: frozenset[int]
            preds: frozenset[str]

        def eval_p(snap: _Grid, name: str) -> bool:
            pcalls.append(name)
            return name in snap.preds

        pool: DialoguePool[_Grid, str] = DialoguePool(
            "big", predicate_eval=eval_p
        )
        for a in range(30):
            for m in range(6):
                for k in range(3):
                    tag = f"a{a}_m{m}_p{k}"
                    gs = (
                        AttrEq("actor", a),
                        AttrEq("mood", m),
                        Pred(f"p_{a}_{m}_{k}"),
                    )
                    pool.register(
                        1.0, lambda _s, t=tag: t, entry_id=tag, gates=gs
                    )
        for pid in range(25):
            gs = (AttrContains("participants", pid), Pred(f"part_ok_{pid}"))
            pool.register(
                2.0,
                lambda _s, i=pid: f"part_{i}",
                entry_id=f"part_{pid}",
                gates=gs,
            )

        miss = _Grid(999, 999, frozenset({999}), frozenset())
        self.assertIsNone(pool.sample(miss, random.Random(1)))
        self.assertEqual(pcalls, [])

        hit = _Grid(12, 4, frozenset({7}), frozenset({"p_12_4_2", "part_ok_7"}))
        out = {pool.sample(hit, random.Random(i)) for i in range(40)}
        self.assertEqual(out, {"a12_m4_p2", "part_7"})
        pcalls.clear()
        pool.sample(hit, random.Random(0))
        self.assertLessEqual(len(pcalls), 4)

        pgrid: DialoguePool[_Grid, str] = DialoguePool(
            "pred_grid", predicate_eval=eval_p
        )
        for r in range(20):
            for c in range(20):
                tag = f"r{r}_c{c}"
                gs = (Pred(f"row_{r}"), Pred(f"col_{c}"))
                pgrid.register(1.0, lambda _s, t=tag: t, entry_id=tag, gates=gs)
        pcalls.clear()
        gsnap = _Grid(0, 0, frozenset(), frozenset({"row_9", "col_13"}))
        self.assertEqual(pgrid.sample(gsnap, random.Random(5)), "r9_c13")
        self.assertLessEqual(len(pcalls), 45)

    def test_equal_weight_subgroup_merges_const_and_shared_fn(self) -> None:
        """同门控组内相同常权与同一权重函数对象合并为子组，共享函数仅调用一次。"""
        counts = {"shared": 0, "lam": 0, "render": 0}

        def shared_w(snap: _FakeSnapshot) -> float:
            counts["shared"] += 1
            return 4.0 if snap.mood > 0 else 0.0

        def make_lam() -> RenderFn[_FakeSnapshot, float]:
            def _w(_s: _FakeSnapshot) -> float:
                counts["lam"] += 1
                return 1.0

            return _w

        def make_r(tag: str) -> RenderFn[_FakeSnapshot, str]:
            def _r(_s: _FakeSnapshot) -> str:
                counts["render"] += 1
                return tag

            return _r

        pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("sg")
        g = (AttrEq("actor", "Amiya"),)
        for i in range(100):
            pool.register(2.5, make_r(f"c_{i}"), entry_id=f"c_{i:03d}", gates=g)
            pool.register(
                shared_w, make_r(f"s_{i}"), entry_id=f"s_{i:03d}", gates=g
            )
        for i in range(3):
            pool.register(
                make_lam(), make_r(f"d_{i}"), entry_id=f"d_{i}", gates=g
            )

        snap = _FakeSnapshot("Amiya", 1)
        for tiered in (False, True):
            counts["shared"] = counts["lam"] = counts["render"] = 0
            self.assertIsNotNone(
                pool.sample_match(snap, random.Random(17), tiered=tiered)
            )
            self.assertEqual(counts, {"shared": 1, "lam": 3, "render": 1})

    def test_whole_subgroup_accuracy_and_tiered_invariance(self) -> None:
        """整子组比例抽样概率准确，分层非重叠零拷贝与重叠合并均保持精确序不变性。"""
        prop: DialoguePool[_FakeSnapshot, str] = DialoguePool("prop")
        for i in range(90):
            prop.register(1.0, lambda _s, k=i: f"a_{k}", entry_id=f"a_{i:02d}")
        prop.register(10.0, lambda _s: "heavy", entry_id="heavy")
        snap = _FakeSnapshot("P", 1)
        hits = [prop.sample(snap, random.Random(i)) for i in range(500)]
        self.assertTrue(25 < hits.count("heavy") < 85)
        self.assertGreater(len(set(hits)), 40)

        pf: DialoguePool[_FakeSnapshot, str] = DialoguePool("no_f")
        pr: DialoguePool[_FakeSnapshot, str] = DialoguePool("no_r")
        gp = (AttrEq("actor", "P"),)
        items = [
            ("a_0", ()),
            ("a_1", ()),
            ("a_2", ()),
            ("b_0", gp),
            ("b_1", gp),
            ("b_2", gp),
        ]
        for eid, gs in items:
            pf.register(5.0, lambda _s, t=eid: t, entry_id=eid, gates=gs)
        for eid, gs in reversed(items):
            pr.register(5.0, lambda _s, t=eid: t, entry_id=eid, gates=gs)
        order = [eid for eid, _ in items]
        for seed in range(25):
            ref = random.Random(seed)
            ref.choices([5.0], weights=[5.0], k=1)
            exp = ref.choice(order)
            self.assertEqual(
                pf.sample(snap, random.Random(seed), tiered=True), exp
            )
            self.assertEqual(
                pr.sample(snap, random.Random(seed), tiered=True), exp
            )

        ov: DialoguePool[_FakeSnapshot, str] = DialoguePool("ov")
        ov.register(5.0, lambda _s: "a0", entry_id="a", gates=())
        ov.register(5.0, lambda _s: "b0", entry_id="b", gates=gp)
        ov.register(5.0, lambda _s: "c0", entry_id="c", gates=())
        ov.register(5.0, lambda _s: "a1", entry_id="a", gates=gp)
        ov_order = ["a0", "a1", "b0", "c0"]
        for seed in range(25):
            ref = random.Random(seed)
            ref.choices([5.0], weights=[5.0], k=1)
            self.assertEqual(
                ov.sample(snap, random.Random(seed), tiered=True),
                ref.choice(ov_order),
            )

    def test_mutation_invalidates_lazy_index(self) -> None:
        """索引在首次查询时惰性构建，任意变更方法均正确失效并重建。"""
        pool: DialoguePool[_FakeSnapshot, str] = DialoguePool("mut")
        ga = (AttrEq("actor", "A"),)
        gb = (AttrEq("actor", "B"),)
        e1 = pool.register(
            1.0, lambda _s: "v1", entry_id="e1", source="s1", gates=ga
        )
        self.assertIsNone(pool._index)
        sa, sb = _FakeSnapshot("A", 1), _FakeSnapshot("B", 1)
        self.assertEqual(pool.sample(sa, random.Random(1)), "v1")
        idx0 = pool._index
        self.assertIsNotNone(idx0)
        self.assertEqual(pool.sample(sa, random.Random(2)), "v1")
        self.assertIs(pool._index, idx0)

        e2 = pool.register(
            1.0, lambda _s: "v2", entry_id="e2", source="s2", gates=gb
        )
        self.assertIsNone(pool._index)
        self.assertEqual(pool.sample(sb, random.Random(1)), "v2")
        self.assertTrue(pool.unregister(e1))
        self.assertIsNone(pool._index)
        self.assertIsNone(pool.sample(sa, random.Random(1)))

        self.assertEqual(pool.unregister_source("s2"), 1)
        self.assertIsNone(pool._index)
        self.assertIsNone(pool.sample(sb, random.Random(1)))

        pool.register(1.0, lambda _s: "v3", entry_id="e3")
        self.assertEqual(pool.sample(sa, random.Random(1)), "v3")
        pool.clear()
        self.assertIsNone(pool._index)
        self.assertIsNone(pool.sample(sa, random.Random(1)))
        self.assertFalse(pool.unregister(e2))
