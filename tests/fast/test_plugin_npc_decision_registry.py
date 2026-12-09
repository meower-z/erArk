"""
NPC 决策注册表门控插件快速测试
==============================
验证 plugins.npc_decision_registry 的零领域硬编码与纯 Python 边界、ConditionFilter 粗筛、
直接复用 plugins.expr 类型化表达式、无碰撞属性代理、AttrContains 对缺失属性的安全处理、
只读 preview/explain 不推进共享 rng_provider，以及核心加载顺序与 action_picker 自动联动。
"""

from __future__ import annotations

import ast
from fractions import Fraction
from pathlib import Path
from typing import Any

from Script.Kernel import core
from Script.Modules.plugins import PythonComponent, discover_plugins
from plugins import action_picker as ap
from plugins import npc_decision_registry as ndr
from plugins.condition_filter import AttrContains, AttrEq, Pred
from plugins.expr import BoolExpr, FormulaExpr
from plugins.sampling import SamplingRng
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "npc_decision_registry"
FORBIDDEN_IMPORTS = (
    "Script.Design",
    "Script.Modules",
    "Script.Settle",
    "Script.System",
    "Script.UI",
    "ast",
    "random",
)


def _noop_action(toy: Toy, suffix: str) -> core.Start:
    """在玩具插件上登记一个无副作用测试行动。"""

    @toy.action(suffix)
    def _act(_action: core.Action) -> core.Effects:
        return ()

    return _act


