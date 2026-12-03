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
    DialoguePool,
    DialogueRegistry,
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
