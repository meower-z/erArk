"""
对话注册表门控插件快速测试
==========================
验证 plugins.dialogue_registry 的纯 Python 零领域边界、O(1) 同房可见性强制短路、
多标签饱和度反重复与冷却步数、安全占位符渲染与 StoryPayload 输出、
无碰撞属性代理、AttrContains 对缺失属性的安全处理、core.reset_state 暂态重置、
核心插件模块存活过滤以及 Wave 2 双栈共载集成协作。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import core
from Script.Modules.plugins import PythonComponent, discover_plugins
from plugins import action_picker as ap
from plugins import action_state_deltas as asd
from plugins import character_location
from plugins import condition_filter
from plugins import dialogue_registry as dr
from plugins import event_priority_tier_registry as ept
from plugins import expr
from plugins import graph
from plugins import interaction_target as it
from plugins import narrative_stream_protocol as nsp
from plugins import npc_decision_registry as ndr
from plugins import player_context as pc
from plugins import sampling
from plugins import walking_movement as wm
from plugins.condition_filter import AttrContains, AttrEq, ConditionFilter
from plugins.expr import BoolExpr, FormulaExpr
from plugins.sampling import SamplingRng
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "dialogue_registry"
LOC_KEY = pc.LOCATION_KEY
PROTAG_KEY = pc.PROTAGONIST_KEY
FORBIDDEN_IMPORTS = (
    "Script.Design",
    "Script.Modules",
    "Script.Settle",
    "Script.System",
    "Script.UI",
    "ast",
    "random",
)


def _scene_state() -> core.GameState:
    """构造含主角与同房/异房两名 NPC 的基准快照。"""
    base = game(
        10,
        {"hero": 10, "near_npc": 10, "far_npc": 10},
        {
            "hero": {LOC_KEY: "bridge"},
            "near_npc": {LOC_KEY: "bridge", "mood": "calm", "bond": 20},
            "far_npc": {LOC_KEY: "dorm", "mood": "calm", "bond": 20},
        },
    )
    return core.with_value(base, None, PROTAG_KEY, "hero")


class DialogueRegistryTest(KernelTestCase):
    """覆盖 dialogue_registry 的可见性短路、多标签饱和度、安全代理、重置钩子与内核集成。"""

    def setUp(self) -> None:
        """初始化隔离的默认对话注册表配置。"""
        super().setUp()
        self._reset_defaults()

    def tearDown(self) -> None:
        """测试结束后重置默认对话注册表与饱和度状态。"""
        self._reset_defaults()
        super().tearDown()

    def _reset_defaults(self) -> None:
        dr.clear_entries()
        dr.reset_saturation()
        dr.set_saturation_policy(dr.SaturationPolicy())
        dr.set_stream(None)
        dr.set_rng_provider(None)
        dr.set_symbol_resolver(None)

    def test_manifest_and_ast_pure_python_zero_domain_boundary(self) -> None:
        """验证纯 Python 清单依赖、零领域/ast/random 导入且绝不使用 eval/exec。"""
        manifest = {m.id: m for m in discover_plugins()}[dr.PLUGIN_ID]
        self.assertIsNone(manifest.rust)
        self.assertEqual(
            manifest.python,
            PythonComponent(package="plugins.dialogue_registry", optional=None),
        )
        self.assertEqual(
            manifest.dependencies,
            (
                "player_context",
                "condition_filter",
                "sampling",
                "expr",
                "narrative_stream_protocol",
            ),
        )
        for py_file in sorted(PLUGIN_DIR.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in FORBIDDEN_IMPORTS:
                            self.assertFalse(
                                alias.name == bad
                                or alias.name.startswith(bad + ".")
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in FORBIDDEN_IMPORTS:
                        self.assertFalse(
                            mod == bad or mod.startswith(bad + ".")
                        )
                elif isinstance(node, ast.Call) and isinstance(
                    node.func, ast.Name
                ):
                    self.assertNotIn(node.func.id, ("eval", "exec"))

    def test_offscreen_visibility_short_circuits_before_filter_expr_and_stream(
        self,
    ) -> None:
        """验证异房 NPC 在评估任何条件、表达式、权重、饱和度与叙事流前即 O(1) 短路。"""
        reg = dr.DialogueRegistry()
        stream = nsp.NarrativeStream()
        reg.set_stream(stream)
        resolver_calls = 0
        weight_calls = 0

        def _resolver(g: core.GameState, who: str, sym: str) -> object:
            nonlocal resolver_calls
            resolver_calls += 1
            raise KeyError(sym)

        def _weight(_g: core.GameState, _who: str) -> float:
            nonlocal weight_calls
            weight_calls += 1
            return 5.0

        reg.set_symbol_resolver(_resolver)
        reg.register_entry(
            dr.DialogueEntry(
                entry_id="greet_calm",
                trigger="greet",
                text="{who} nods during {trigger}",
                conditions=(AttrEq("mood", "calm"),),
                condition_expr=BoolExpr.cmp(
                    "ge", FormulaExpr.callback("bond"), FormulaExpr.const(10)
                ),
                weight=_weight,
                tags=frozenset({"greeting", "calm"}),
            )
        )

        st = _scene_state()
        with mock.patch.object(
            ConditionFilter,
            "match",
            side_effect=AssertionError("异房 NPC 不得进入 ConditionFilter"),
        ):
            self.assertIsNone(reg.select_dialogue(st, "far_npc", "greet"))
            emitted = reg.emit_dialogue(st, "far_npc", "greet")
            self.assertTrue(emitted.skipped_invisible)
            self.assertIsNone(emitted.entry)
            self.assertIsNone(emitted.rendered_text)
            exp = reg.explain_dialogue(st, "far_npc", "greet")
            self.assertTrue(exp.skipped_invisible)
            self.assertEqual(exp.eligible, ())

        self.assertEqual(resolver_calls, 0)
        self.assertEqual(weight_calls, 0)
        self.assertEqual(stream.pending(), ())

        diag = reg.explain_dialogue(
            st, "far_npc", "greet", ignore_visibility=True
        )
        self.assertFalse(diag.skipped_invisible)
        self.assertIsNotNone(diag.chosen)
        self.assertEqual(diag.rendered_text, "far_npc nods during greet")
        self.assertEqual(stream.pending(), ())

    def test_multi_tag_saturation_cooldown_and_safe_template_rendering(
        self,
    ) -> None:
        """验证多标签反重复衰减、冷却步数、类型校验、安全占位符渲染与 StoryPayload 发送。"""
        reg = dr.DialogueRegistry(
            saturation_policy=dr.SaturationPolicy(
                entry_decay=0.5,
                tag_decay=0.5,
                recency_window=4,
                min_weight_floor=0.1,
            )
        )
        stream = nsp.NarrativeStream()
        reg.set_stream(stream)
        reg.register_entry(
            dr.DialogueEntry(
                entry_id="line_a",
                trigger="chat",
                text="{who} mentions {topic} ({trigger})",
                weight=10.0,
                tags=frozenset({"smalltalk", "warm"}),
                cooldown_steps=1,
            )
        )
        reg.register_entry(
            dr.DialogueEntry(
                entry_id="line_b",
                trigger="chat",
                text=lambda _g, who, ctx: f"{who} smiles about {ctx['topic']}",
                weight=10.0,
                tags=frozenset({"smalltalk"}),
            )
        )
        reg.register_entry(
            dr.DialogueEntry(
                entry_id="line_c",
                trigger="chat",
                text="{who} checks the clock at {clock}",
                weight=FormulaExpr.div(
                    FormulaExpr.callback("bond"), FormulaExpr.const(2)
                ),
                tags=frozenset({"work"}),
            )
        )

        st = _scene_state()
        ctx = {"topic": "tea"}
        exp0 = reg.explain_dialogue(st, "near_npc", "chat", context=ctx)
        self.assertEqual(
            dict(exp0.weights), {"line_a": 10.0, "line_b": 10.0, "line_c": 10.0}
        )

        first = reg.emit_dialogue(
            st, "near_npc", "chat", context=ctx, rng=SamplingRng(1)
        )
        assert first.entry is not None
        first_id = first.entry.entry_id
        batch = stream.flush()
        self.assertEqual(len(batch.payloads), 1)
        payload = batch.payloads[0]
        assert isinstance(payload, nsp.StoryPayload)
        self.assertEqual(payload.speaker, "near_npc")
        self.assertEqual(payload.text, first.rendered_text)
        self.assertEqual(payload.tags, tuple(sorted(first.entry.tags)))

        after_first = dict(
            reg.explain_dialogue(st, "near_npc", "chat", context=ctx).weights
        )
        if first_id == "line_a":
            self.assertEqual(after_first["line_a"], 0.0)
            self.assertAlmostEqual(after_first["line_b"], 5.0)
            self.assertAlmostEqual(after_first["line_c"], 10.0)
        elif first_id == "line_b":
            self.assertAlmostEqual(after_first["line_a"], 5.0)
            self.assertAlmostEqual(after_first["line_b"], 2.5)
            self.assertAlmostEqual(after_first["line_c"], 10.0)
        else:
            self.assertAlmostEqual(after_first["line_c"], 2.5)
            self.assertAlmostEqual(after_first["line_a"], 10.0)

        reg.reset_saturation()
        self.assertEqual(
            dict(
                reg.explain_dialogue(
                    st, "near_npc", "chat", context=ctx
                ).weights
            ),
            {"line_a": 10.0, "line_b": 10.0, "line_c": 10.0},
        )

        for unsafe in ("{who.__class__}", "{who[0]}", "{0}", "{who:{spec}}"):
            with self.assertRaises(ValueError):
                dr.render_template(unsafe, {"who": "near_npc", "spec": "s"})

        bad_cond: Any = "bond > 0"
        with self.assertRaises(TypeError):
            dr.DialogueEntry(
                entry_id="bad_c",
                trigger="chat",
                text="hi",
                condition_expr=bad_cond,
            )
        bad_weight: Any = "bond / 2"
        with self.assertRaises(TypeError):
            dr.DialogueEntry(
                entry_id="bad_w", trigger="chat", text="hi", weight=bad_weight
            )

    def test_collision_free_proxy_and_safe_attr_contains(self) -> None:
        """验证 resolve/_cache/_context 等保留名无碰撞，且缺失属性上 AttrContains 零异常。"""
        reg = dr.DialogueRegistry()
        reg.register_entry(
            dr.DialogueEntry(
                entry_id="proxy_ok",
                trigger="check",
                text="{who} proxy ok",
                conditions=(AttrEq("resolve", "ok"), AttrEq("_cache", "c1")),
                condition_expr=BoolExpr.and_(
                    BoolExpr.attr_eq("resolve", "ok"),
                    BoolExpr.attr_eq("_context", "ctx_v"),
                    BoolExpr.attr_eq("_trigger", "trig_v"),
                ),
                weight=FormulaExpr.attr("eval_formula"),
            )
        )
        base = game(
            2,
            {"hero": 2, "npc": 2},
            {
                "hero": {LOC_KEY: "bridge"},
                "npc": {
                    LOC_KEY: "bridge",
                    "resolve": "ok",
                    "_cache": "c1",
                    "_context": "ctx_v",
                    "_trigger": "trig_v",
                    "eval_formula": 4,
                },
            },
        )
        st_proxy = core.with_value(base, None, PROTAG_KEY, "hero")
        exp = reg.explain_dialogue(st_proxy, "npc", "check")
        self.assertEqual([e.entry_id for e in exp.eligible], ["proxy_ok"])
        self.assertEqual(exp.weights, (("proxy_ok", 4.0),))

        reg_c = dr.DialogueRegistry()
        reg_c.register_entry(
            dr.DialogueEntry(
                entry_id="cond_contains",
                trigger="greet",
                text="{who} calm cond",
                conditions=(AttrContains("traits", "calm"),),
                weight=5.0,
            )
        )
        reg_c.register_entry(
            dr.DialogueEntry(
                entry_id="expr_contains",
                trigger="greet",
                text="{who} calm expr",
                condition_expr=BoolExpr.and_(
                    BoolExpr.attr_eq("mood", "ok"),
                    BoolExpr.attr_contains("traits", "calm"),
                ),
                weight=5.0,
            )
        )
        reg_c.register_entry(
            dr.DialogueEntry(
                entry_id="fallback_line",
                trigger="greet",
                text="{who} fallback",
                weight=1.0,
            )
        )
        st_missing = core.with_value(
            game(
                3,
                {"hero": 3, "npc_ok": 3, "npc_bad": 3, "npc_calm": 3},
                {
                    "hero": {LOC_KEY: "bridge"},
                    "npc_ok": {LOC_KEY: "bridge", "mood": "ok"},
                    "npc_bad": {LOC_KEY: "bridge", "mood": "bad"},
                    "npc_calm": {
                        LOC_KEY: "bridge",
                        "mood": "ok",
                        "traits": ("calm",),
                    },
                },
            ),
            None,
            PROTAG_KEY,
            "hero",
        )
        for who in ("npc_ok", "npc_bad"):
            sel = reg_c.select_dialogue(st_missing, who, "greet")
            assert sel is not None and sel.entry is not None
            self.assertEqual(sel.entry.entry_id, "fallback_line")
        exp_calm = reg_c.explain_dialogue(st_missing, "npc_calm", "greet")
        self.assertEqual(
            [e.entry_id for e in exp_calm.eligible],
            ["cond_contains", "expr_contains", "fallback_line"],
        )

    def test_core_reset_state_clears_saturation_and_replays_identically(
        self,
    ) -> None:
        """验证不卸载插件时调用 core.reset_state 自动清空饱和度、冷却与发射步数并确定性复现。"""
        mod = Toy()
        for idx in range(3):
            dr.register_entry(
                dr.DialogueEntry(
                    entry_id=f"line_{idx}",
                    trigger="chat",
                    text=f"{{who}} line {idx}",
                    weight=5.0,
                    tags=frozenset({"chat"}),
                    cooldown_steps=2,
                    module=mod.module.__name__,
                )
            )
        stream = nsp.NarrativeStream()
        dr.set_stream(stream)
        core.load((character_location, pc, dr, mod.module))
        snap = _scene_state()
        core.reset_state(snap)

        first = dr.emit_dialogue(core.state(), "near_npc", "chat")
        second = dr.emit_dialogue(core.state(), "near_npc", "chat")
        assert first.entry is not None and second.entry is not None
        self.assertNotEqual(first.entry.entry_id, second.entry.entry_id)
        weights_dirty = dict(
            dr.explain_dialogue(core.state(), "near_npc", "chat").weights
        )
        self.assertEqual(weights_dirty[first.entry.entry_id], 0.0)
        self.assertEqual(weights_dirty[second.entry.entry_id], 0.0)

        core.reset_state(snap)
        weights_clean = dict(
            dr.explain_dialogue(core.state(), "near_npc", "chat").weights
        )
        self.assertEqual(
            weights_clean, {"line_0": 5.0, "line_1": 5.0, "line_2": 5.0}
        )
        replay = dr.emit_dialogue(core.state(), "near_npc", "chat")
        assert replay.entry is not None
        self.assertEqual(replay.entry.entry_id, first.entry.entry_id)
        self.assertEqual(replay.rendered_text, first.rendered_text)

    def test_kernel_module_liveness_override_and_unload_resets_saturation(
        self,
    ) -> None:
        """验证内核模块存活过滤、后载入同 ID 覆盖及卸载时自动清理暂态饱和度。"""
        mod_a, mod_b, mod_off = Toy(), Toy(), Toy()
        dr.register_entry(
            dr.DialogueEntry(
                entry_id="greet",
                trigger="greet",
                text="{who} says A",
                tags=frozenset({"greet"}),
                module=mod_a.module.__name__,
            )
        )
        dr.register_entry(
            dr.DialogueEntry(
                entry_id="greet",
                trigger="greet",
                text="{who} says B",
                tags=frozenset({"greet"}),
                module=mod_b.module.__name__,
            )
        )
        dr.register_entry(
            dr.DialogueEntry(
                entry_id="ghost_line",
                trigger="greet",
                text="ghost",
                module=mod_off.module.__name__,
            )
        )

        stream = nsp.NarrativeStream()
        dr.set_stream(stream)
        core.load((character_location, pc, dr, mod_a.module, mod_b.module))
        core.reset_state(_scene_state())

        active = dr.active_entries("greet")
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].module, mod_b.module.__name__)
        emitted = dr.emit_dialogue(core.state(), "near_npc", "greet")
        self.assertEqual(emitted.rendered_text, "near_npc says B")
        self.assertAlmostEqual(
            dict(
                dr.explain_dialogue(core.state(), "near_npc", "greet").weights
            )["greet"],
            0.375,
        )

        core.unload()
        core.load((character_location, pc, dr, mod_a.module))
        core.reset_state(_scene_state())
        self.assertEqual(
            dict(
                dr.explain_dialogue(core.state(), "near_npc", "greet").weights
            )["greet"],
            1.0,
        )
        sel = dr.select_dialogue(core.state(), "near_npc", "greet")
        assert sel is not None
        self.assertEqual(sel.rendered_text, "near_npc says A")


class Wave2CoLoadIntegrationTest(KernelTestCase):
    """验证 Wave 2 行动决策栈与玩家感知叙事栈分别共载零冲突及端到端协作。"""

    def setUp(self) -> None:
        """初始化隔离的跨插件运行时配置。"""
        super().setUp()
        self._reset_all()

    def tearDown(self) -> None:
        """清理所有外环插件注册表与运行时回调。"""
        self._reset_all()
        super().tearDown()

    def _reset_all(self) -> None:
        wm.clear_map_graph()
        ndr.clear_candidates()
        ndr.set_rng_provider(None)
        ndr.set_symbol_resolver(None)
        dr.clear_entries()
        dr.reset_saturation()
        dr.set_saturation_policy(dr.SaturationPolicy())
        dr.set_stream(None)
        dr.set_rng_provider(None)
        dr.set_symbol_resolver(None)
        asd.clear_whitelist()
        asd.set_visibility_predicate(None)
        asd.set_summary_stream(None)
        asd.set_summary_enabled(True)
        asd.set_summary_title("")

    def test_decision_stack_co_load_and_stage_preemption(self) -> None:
        """验证 action_picker 决策栈共载零 HookSealed 冲突及四阶段抢占顺序。"""
        wiring = Toy()
        wm.set_map_graph(
            {
                "bridge": {"hall": 2},
                "hall": {"bridge": 2, "dorm": 2},
                "dorm": {"hall": 2},
            }
        )

        @wiring.action("NpcWork")
        def npc_work(_act: core.Action) -> core.Effects:
            return ()

        @ap.register_partner_hold
        @wiring.own
        def partner_hold(g: core.GameState, who: str) -> core.Action | None:
            return it.hold_action_for(g, who)

        @ap.register_continuation
        @wiring.own
        def walk_cont(g: core.GameState, who: str) -> core.Action | None:
            return wm.continuation_action(g, who)

        @wiring.own
        def build_work(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, npc_work.name, None, g.clock, 2)

        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="work",
                build_action=build_work,
                conditions=(AttrEq("ready", True),),
                weight=10.0,
            )
        )

        core.load(
            (
                character_location,
                graph,
                condition_filter,
                sampling,
                expr,
                it,
                wm,
                ap,
                ndr,
                wiring.module,
            )
        )
        core.reset_state(
            game(
                0,
                {
                    "holder": 10,
                    "held_walker": 0,
                    "walker": 0,
                    "worker": 0,
                    "idler": 0,
                },
                {
                    "holder": {LOC_KEY: "bridge"},
                    "held_walker": {
                        LOC_KEY: "bridge",
                        wm.DESTINATION_KEY: "dorm",
                        it.HELD_BY_KEY: ("holder",),
                        "ready": True,
                    },
                    "walker": {
                        LOC_KEY: "bridge",
                        wm.DESTINATION_KEY: "dorm",
                        "ready": True,
                    },
                    "worker": {LOC_KEY: "bridge", "ready": True},
                    "idler": {LOC_KEY: "bridge", "ready": False},
                },
            )
        )
        st0 = core.state()
        self.assertEqual(
            ap.explain_pick(st0, "held_walker").stage, ap.PARTNER_HOLD
        )
        self.assertEqual(
            ap.explain_pick(st0, "walker").stage, ap.ONGOING_CONTINUATION
        )
        self.assertEqual(ap.explain_pick(st0, "worker").stage, ap.NPC_CHOICE)
        self.assertEqual(ap.explain_pick(st0, "idler").stage, ap.FALLBACK)

        for _ in range(10):
            if all(
                c.action.start + c.action.duration > 0
                for c in core.state().characters.values()
            ):
                break
            core.step()
        st1 = core.state()
        self.assertEqual(
            st1.characters["held_walker"].action.action_id, it.HOLD_ACTION_ID
        )
        self.assertEqual(
            st1.characters["walker"].action.action_id, wm.WALK_ACTION_ID
        )
        self.assertEqual(
            st1.characters["worker"].action.action_id, npc_work.name
        )
        self.assertEqual(
            st1.characters["idler"].action.action_id, core.idle.name
        )

    def test_narrative_visibility_stack_co_load_and_delta_filtering(
        self,
    ) -> None:
        """验证 player_context + dialogue_registry + nsp + action_state_deltas 零侵入共载与同房过滤。"""
        wiring = Toy()
        stream = nsp.NarrativeStream()
        dr.set_stream(stream)
        asd.set_summary_stream(stream)
        asd.register_char_attribute("hp", label="体力")
        asd.set_visibility_predicate(
            lambda s, target: True if target is None else pc.can_see(s, target)
        )

        @wiring.action("HeroTurn")
        def hero_turn(_act: core.Action) -> core.Effects:
            return (
                core.StateChange("near_npc", "hp", 100, 92),
                core.StateChange("far_npc", "hp", 100, 80),
            )

        @wiring.input_hook(pc.request_player_action)
        def on_player_input(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(hero_turn, who, 3))

        dr.register_entry(
            dr.DialogueEntry(
                entry_id="room_hi",
                trigger="greet",
                text="{who} waves on {trigger}",
                conditions=(AttrEq("mood", "calm"),),
                condition_expr=BoolExpr.cmp(
                    "ge", FormulaExpr.callback("hp"), FormulaExpr.const(50)
                ),
                tags=frozenset({"greet"}),
                module=wiring.module.__name__,
            )
        )

        core.load(
            (
                character_location,
                condition_filter,
                sampling,
                expr,
                nsp,
                ept,
                pc,
                asd,
                dr,
                wiring.module,
            )
        )
        base = game(
            0,
            {"hero": 0, "near_npc": 10, "far_npc": 10},
            {
                "hero": {LOC_KEY: "bridge"},
                "near_npc": {LOC_KEY: "bridge", "hp": 100, "mood": "calm"},
                "far_npc": {LOC_KEY: "dorm", "hp": 100, "mood": "calm"},
            },
        )
        core.reset_state(core.with_value(base, None, PROTAG_KEY, "hero"))
        for _ in range(10):
            cur = core.state()
            if cur.characters[
                "hero"
            ].action.action_id == hero_turn.name and not asd.has_open_window(
                cur
            ):
                break
            core.step()

        st_after = core.state()
        near_sel = dr.emit_dialogue(st_after, "near_npc", "greet")
        self.assertFalse(near_sel.skipped_invisible)
        self.assertEqual(near_sel.rendered_text, "near_npc waves on greet")

        with mock.patch.object(
            ConditionFilter,
            "match",
            side_effect=AssertionError("异房 NPC 不得进入 ConditionFilter"),
        ):
            far_sel = dr.emit_dialogue(st_after, "far_npc", "greet")
        self.assertTrue(far_sel.skipped_invisible)
        self.assertIsNone(far_sel.entry)

        payloads = stream.flush().payloads
        summaries = [
            p for p in payloads if isinstance(p, nsp.DeltaSummaryPayload)
        ]
        stories = [p for p in payloads if isinstance(p, nsp.StoryPayload)]
        self.assertEqual(len(summaries), 1)
        self.assertEqual(
            [(e.target, e.attribute, e.after) for e in summaries[0].entries],
            [("near_npc", "hp", 92)],
        )
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].speaker, "near_npc")
        self.assertEqual(stories[0].text, "near_npc waves on greet")