class NpcDecisionRegistryTest(KernelTestCase):
    """覆盖 npc_decision_registry 的独立决策、类型化表达式、安全代理与内核集成。"""

    def setUp(self) -> None:
        """初始化隔离的默认注册表配置与候选池。"""
        super().setUp()
        self._reset_defaults()

    def tearDown(self) -> None:
        """测试结束后清理默认注册表状态，防止跨用例污染。"""
        self._reset_defaults()
        super().tearDown()

    def _reset_defaults(self) -> None:
        ndr.clear_candidates()
        ndr.set_rng_provider(None)
        ndr.set_symbol_resolver(None)

    def test_manifest_and_ast_pure_python_zero_domain_boundary(self) -> None:
        """验证纯 Python 清单依赖、零领域/ast/random 导入且绝不使用 eval/exec。"""
        manifest = {m.id: m for m in discover_plugins()}[ndr.PLUGIN_ID]
        self.assertIsNone(manifest.rust)
        self.assertEqual(
            manifest.python,
            PythonComponent(
                package="plugins.npc_decision_registry", optional=None
            ),
        )
        self.assertEqual(
            manifest.dependencies,
            ("action_picker", "condition_filter", "sampling", "expr"),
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

    def test_standalone_condition_filter_typed_expr_weights_and_rng(
        self,
    ) -> None:
        """验证独立注册表的 ConditionFilter 预筛、类型化 BoolExpr/FormulaExpr 与确定性采样。"""
        reg = ndr.NpcDecisionRegistry()
        rest_weight = FormulaExpr.mul(
            FormulaExpr.clamp(
                FormulaExpr.sub(
                    FormulaExpr.const(100), FormulaExpr.callback("energy")
                ),
                FormulaExpr.const(0),
                FormulaExpr.const(80),
            ),
            FormulaExpr.const(Fraction(1, 2)),
        )
        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="rest",
                action_id="act.rest",
                conditions=(
                    AttrEq("zone", "lounge"),
                    AttrContains("traits", "calm"),
                ),
                condition_expr=BoolExpr.and_(
                    BoolExpr.cmp(
                        "le",
                        FormulaExpr.callback("energy"),
                        FormulaExpr.const(40),
                    ),
                    BoolExpr.callback("is_idle"),
                ),
                weight=rest_weight,
                tags=frozenset({"recovery"}),
            )
        )

        def _energy_weight(g: core.GameState, who: str) -> float:
            raw = g.characters[who].data.get("energy")
            return float(raw) if isinstance(raw, (int, float)) else 0.0

        def _resolve_idle(g: core.GameState, who: str, sym: str) -> object:
            if sym == "is_idle":
                raw = g.characters[who].data.get("energy")
                return isinstance(raw, (int, float)) and raw > 0
            raise KeyError(sym)

        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="train",
                action_id="act.train",
                conditions=(Pred("is_idle"),),
                condition_expr=BoolExpr.cmp(
                    "ge", FormulaExpr.callback("energy"), FormulaExpr.const(50)
                ),
                weight=_energy_weight,
                tags=frozenset({"active"}),
            )
        )
        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="snack",
                action_id="act.snack",
                condition_expr=BoolExpr.and_(
                    BoolExpr.attr_in("mood", ("hungry", "tired")),
                    BoolExpr.attr_contains("traits", "calm"),
                ),
                weight=FormulaExpr.const(Fraction(5, 2)),
            )
        )
        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="never",
                action_id="act.never",
                condition_expr=BoolExpr.const(False),
                weight=10.0,
            )
        )
        reg.set_symbol_resolver(_resolve_idle)

        st = game(
            12,
            {"npc_a": 12},
            {
                "npc_a": {
                    "zone": "lounge",
                    "traits": ("calm", "steady"),
                    "energy": 20,
                    "mood": "tired",
                }
            },
        )
        exp1 = reg.explain_decision(st, "npc_a")
        self.assertEqual(
            [c.candidate_id for c in exp1.eligible], ["rest", "snack"]
        )
        self.assertEqual(exp1.weights, (("rest", 40.0), ("snack", 2.5)))
        self.assertIsNotNone(exp1.chosen)
        self.assertEqual(exp1.seed, ndr.derive_seed(12, "npc_a"))
        self.assertEqual(reg.decide(st, "npc_a"), exp1.action)

        explicit_rng = SamplingRng(2026)
        before_state = explicit_rng.state
        exp_pure = reg.explain_decision(st, "npc_a", rng=explicit_rng)
        self.assertEqual(explicit_rng.state, before_state)
        self.assertIsNone(exp_pure.seed)
        chosen_act = reg.decide(st, "npc_a", rng=explicit_rng)
        self.assertEqual(chosen_act, exp_pure.action)
        self.assertNotEqual(explicit_rng.state, before_state)

        self.assertTrue(reg.unregister_candidate("snack"))
        self.assertFalse(reg.unregister_candidate("snack"))
        self.assertEqual(
            [
                c.candidate_id
                for c in reg.explain_decision(st, "npc_a").eligible
            ],
            ["rest"],
        )

    def test_collision_free_proxy_and_safe_attr_contains(self) -> None:
        """验证 resolve/_cache 等保留名无代理碰撞，且缺失或 None 属性上的 AttrContains 零异常。"""
        reg = ndr.NpcDecisionRegistry()
        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="proxy_names",
                action_id="act.proxy",
                conditions=(AttrEq("resolve", "ok"), AttrEq("_cache", "v1")),
                condition_expr=BoolExpr.and_(
                    BoolExpr.attr_eq("resolve", "ok"),
                    BoolExpr.attr_eq("eval_predicate", "yes"),
                    BoolExpr.attr_eq("_game", "g1"),
                    BoolExpr.attr_eq("_who", "w1"),
                ),
                weight=FormulaExpr.attr("eval_formula"),
            )
        )
        st_proxy = game(
            3,
            {"npc": 3},
            {
                "npc": {
                    "resolve": "ok",
                    "_cache": "v1",
                    "eval_predicate": "yes",
                    "eval_formula": 7,
                    "_game": "g1",
                    "_who": "w1",
                }
            },
        )
        exp_proxy = reg.explain_decision(st_proxy, "npc")
        self.assertEqual(
            [c.candidate_id for c in exp_proxy.eligible], ["proxy_names"]
        )
        self.assertEqual(exp_proxy.weights, (("proxy_names", 7.0),))

        reg_contains = ndr.NpcDecisionRegistry()
        reg_contains.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="cond_contains",
                action_id="act.cond_contains",
                conditions=(AttrContains("traits", "calm"),),
                weight=5.0,
            )
        )
        reg_contains.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="expr_contains",
                action_id="act.expr_contains",
                condition_expr=BoolExpr.and_(
                    BoolExpr.attr_eq("mood", "ok"),
                    BoolExpr.attr_contains("traits", "calm"),
                ),
                weight=5.0,
            )
        )
        reg_contains.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="fallback_idle",
                action_id="act.fallback",
                weight=1.0,
            )
        )
        st_no_traits = game(
            4,
            {"npc_ok": 4, "npc_bad": 4, "npc_int": 4, "npc_calm": 4},
            {
                "npc_ok": {"mood": "ok"},
                "npc_bad": {"mood": "bad"},
                "npc_int": {"mood": "ok", "traits": 123},
                "npc_calm": {"mood": "ok", "traits": ("calm",)},
            },
        )
        for who in ("npc_ok", "npc_bad", "npc_int"):
            exp = reg_contains.explain_decision(st_no_traits, who)
            self.assertEqual(
                [c.candidate_id for c in exp.eligible], ["fallback_idle"]
            )
            act = reg_contains.decide(st_no_traits, who)
            assert act is not None
            self.assertEqual(act.action_id, "act.fallback")

        exp_calm = reg_contains.explain_decision(st_no_traits, "npc_calm")
        self.assertEqual(
            [c.candidate_id for c in exp_calm.eligible],
            ["cond_contains", "expr_contains", "fallback_idle"],
        )

    def test_dynamic_negative_weight_clamped_and_validation_errors(
        self,
    ) -> None:
        """验证负动态权重钳零，并拒绝字符串表达式、非法候选与错归属行动。"""
        reg = ndr.NpcDecisionRegistry()
        reg.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="neg_dyn",
                action_id="act.neg",
                weight=FormulaExpr.sub(
                    FormulaExpr.callback("score"), FormulaExpr.const(10)
                ),
            )
        )
        st = game(5, {"npc": 5}, {"npc": {"score": 3}})
        exp = reg.explain_decision(st, "npc")
        self.assertEqual(exp.weights, (("neg_dyn", 0.0),))
        self.assertIsNone(exp.chosen)
        self.assertIsNone(exp.action)

        with self.assertRaises(ValueError):
            ndr.DecisionCandidate(candidate_id="empty")
        with self.assertRaises(ValueError):
            ndr.DecisionCandidate(
                candidate_id="bad_w", action_id="a", weight=-1.0
            )
        with self.assertRaises(ValueError):
            ndr.DecisionCandidate(
                candidate_id="nan_w", action_id="a", weight=float("nan")
            )
        bad_expr: Any = "energy > 0"
        with self.assertRaises(TypeError):
            ndr.DecisionCandidate(
                candidate_id="str_cond",
                action_id="a",
                condition_expr=bad_expr,
            )
        bad_weight: Any = "energy + 1"
        with self.assertRaises(TypeError):
            ndr.DecisionCandidate(
                candidate_id="str_weight",
                action_id="a",
                weight=bad_weight,
            )

        reg_bad = ndr.NpcDecisionRegistry()
        reg_bad.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="wrong_who",
                build_action=lambda g, _who: core.Action(
                    "other", "act.x", None, g.clock, 1
                ),
            )
        )
        with self.assertRaises(ValueError):
            reg_bad.decide(st, "npc")

        reg_none = ndr.NpcDecisionRegistry()
        reg_none.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="declined",
                build_action=lambda _g, _who: None,
            )
        )
        self.assertIsNone(reg_none.decide(st, "npc"))

    def test_preview_and_explain_pick_never_mutate_shared_rng_provider(
        self,
    ) -> None:
        """验证配置共享 rng_provider 时，action_picker 只读预览与解释绝不推进其随机流状态。"""
        toy = Toy()
        act_a = _noop_action(toy, "ChoiceA")
        act_b = _noop_action(toy, "ChoiceB")

        @toy.own
        def build_a(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_a.name, None, g.clock, 2)

        @toy.own
        def build_b(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_b.name, None, g.clock, 2)

        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="opt_a", build_action=build_a, weight=1.0
            )
        )
        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="opt_b", build_action=build_b, weight=1.0
            )
        )

        shared_rng = SamplingRng(1337)
        ndr.set_rng_provider(lambda _g, _who: shared_rng)

        core.load((ap, ndr, toy.module))
        core.reset_state(game(0, {"npc": 0}))
        st0 = core.state()
        state_before = shared_rng.state

        previewed = ap.preview_pick(st0, "npc")
        self.assertEqual(shared_rng.state, state_before)
        explained = ap.explain_pick(st0, "npc")
        self.assertEqual(shared_rng.state, state_before)
        self.assertEqual(explained.action, previewed)

        core.step()
        self.assertEqual(shared_rng.state, state_before)
        self.assertEqual(
            core.state().characters["npc"].action.action_id,
            previewed.action_id,
        )

        direct_pick = ndr.decide(st0, "npc")
        self.assertEqual(direct_pick, previewed)
        self.assertNotEqual(shared_rng.state, state_before)

    def test_kernel_module_liveness_load_order_override_and_action_picker_wiring(
        self,
    ) -> None:
        """验证内核模块存活过滤、后载入同 ID 覆盖与 action_picker.npc_choice 自动联动。"""
        mod_a, mod_b, mod_off = Toy(), Toy(), Toy()
        act_a = _noop_action(mod_a, "PatrolA")
        act_b = _noop_action(mod_b, "PatrolB")
        act_off = _noop_action(mod_off, "Ghost")
        act_pc = _noop_action(mod_a, "PlayerAct")

        @mod_a.own
        def build_a(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_a.name, None, g.clock, 2)

        @mod_b.own
        def build_b(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_b.name, None, g.clock, 3)

        @mod_off.own
        def build_off(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_off.name, None, g.clock, 1)

        @ap.set_protagonist_predicate
        @mod_a.own
        def is_pc(_g: core.GameState, who: str) -> bool:
            return who == "hero"

        @ap.register_player_choice
        @mod_a.own
        def pc_choice(g: core.GameState, who: str) -> core.Action:
            return core.Action(who, act_pc.name, None, g.clock, 4)

        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="patrol", build_action=build_a, weight=1.0
            )
        )
        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="patrol", build_action=build_b, weight=1.0
            )
        )
        ndr.register_candidate(
            ndr.DecisionCandidate(
                candidate_id="off_cand", build_action=build_off, weight=100.0
            )
        )

        init = game(0, {"hero": 0, "npc": 0})
        core.load((ap, ndr, mod_a.module, mod_b.module))
        core.reset_state(init)
        self.assertEqual(
            [c.candidate_id for c in ndr.active_candidates()], ["patrol"]
        )
        self.assertEqual(
            ndr.active_candidates()[0].module, mod_b.module.__name__
        )

        core.step()
        core.step()
        self.assertEqual(
            core.state().characters["hero"].action.action_id, act_pc.name
        )
        self.assertEqual(
            core.state().characters["npc"].action.action_id, act_b.name
        )

        core.load((ap, ndr, mod_b.module, mod_a.module))
        core.reset_state(game(0, {"npc": 0}))
        core.step()
        self.assertEqual(
            core.state().characters["npc"].action.action_id, act_a.name
        )

        core.load((ap, mod_a.module))
        core.reset_state(game(0, {"npc": 0}))
        core.step()
        self.assertEqual(
            core.state().characters["npc"].action.action_id, core.idle.name
        )
