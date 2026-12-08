"""
行动状态变动插件（plugins.action_state_deltas）核心集成与架构边界测试
====================================================================
验证零领域/UI 耦合与懒导入不冻结 DEFAULT_TABLE、白名单与自排斥契约、空行动与钳位零写、
多主体无损差量与严格类型判等、preview 预演隔离、事件链合并/回退/清理冲刷与读追踪，
以及马尔可夫快照 reset_state 中途续跑。
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from fractions import Fraction
from importlib.util import resolve_name
from pathlib import Path
from typing import Any

from Script.Kernel import core
from Script.Kernel.read_views import UNTRACKED
from Script.Modules.plugins import discover_plugins
from Script.Modules.save_load import kernel_state
from plugins import action_state_deltas as asd
from plugins import event_priority_tiers as ept
from plugins import narrative_stream_protocol as nsp
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "action_state_deltas"
FORBIDDEN = tuple(
    f"Script.{s}" for s in ("Modules", "Design", "Settle", "System", "UI")
)
LAZY_ONLY = (
    "plugins.event_priority_tiers",
    "plugins.narrative_stream_protocol",
)
SC = core.StateChange
DP = asd.DeltaPair


def _scan_imports(path: Path, *, top_only: bool = False) -> list[str]:
    """解析源码文件的全部导入或仅顶层导入模块名。"""
    rel = path.relative_to(ROOT)
    pkg = ".".join(rel.with_suffix("").parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
    nodes = tree.body if top_only else list(ast.walk(tree))
    out: list[str] = []
    for n in nodes:
        if isinstance(n, ast.Import):
            out.extend(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            base = resolve_name("." * n.level + (n.module or ""), pkg)
            out.append(base)
            if not top_only:
                out.extend(f"{base}.{a.name}" for a in n.names)
    return out


def _attach_picker(toy: Toy, actor: str = "alice") -> list[core.Action]:
    """在玩具插件上挂接单角色行动队列选路钩子并返回队列列表。"""
    q: list[core.Action] = []

    @toy.input_hook(core.pick_next_action)
    def _pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
        return core.Intercept(q.pop(0)) if who == actor and q else (who,)

    return q


def _step_until(pred: Callable[[core.GameState], bool], lim: int = 40) -> None:
    """推进内核步进直至状态满足条件或达到步数上限。"""
    for _ in range(lim):
        if pred(core.state()):
            return
        core.step()
    raise AssertionError("condition not reached within step limit")


class ActionStateDeltasCoreTest(KernelTestCase):
    """覆盖 action_state_deltas 架构边界、白名单、预演、事件链合并与马尔可夫续跑。"""

    def setUp(self) -> None:
        """初始化隔离的测试白名单、可见性与叙事流配置。"""
        super().setUp()
        self._reset_cfg()

    def tearDown(self) -> None:
        """测试结束后清理插件白名单与运行时配置，确保跨用例隔离。"""
        self._reset_cfg()
        super().tearDown()

    def _reset_cfg(self) -> None:
        asd.clear_whitelist()
        asd.set_visibility_predicate(None)
        asd.set_summary_stream(None)
        asd.set_summary_enabled(True)
        asd.set_summary_title("")

    def _run_one(
        self, toy: Toy, st: core.GameState, act: core.Start | None
    ) -> None:
        q = _attach_picker(toy)
        core.load((toy.module, asd))
        core.reset_state(st)
        if act is not None:
            q.append(core.new_action(act, "alice", 5))
        core.step()

    def test_ast_zero_coupling_and_unfrozen_priority_table(self) -> None:
        """验证零领域导入、零顶层可选插件导入、零硬依赖及不冻结 DEFAULT_TABLE。"""
        files = sorted(PLUGIN_DIR.rglob("*.py"))
        bad_dom = [
            f"{p.name}:{n}"
            for p in files
            for n in _scan_imports(p)
            if any(n == x or n.startswith(x + ".") for x in FORBIDDEN)
        ]
        bad_top = [
            f"{p.name}:{n}"
            for p in files
            for n in _scan_imports(p, top_only=True)
            if any(n == x or n.startswith(x + ".") for x in LAZY_ONLY)
        ]
        self.assertEqual((bad_dom, bad_top), ([], []))
        cargo = (PLUGIN_DIR / "Cargo.toml").read_text(encoding="utf-8")
        self.assertNotIn("pyo3", cargo.lower())
        manifests = {m.id: m for m in discover_plugins()}
        self.assertEqual(manifests[asd.PLUGIN_ID].dependencies, ())
        fresh = ept.PriorityTierTable()
        exp_prio = fresh.compile().resolve(ept.SUMMARY_CLEANUP)
        self.assertEqual(asd.resolve_cleanup_priority(), exp_prio)
        self.assertFalse(fresh.frozen or ept.DEFAULT_TABLE.frozen)
        mod = "plugins.action_state_deltas"
        hook_names = (
            "clear_runtime_on_unload",
            "clear_time_elapse_after_apply",
            "clear_time_elapse_on_failure",
            "clear_time_elapse_on_reset",
            "mark_time_elapse_output",
        )
        for name in hook_names:
            self.assertEqual(getattr(asd, name).__module__, mod)
        body_keys = (
            f"apply {asd.WINDOW_KEY}",
            asd.SUMMARY_FLUSH_HOOK,
            asd.IS_VISIBLE_HOOK,
            asd.CLEANUP_EVENT_NAME,
            f"{asd.CLEANUP_EVENT_NAME}.trigger",
        )
        self.assertTrue(
            all(core._bodies[k].__module__ == mod for k in body_keys)
        )
        self.assertEqual(core._owners[asd.WINDOW_KEY], mod)

    def test_whitelist_self_exclusion_and_ownership(self) -> None:
        """验证未登记键零写入、自排斥与空白键拒绝、所有权保护及反注册恢复。"""
        for bad in (asd.WINDOW_KEY, "action_state_deltas.tmp", "", "   "):
            self.assertRaises(ValueError, asd.validate_attribute_key, bad)
            self.assertRaises(ValueError, asd.register_char_attribute, bad)
            self.assertRaises(ValueError, asd.register_global_attribute, bad)
        for bad_t in (123, None, ("hp",)):
            any_v: Any = bad_t
            self.assertRaises(TypeError, asd.validate_attribute_key, any_v)

        base = game(0, {"alice": 10}, {"alice": {"hp": 100, "secret": 1}})
        c_ch = core.Change
        for err, eff in (
            (RuntimeError, (SC(None, asd.WINDOW_KEY, None, {}),)),
            (ValueError, (c_ch("alice", asd.WINDOW_KEY, "clear", None),)),
            (ValueError, (c_ch(None, asd.WINDOW_KEY, "set", {}),)),
        ):
            self.assertRaises(err, core.preview, base, eff)

        toy = Toy()
        touch = toy.action("touch")(
            lambda a: (SC("alice", "secret", 1, 2), SC("alice", "hp", 100, 90))
        )
        init_st = game(0, {"alice": 0}, {"alice": {"hp": 100, "secret": 1}})
        self._run_one(toy, init_st, touch)
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)

        asd.register_char_attribute("hp", label="生命", unit="HP")
        self.assertTrue(asd.unregister_attribute("hp"))
        self.assertFalse(asd.unregister_attribute("hp"))
        self._run_one(toy, init_st, touch)
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)

        asd.register_char_attribute("hp")
        self._run_one(toy, init_st, touch)
        self.assertEqual(
            asd.char_delta(core.state(), "alice", "hp"), DP(100, 90)
        )
        self.assertIsNone(asd.char_delta(core.state(), "alice", "secret"))

    def test_noop_idle_and_clamped_rule_zero_window(self) -> None:
        """验证 Idle 行动与钳位不变规则（100->100）均不打开窗口且零写入。"""
        toy = Toy()
        ck = toy.name("clamped_hp")
        asd.register_char_attribute(ck)

        @toy.rule("clamped_hp")
        def _clamp(st: core.GameState, ch: core.Change) -> core.GameState:
            assert ch.who is not None
            cur = core.value(st, ch.who, ck)
            assert isinstance(cur, int) and isinstance(ch.operand, int)
            nxt = min(100, max(0, cur + ch.operand))
            return core.with_value(st, ch.who, ck, nxt)

        heal = toy.action("heal")(
            lambda a: (core.Change(a.who, ck, "add", 20),)
        )
        init_st = game(0, {"alice": 0}, {"alice": {ck: 100}})
        for act in (None, heal):
            self._run_one(toy, init_st, act)
            self.assertNotIn(asd.WINDOW_KEY, core.state().data)
            self.assertEqual(asd.current_window(core.state()), asd.EMPTY_WINDOW)

    def test_multi_char_global_lossless_and_strict_types(self) -> None:
        """验证多角色+全局无损记录、数值差量类型规则与 1/True/Fraction 严格判等。"""
        asd.register_attributes(
            char_keys=("hp", "ratio", "mood", "tags", "flag"),
            global_keys=("gold", "weather", "num_kind"),
        )
        a_data: dict[str, core.JSON] = {
            "hp": 100,
            "ratio": Fraction(1, 2),
            "mood": "calm",
            "tags": ("a",),
            "flag": 1,
        }
        c_data = {"alice": a_data, "bob": {"hp": 50, "mood": None, "flag": 0}}
        g0 = core.frozen_data({"gold": 10, "weather": "sun", "num_kind": 1})
        base = core.GameState(
            0, game(0, {"alice": 10, "bob": 10}, c_data).characters, g0
        )
        effs = (
            SC("alice", "hp", 100, 85),
            SC("alice", "ratio", Fraction(1, 2), Fraction(3, 4)),
            SC("alice", "tags", ("a",), ("a", "b")),
            SC("alice", "flag", 1, True),
            SC("bob", "hp", 50, 42.5),
            SC("bob", "mood", None, "angry"),
            SC("bob", "flag", 0, False),
            SC(None, "gold", 10, 35),
            SC(None, "weather", "sun", "rain"),
            SC(None, "num_kind", 1, Fraction(1, 1)),
        )
        win = asd.peek_action_deltas(base, effs)
        self.assertEqual(win.affected_characters(), ("alice", "bob"))
        f12, f34 = Fraction(1, 2), Fraction(3, 4)
        for actual, expected in (
            (win.char_delta("alice", "hp"), DP(100, 85)),
            (win.char_delta("alice", "ratio"), DP(f12, f34)),
            (win.char_delta("alice", "tags"), DP(("a",), ("a", "b"))),
            (win.char_delta("alice", "flag"), DP(1, True)),
            (win.char_delta("bob", "flag"), DP(0, False)),
            (win.global_delta("num_kind"), DP(1, Fraction(1, 1))),
            (asd.numeric_delta(100, 85), -15),
            (asd.numeric_delta(f12, f34), Fraction(1, 4)),
            (asd.numeric_delta(1, Fraction(3, 2)), f12),
            (asd.numeric_delta(50, 42.5), -7.5),
        ):
            self.assertEqual(actual, expected)
        for bad_pair in ((1, True), (False, True), ("a", "b"), (None, 5)):
            self.assertIsNone(asd.numeric_delta(*bad_pair))
        self.assertIsNone(asd.numeric_delta(1.0, float("nan")))
        self.assertIsNone(asd.numeric_delta(1.0, float("inf")))

    def test_peek_action_deltas_preview_isolation(self) -> None:
        """验证 peek_action_deltas 不改内核状态、忽略已有窗口且加载与否等价。"""
        asd.register_attributes(char_keys=("hp", "mp"), global_keys=("gold",))
        core.load((asd,))
        rw = {"chars": {"alice": {"mp": (50, 30)}}, "globals": {}}
        c = game(0, {"alice": 10}, {"alice": {"hp": 100, "mp": 30}}).characters
        g = core.frozen_data({"gold": 10, asd.WINDOW_KEY: rw})
        s0 = core.GameState(0, c, g)
        core.reset_state(s0)
        effs = (SC("alice", "hp", 100, 75),)
        loaded = asd.peek_action_deltas(s0, effs)
        self.assertEqual(core.state(), s0)
        self.assertEqual(loaded.char_delta("alice", "hp"), DP(100, 75))
        self.assertIsNone(loaded.char_delta("alice", "mp"))
        self.assertIsNone(loaded.global_delta("gold"))
        core.load(())
        self.assertEqual(loaded, asd.peek_action_deltas(s0, effs))

    def test_event_chain_merge_cleanup_read_tracking_and_full_revert(
        self,
    ) -> None:
        """验证高优事件链同窗合并、细粒度读追踪、摘要冲刷、窗口彻底删除与全抵消关闭。"""
        asd.register_char_attribute("hp", label="体力", unit="点")
        asd.register_char_attribute("mood", label="情绪")
        asd.register_char_attribute("mark", label="印记")
        asd.register_global_attribute("gold", label="资金", unit="G")
        stream = nsp.NarrativeStream()
        asd.set_summary_stream(stream)
        asd.set_summary_title("行动变动")
        prio = ept.DEFAULT_TABLE.compile().resolve(ept.ACTION_CHAIN)
        toy = Toy()
        strike = toy.action("strike")(
            lambda a: (
                SC("alice", "hp", 100, 80),
                SC("bob", "mood", "calm", "angry"),
                SC(None, "gold", 10, 25),
            )
        )

        def _hit_trig(st: core.GameState) -> str | None:
            d = asd.char_numeric_delta(st, "alice", "hp")
            unmarked = core.value(st, "alice", "mark") is None
            return "alice" if d is not None and d <= -20 and unmarked else None

        toy.event("heavy_hit_chain", _hit_trig, priority=prio)(
            lambda w: (
                SC(w, "hp", 80, 60),
                SC(w, "mark", None, "scar"),
                SC("bob", "mood", "angry", "calm"),
            )
        )
        c0 = {"alice": {"hp": 100, "mark": None}, "bob": {"mood": "calm"}}
        g0 = core.frozen_data({"gold": 10})
        cs = game(0, {"alice": 0, "bob": 100}, c0).characters
        self._run_one(toy, core.GameState(0, cs, g0), strike)
        st1 = core.state()
        self.assertEqual(asd.affected_characters(st1), ("alice", "bob"))
        core.step()
        mid = core.state()
        self.assertEqual(asd.char_delta(mid, "alice", "hp"), DP(100, 60))
        self.assertEqual(asd.char_delta(mid, "alice", "mark"), DP(None, "scar"))
        self.assertEqual(asd.affected_characters(mid), ("alice",))
        self.assertEqual(asd.global_numeric_delta(mid, "gold"), 15)
        core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        c_idx = core._events.index(asd.CLEANUP_EVENT_NAME)
        deps = core._context.triggers._deps.get((c_idx, None), set())
        self.assertNotIn(UNTRACKED, deps)
        self.assertIn(("g", asd.WINDOW_KEY), deps)
        summary = stream.flush().payloads[0]
        assert isinstance(summary, nsp.DeltaSummaryPayload)
        self.assertEqual(summary.title, "行动变动")
        rows = [
            (e.target, e.attribute, e.before, e.after, e.label, e.unit)
            for e in summary.entries
        ]
        self.assertEqual(
            rows,
            [
                ("alice", "hp", 100, 60, "体力", "点"),
                ("alice", "mark", None, "scar", "印记", ""),
                ("global", "gold", 10, 25, "资金", "G"),
            ],
        )
        toy_rev = Toy()
        bump = toy_rev.action("bump")(lambda a: (SC("alice", "hp", 100, 90),))

        def _rev_trig(st: core.GameState) -> str | None:
            ok = asd.char_numeric_delta(st, "alice", "hp") == -10
            return "alice" if ok else None

        toy_rev.event("revert_all", _rev_trig, priority=prio)(
            lambda w: (SC(w, "hp", 90, 100),)
        )
        st_rev = game(0, {"alice": 0}, {"alice": {"hp": 100}})
        self._run_one(toy_rev, st_rev, bump)
        self.assertTrue(asd.has_open_window(core.state()))
        core.step()
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        self.assertEqual(stream.pending(), ())

    def test_markov_reset_state_mid_window_resumability(self) -> None:
        """验证窗口打开后经编解码与 reset_state 换入，事件链与清理冲刷可无缝续跑。"""
        asd.register_char_attribute("hp", label="生命")
        stream = nsp.NarrativeStream()
        asd.set_summary_stream(stream)
        toy = Toy()
        hit = toy.action("hit")(lambda a: (SC("alice", "hp", 100, 70),))
        prio = ept.DEFAULT_TABLE.compile().resolve(ept.ACTION_CHAIN)
        seen: list[int | float | Fraction | None] = []

        def _after_trig(st: core.GameState) -> str | None:
            ok = (
                asd.char_numeric_delta(st, "alice", "hp") == -30
                and core.value(st, "alice", "checked") is None
            )
            return "alice" if ok else None

        @toy.event("after_hit", _after_trig, priority=prio)
        def _after(who: str) -> core.Effects:
            seen.append(asd.char_numeric_delta(core.state(), who, "hp"))
            return (SC(who, "checked", None, True),)

        self._run_one(toy, game(0, {"alice": 0}, {"alice": {"hp": 100}}), hit)
        self.assertTrue(asd.has_open_window(core.state()))
        raw_save = kernel_state.encode(core.state())
        core.reset_state(kernel_state.decode(raw_save, True))
        _step_until(lambda st: not asd.has_open_window(st), 10)
        self.assertEqual(seen, [-30])
        self.assertNotIn(asd.WINDOW_KEY, core.state().data)
        self.assertTrue(core.value(core.state(), "alice", "checked"))
        self.assertEqual(len(stream.flush().payloads), 1)
