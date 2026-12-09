"""
行动历史插件（plugins.action_history）边界、内核集成与双后端一致性测试
====================================================================
验证 plugins/action_history 零领域依赖与钩子模块归属、内核步进中的 FIFO 5 条裁剪、
正常结束/打断/角色移除/异常回滚/存档恢复/preview 行为、Rust 与纯 Python 等价性、
以及原生 RustGameState 热路径与 Cargo 零 pyo3 边界。
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from fractions import Fraction
from importlib.util import resolve_name
from pathlib import Path
from typing import Any
from unittest import mock

from Script.Kernel import _native, core
from Script.Kernel.state import same_map
from Script.Modules.save_load import kernel_state
from plugins import action_history as ah
from plugins.action_history import _records
from tests.fast.kernel_toys import KernelTestCase, Toy, game
from tests.world import ROOT

PLUGIN_DIR = Path(ROOT) / "plugins" / "action_history"
FORBIDDEN = tuple(
    f"Script.{s}" for s in ("Modules", "Design", "Settle", "System", "UI")
)


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """解析源码文件内的全部导入模块名，含相对导入展开。"""
    rel = path.relative_to(ROOT)
    pkg = ".".join(rel.with_suffix("").parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), pkg)
            found.append((node.lineno, base))
            found.extend((node.lineno, f"{base}.{a.name}") for a in node.names)
    return found


def _build_demo_toy() -> tuple[Toy, dict[str, Any]]:
    """构造含多种行动、打断事件与可触发失败/离场的玩具插件。"""
    toy = Toy()
    plan: dict[str, list[tuple[str, int, core.JSON]]] = {"a": [], "b": []}
    flags: dict[str, Any] = {"fail": False, "rm": None, "intr_at": None}
    flags["intr_done"] = False
    task_start = toy.action("task")(lambda act: ())
    alt_start = toy.action("alt")(lambda act: ())
    starts = {
        "task": task_start,
        "alt": alt_start,
        "no_end": toy.action("no_end")(lambda act: ()),
    }
    core.action_end(alt_start)(lambda act: ())

    @core.action_end(task_start)
    def task_end(act: core.Action) -> core.Effects:
        if flags["fail"]:
            flags["fail"] = False
            raise RuntimeError("boom in end")
        if flags["rm"] == act.who:
            flags["rm"] = None
            return (core.RemoveCharacter(act.who),)
        return ()

    def _intr_trig(st: core.GameState) -> str | None:
        at, ch = flags["intr_at"], st.characters.get("a")
        ok = (
            at is not None
            and not flags["intr_done"]
            and st.clock >= at
            and ch is not None
            and ch.action.status is core.ActionStatus.IN_PROGRESS
            and ch.action.action_id == task_start.name
        )
        return "a" if ok else None

    @toy.event("interrupt_a", _intr_trig)
    def do_interrupt(who: str) -> core.Effects:
        flags["intr_done"] = True
        return (core.Interrupt(who),)

    @toy.input_hook(core.pick_next_action)
    def pick(who: str) -> tuple[str] | core.Intercept[core.Action]:
        if queue := plan.get(who):
            kind, dur, payload = queue.pop(0)
            return core.Intercept(
                core.new_action(starts[kind], who, dur, payload)
            )
        return (who,)

    ctx = {"plan": plan, "flags": flags, "task": task_start, "alt": alt_start}
    return toy, ctx


def _step_until(pred: Callable[[core.GameState], bool], lim: int = 120) -> None:
    """推进内核步进直至状态满足条件或步数达到上限。"""
    for _ in range(lim):
        if pred(core.state()):
            return
        core.step()
    raise AssertionError("condition not reached within step limit")


def _data_map(rec: ah.ActionRecord) -> Mapping[str, Any]:
    """断言记录载荷为映射类型并返回供测试读取。"""
    assert isinstance(rec.action_data, Mapping)
    return rec.action_data


class PluginActionHistoryTest(KernelTestCase):
    """验证 action_history 插件的边界隔离、内核集成、回退等价与原生热路径。"""

    def test_ast_boundary_and_hook_ownership(self) -> None:
        """plugins/action_history 零领域/UI 导入且全部内核钩子归属根模块。"""
        files = sorted(PLUGIN_DIR.rglob("*.py"))
        self.assertEqual(
            [p.name for p in files], ["__init__.py", "_records.py"]
        )
        bad = [
            f"{p.relative_to(ROOT).as_posix()}:{ln}: {n}"
            for p in files
            for ln, n in _imported_modules(p)
            if any(n == x or n.startswith(x + ".") for x in FORBIDDEN)
        ]
        self.assertEqual(bad, [])
        mod = "plugins.action_history"
        self.assertEqual(ah.append_history_effect.__module__, mod)
        self.assertFalse(hasattr(ah, "_pending_ended"))
        rule = core._bodies[f"apply {ah.HISTORY_KEY}"]
        self.assertEqual(core._owners[ah.HISTORY_KEY], mod)
        self.assertEqual(rule.__module__, mod)

    def test_kernel_e2e_fifo_interrupt_isolation_and_resumability(self) -> None:
        """覆盖 7 步 FIFO、打断、多角色隔离、离场、卸载、回滚、读档续跑与 preview。"""
        toy, ctx = _build_demo_toy()
        plan, flags = ctx["plan"], ctx["flags"]
        task_id, alt_id = ctx["task"].name, ctx["alt"].name

        core.load((toy.module, ah))
        core.reset_state(game(0, {"a": 0, "b": 1000}, {"b": {"hp": 20}}))
        snap_b_data = core.state().characters["b"].data

        for i in range(7):
            k = "task" if i % 2 == 0 else "alt"
            d: core.JSON = {"seq": i, "r": Fraction(i + 1, 3), "n": ("t", i)}
            plan["a"].append((k, 10, d))
        snap3: core.GameState | None = None
        for _ in range(120):
            core.step()
            st = core.state()
            if snap3 is None and len(ah.recent_actions(st, "a")) == 3:
                snap3 = st
            la = ah.last_action(st, "a")
            if la is not None and _data_map(la).get("seq") == 6:
                break

        st7 = core.state()
        assert snap3 is not None
        recs = ah.recent_actions(st7, "a")
        self.assertEqual(len(ah.recent_actions(snap3, "a")), 3)
        self.assertEqual([_data_map(r)["seq"] for r in recs], [2, 3, 4, 5, 6])
        self.assertEqual(_data_map(recs[0])["r"], Fraction(3, 3))
        r4 = recs[4]
        self.assertEqual(
            (r4.status, r4.end_time, r4.elapsed, r4.interrupted_at),
            (core.ActionStatus.FINISHED, 70, 10, None),
        )
        self.assertEqual(ah.recent_actions(st7, "b"), ())
        self.assertTrue(same_map(st7.characters["b"].data, snap_b_data))
        p_rec = ah.ActionRecord(
            "preview.act", {"p": 1}, 70, 5, core.ActionStatus.FINISHED
        )
        chg = core.Change("a", ah.HISTORY_KEY, "record", p_rec.to_mapping())
        pv = core.preview(st7, (chg,))
        self.assertEqual(ah.last_action_id(pv, "a"), "preview.act")
        self.assertNotEqual(ah.last_action_id(core.state(), "a"), "preview.act")
        core.reset_state(kernel_state.decode(kernel_state.encode(st7), True))
        self.assertEqual(ah.recent_actions(core.state(), "a"), recs)

        t0 = core.state().clock
        plan["a"].extend(
            [("task", 20, {"k": "intr"}), ("alt", 5, {"k": "post"})]
        )
        plan["b"].append(("alt", 7, {"trigger": True}))
        flags["intr_at"] = t0 + 7
        idle_b = core.Action("b", core.idle.name, None, t0, 7)
        core.reset_state(core.with_action(core.state(), "b", idle_b))
        _step_until(
            lambda st: (la := ah.last_action(st, "a")) is not None
            and la.status is core.ActionStatus.INTERRUPTED,
            40,
        )
        intr = ah.last_action(core.state(), "a")
        assert intr is not None
        got = (intr.action_id, intr.duration, intr.interrupted_at)
        self.assertEqual(got, (task_id, 20, t0 + 7))
        self.assertEqual((intr.end_time, intr.elapsed), (t0 + 7, 7))
        plan["a"].append(("task", 4, {"k": "fail_target"}))
        flags["fail"] = True
        before_fail, saw_fail = core.state(), False
        for _ in range(30):
            before_fail = core.state()
            try:
                core.step()
            except RuntimeError as exc:
                if "boom in end" in str(exc):
                    saw_fail = True
                    break
                raise
        self.assertTrue(saw_fail)
        self.assertIsNone(core.current_action())
        self.assertEqual(core.state(), before_fail)
        _step_until(
            lambda st: (la := ah.last_action(st, "a")) is not None
            and _data_map(la).get("k") == "fail_target",
            20,
        )
        plan["a"].append(("no_end", 3, {"skip": True}))
        snap_no_end = ah.recent_actions(core.state(), "a")
        t_no_end = core.state().clock
        _step_until(lambda st: st.clock >= t_no_end + 4, 20)
        self.assertEqual(ah.recent_actions(core.state(), "a"), snap_no_end)
        plan["a"].append(("task", 3, {"k": "leave"}))
        flags["rm"] = "a"
        _step_until(lambda st: "a" not in st.characters, 25)
        self.assertEqual(ah.recent_actions(core.state(), "a"), ())

        core.load((toy.module,))
        self.assertIsNone(core.current_action())
        core.reset_state(game(0, {"a": 0}))
        plan["a"].append(("alt", 5, {"unloaded": True}))
        _step_until(lambda st: st.clock >= 5, 20)
        core.step()
        self.assertEqual(ah.recent_actions(core.state(), "a"), ())
        self.assertTrue(alt_id.endswith(".alt"))

    def test_rust_and_python_fallback_parity(self) -> None:
        """原生路径与 _rust=None 纯 Python 回退在查询、写入与完整步进上完全一致。"""
        toy, ctx = _build_demo_toy()
        task_id, alt_id = ctx["task"].name, ctx["alt"].name

        def _run_suite() -> tuple[Any, ...]:
            core.load((toy.module, ah))
            core.reset_state(game(0, {"a": 0, "b": 100}))
            seq = ("task", "alt", "task", "task", "alt", "task")
            ctx["plan"]["a"] = [
                (k, 5, {"i": i, "f": Fraction(1, i + 1)})
                for i, k in enumerate(seq, 1)
            ]
            _step_until(
                lambda st: (la := ah.last_action(st, "a")) is not None
                and _data_map(la).get("i") == 6,
                80,
            )
            intr_st = core.ActionStatus.INTERRUPTED
            manual = core.Action(
                "b", alt_id, {"m": Fraction(3, 4)}, 10, 12, intr_st, 15
            )
            st2 = ah.record_completed_action(core.state(), manual)
            return (
                ah.recent_actions(st2, "a"),
                ah.recent_action_ids(st2, "a"),
                ah.last_action(st2, "a"),
                ah.last_action_id(st2, "a"),
                ah.has_recent_action(st2, "a", task_id),
                ah.has_recent_action(st2, "a", "nope"),
                ah.recent_action_count(st2, "a", task_id),
                ah.recent_action_count(st2, "a", alt_id),
                ah.recent_actions(st2, "b"),
                ah.last_action(st2, "b"),
            )

        rust_res = _run_suite()
        with mock.patch.object(_records, "_rust", None):
            py_res = _run_suite()
        self.assertEqual(rust_res, py_res)
        self.assertEqual(
            (len(rust_res[0]), rust_res[6], rust_res[7]), (5, 3, 2)
        )
        assert rust_res[9] is not None
        self.assertEqual(rust_res[9].elapsed, 5)

    def test_rust_hot_path_manifest_and_zero_pyo3_crate(self) -> None:
        """验证 Rust 清单声明、RustGameState 原生热路径与 crate 零 pyo3 依赖。"""
        cargo = (PLUGIN_DIR / "Cargo.toml").read_text(encoding="utf-8")
        self.assertNotIn("pyo3", cargo.lower())

        rust: Any = _native.load_native()
        if rust is None:
            self.skipTest("Script.Kernel._erark_rust extension is not built")

        info = ah.plugin_info()
        assert info is not None
        self.assertEqual(
            (info["name"], info["history_key"], info["max_history"]),
            ("action_history", ah.HISTORY_KEY, 5),
        )
        sc = info["schemas"][0]
        self.assertEqual(
            (sc["name"], sc["scope"], sc["has_rule"], sc["default"]),
            (ah.HISTORY_KEY, "character", True, ()),
        )
        hooks = {h["kind"]: h for h in info["hooks"]}
        for kind, target, fn_name in (
            ("output_hook", "kernel.EndAction", "on_end_action"),
            ("state_rule", ah.HISTORY_KEY, "apply_history_rule"),
        ):
            h = hooks[kind]
            self.assertEqual(
                (h["target"], h["callback_kind"], h["callback"]),
                (target, "rust_native", f"action_history::{fn_name}"),
            )

        def _mk(who: str, hp: int) -> Any:
            act = rust.RustAction(who, "kernel.Idle", None, 0, 1)
            return rust.RustCharacter(act, {"hp": hp})

        base = rust.RustGameState(0, {"a": _mk("a", 10), "b": _mk("b", 20)})
        cur = base
        for i in range(1, 9):
            kw: dict[str, Any] = (
                {
                    "status": core.ActionStatus.INTERRUPTED,
                    "interrupted_at": i * 10 + 3,
                }
                if i == 7
                else {"status": core.ActionStatus.FINISHED}
            )
            act = rust.RustAction(
                "a", f"r.{i}", {"i": i, "f": Fraction(1, i)}, i * 10, 8, **kw
            )
            cur = rust.action_history_on_end_action(cur, act)

        self.assertEqual(ah.recent_actions(base, "a"), ())
        self.assertEqual(
            ah.recent_action_ids(cur, "a"), ("r.4", "r.5", "r.6", "r.7", "r.8")
        )
        recs = ah.recent_actions(cur, "a")
        self.assertEqual(
            (recs[3].status, recs[3].elapsed, _data_map(recs[3])["f"]),
            (core.ActionStatus.INTERRUPTED, 3, Fraction(1, 7)),
        )
        self.assertEqual(
            (
                ah.last_action_id(cur, "a"),
                ah.has_recent_action(cur, "a", "r.4"),
                ah.has_recent_action(cur, "a", "r.3"),
                ah.recent_action_count(cur, "a", "r.7"),
            ),
            ("r.8", True, False, 1),
        )
        self.assertTrue(
            same_map(cur.character("b").data, base.character("b").data)
        )

    def test_error_and_boundary_validation(self) -> None:
        """验证进行中行动被拒绝、损坏历史抛 ValueError 以及未知角色的查询与写入边界。"""
        base = game(0, {"a": 10})
        in_prog = core.Action("a", core.idle.name, None, 0, 10)
        self.assertRaises(ValueError, ah.ActionRecord.from_action, in_prog)
        self.assertRaises(ValueError, ah.record_completed_action, base, in_prog)
        bad_global = core.Change(None, ah.HISTORY_KEY, "record", {})
        bad_op = core.Change("a", ah.HISTORY_KEY, "clear", {})
        self.assertRaises(ValueError, core.preview, base, (bad_global,))
        self.assertRaises(ValueError, core.preview, base, (bad_op,))

        for k, v in (
            ("recent_actions", ()),
            ("recent_action_ids", ()),
            ("last_action", None),
            ("last_action_id", None),
        ):
            self.assertEqual(getattr(ah, k)(base, "ghost"), v)
        self.assertFalse(ah.has_recent_action(base, "ghost", "x"))
        self.assertEqual(ah.recent_action_count(base, "ghost", "x"), 0)
        fin = core.ActionStatus.FINISHED
        ghost = core.Action("ghost", core.idle.name, None, 0, 5, fin)
        malformed = core.with_value(base, "a", ah.HISTORY_KEY, 999)
        rec_fn = ah.record_completed_action
        for patch_val in (_records._rust, object(), None):
            with mock.patch.object(_records, "_rust", patch_val):
                self.assertRaises(ValueError, ah.recent_actions, malformed, "a")
                self.assertRaises(KeyError, rec_fn, base, ghost)
        with mock.patch.object(_records, "_rust", object()):
            rec = core.Action("a", core.idle.name, None, 0, 5, fin)
            st_stale = ah.record_completed_action(base, rec)
            self.assertEqual(ah.last_action_id(st_stale, "a"), core.idle.name)
            self.assertIsNone(ah.plugin_info())
