"""
内核稀疏钩子派发测试
====================
- 无钩子点直调本体，且仍追踪返回的效果（丢弃时抛 DroppedChanges）。
- 多模块输入钩子由外到内、同模块后登先跑；输出钩子由内到外、同模块先登先跑。
- 输入钩子返回 Intercept 时跳过本体、同模块与更内层的输出钩子，只跑更外层的输出钩子。
- 未载入模块不运行，重调 load() 可切顺序或清空；已载入模块后补钩子立即生效。
- 稀疏派发表只收录活跃模块里实际挂了回调的钩子点，与总模块数无关。
"""

from typing import Any
from unittest import mock

from Script.Kernel import core
from Script.Kernel.hooks import HookTable
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import KernelTestCase, Toy, game


class HookTableTest(FastTestCase):
    """HookTable 稀疏邻接表编译与更新行为"""

    def test_dispatch_contains_only_active_hooked_points(self) -> None:
        """未挂钩子的模块与未载入模块都不进入稀疏派发表"""
        table = HookTable()

        def in_a(x: int) -> tuple[int]:
            return (x + 1,)

        def out_b(x: int) -> int:
            return x * 2

        def dead_in(x: int) -> tuple[int]:
            return (x,)

        in_a.__module__ = "mod_a"
        out_b.__module__ = "mod_b"
        dead_in.__module__ = "mod_unloaded"

        table.add_input("p.active", in_a)
        table.add_output("p.active", out_b)
        table.add_input("p.unloaded", dead_in)

        plugins = tuple(f"mod_empty_{i}" for i in range(60)) + (
            "mod_a",
            "mod_empty_mid",
            "mod_b",
        )
        table.load(plugins)

        self.assertEqual(list(table.dispatch.keys()), ["p.active"])
        inputs, outputs = table.dispatch["p.active"]
        self.assertEqual(inputs, ((60, in_a),))
        self.assertEqual(outputs, ((62, out_b),))

    def test_late_registration_updates_only_loaded_modules(self) -> None:
        """载入后给活跃模块补挂钩子会更新派发表，给未载入模块补挂不会"""
        table = HookTable()
        table.load(("core", "mod_a"))
        self.assertEqual(table.dispatch, {})

        def late_active(x: int) -> int:
            return x + 1

        def late_inactive(x: int) -> int:
            return x + 2

        late_active.__module__ = "mod_a"
        late_inactive.__module__ = "mod_other"

        table.add_output("p.late", late_active)
        table.add_output("p.other", late_inactive)

        self.assertEqual(list(table.dispatch.keys()), ["p.late"])
        self.assertEqual(table.dispatch["p.late"], ((), ((1, late_active),)))

    def test_reload_clears_previous_entries(self) -> None:
        """重新 load() 会清掉不再活跃的旧钩子点"""
        table = HookTable()

        def hook(x: int) -> tuple[int]:
            return (x,)

        hook.__module__ = "mod_a"
        table.add_input("p.once", hook)
        table.load(("core", "mod_a"))
        self.assertIn("p.once", table.dispatch)

        table.load(("core",))
        self.assertEqual(table.dispatch, {})


class KernelHookDispatchTest(KernelTestCase):
    """通过内核公开接口验证稀疏钩子派发与拦截语义"""

    def make_export(self, owner: Toy, suffix: str) -> core.Export[str, str]:
        """
        登记一个记录调用轨迹的导出钩子点
        Keyword arguments:
        owner -- 归属的玩具插件
        suffix -- 钩子点名后缀
        Return arguments:
        core.Export -- 导出钩子点句柄
        """

        @owner.own
        def body(text: str) -> str:
            return f"body({text})"

        return core.export(owner.name(suffix))(body)

    def test_unhooked_export_calls_body_and_tracks_dropped_effects(
        self,
    ) -> None:
        """无钩子点直调本体，且选行动里丢弃它返回的效果仍抛 DroppedChanges"""
        toy = Toy()
        point = self.make_export(toy, "Plain")

        @toy.own
        def produce(who: str) -> core.Effects:
            return (core.StateChange(who, "x", None, 1),)

        producer = core.export(toy.name("Produce"))(produce)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> tuple[str]:
            producer(who)
            return (who,)

        self.start(game(0, {"a": 0}), toy)
        self.assertEqual(point("hi"), "body(hi)")
        with self.assertRaises(core.DroppedChanges):
            core.step()

    def test_multi_module_and_same_module_order(self) -> None:
        """输入由外到内且同模块后登先跑，输出由内到外且同模块先登先跑"""
        inner = Toy()
        middle = Toy()
        outer = Toy()
        point = self.make_export(inner, "Order")
        trace: list[str] = []

        @inner.input_hook(point)
        def in_inner_1(text: str) -> tuple[str]:
            trace.append("in_inner_1")
            return (f"{text}>i1",)

        @inner.input_hook(point)
        def in_inner_2(text: str) -> tuple[str]:
            trace.append("in_inner_2")
            return (f"{text}>i2",)

        @outer.input_hook(point)
        def in_outer(text: str) -> tuple[str]:
            trace.append("in_outer")
            return (f"{text}>o",)

        @inner.output_hook(point)
        def out_inner_1(res: str) -> str:
            trace.append("out_inner_1")
            return f"{res}<i1"

        @inner.output_hook(point)
        def out_inner_2(res: str) -> str:
            trace.append("out_inner_2")
            return f"{res}<i2"

        @outer.output_hook(point)
        def out_outer(res: str) -> str:
            trace.append("out_outer")
            return f"{res}<o"

        self.start(game(0, {"a": 0}), inner, middle, outer)
        result = point("x")
        self.assertEqual(result, "body(x>o>i2>i1)<i1<i2<o")
        self.assertEqual(
            trace,
            [
                "in_outer",
                "in_inner_2",
                "in_inner_1",
                "out_inner_1",
                "out_inner_2",
                "out_outer",
            ],
        )

    def test_intercept_runs_only_strictly_outer_output_hooks(self) -> None:
        """输入钩子拦截时跳过本体、同模块与更内层输出钩子，只跑更外层输出钩子"""
        inner = Toy()
        middle = Toy()
        outer = Toy()
        point = self.make_export(inner, "Cut")
        mode = ["middle_first"]
        trace: list[str] = []

        @inner.input_hook(point)
        def in_inner(text: str) -> tuple[str]:
            trace.append("in_inner")
            return (text,)

        @inner.output_hook(point)
        def out_inner(res: str) -> str:
            trace.append("out_inner")
            return f"{res}<in"

        @middle.input_hook(point)
        def in_mid_1(text: str) -> tuple[str] | core.Intercept[str]:
            trace.append("in_mid_1")
            if mode[0] == "middle_second":
                return core.Intercept(f"cut2({text})")
            return (text,)

        @middle.input_hook(point)
        def in_mid_2(text: str) -> tuple[str] | core.Intercept[str]:
            trace.append("in_mid_2")
            if mode[0] == "middle_first":
                return core.Intercept(f"cut1({text})")
            return (f"{text}>m2",)

        @middle.output_hook(point)
        def out_mid(res: str) -> str:
            trace.append("out_mid")
            return f"{res}<mid"

        @outer.input_hook(point)
        def in_outer(text: str) -> tuple[str] | core.Intercept[str]:
            trace.append("in_outer")
            if mode[0] == "outer":
                return core.Intercept(f"cut_out({text})")
            return (f"{text}>o",)

        @outer.output_hook(point)
        def out_outer(res: str) -> str:
            trace.append("out_outer")
            return f"{res}<out"

        self.start(game(0, {"a": 0}), inner, middle, outer)

        self.assertEqual(point("a"), "cut1(a>o)<out")
        self.assertEqual(trace, ["in_outer", "in_mid_2", "out_outer"])

        trace.clear()
        mode[0] = "middle_second"
        self.assertEqual(point("a"), "cut2(a>o>m2)<out")
        self.assertEqual(
            trace, ["in_outer", "in_mid_2", "in_mid_1", "out_outer"]
        )

        trace.clear()
        mode[0] = "outer"
        self.assertEqual(point("a"), "cut_out(a)")
        self.assertEqual(trace, ["in_outer"])

    def test_intercepted_effects_are_tracked_for_dropped_changes(self) -> None:
        """被输入钩子拦截交回的效果若被丢弃，同样抛出 DroppedChanges"""
        toy = Toy()

        @toy.own
        def noop(who: str) -> core.Effects:
            return ()

        point = core.export(toy.name("CutEffects"))(noop)

        @toy.input_hook(point)
        def cut(who: str) -> core.Intercept[core.Effects]:
            return core.Intercept((core.StateChange(who, "x", None, 1),))

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> tuple[str]:
            point(who)
            return (who,)

        self.start(game(0, {"a": 0}), toy)
        with self.assertRaises(core.DroppedChanges):
            core.step()

    def test_unloaded_reload_and_late_hook_registration(self) -> None:
        """未载入模块不跑，重排 load() 立即生效，已载入模块后补钩子也立即生效"""
        plugin_a = Toy()
        plugin_b = Toy()
        unloaded = Toy()
        point = self.make_export(plugin_a, "Reload")

        @plugin_a.output_hook(point)
        def out_a(res: str) -> str:
            return f"{res}<a"

        @plugin_b.output_hook(point)
        def out_b(res: str) -> str:
            return f"{res}<b"

        @unloaded.output_hook(point)
        def out_u(res: str) -> str:
            return f"{res}<u"

        self.start(game(0, {"a": 0}), plugin_a, plugin_b)
        self.assertEqual(point("x"), "body(x)<a<b")

        core.load((plugin_b.module, plugin_a.module))
        self.assertEqual(point("x"), "body(x)<b<a")

        @plugin_a.input_hook(point)
        def late_in(text: str) -> tuple[str]:
            return (f"{text}>late",)

        self.assertEqual(point("x"), "body(x>late)<b<a")

        core.load(())
        self.assertEqual(point("x"), "body(x)")

    def test_duplicate_module_in_load_order_and_reentrant_calls(self) -> None:
        """重复模块与重入调用均保持逐层进出的拦截与输出顺序"""
        plugin_a = Toy()
        plugin_b = Toy()
        point = self.make_export(plugin_a, "Dup")
        cut = [False]
        trace: list[str] = []

        @plugin_a.output_hook(point)
        def out_a(res: str) -> str:
            trace.append("out_a")
            return f"{res}<a"

        @plugin_b.input_hook(point)
        def in_b(text: str) -> tuple[str] | core.Intercept[str]:
            trace.append("in_b")
            if cut[0]:
                return core.Intercept("cut_b")
            if text == "outer":
                return (point("inner"),)
            return (text,)

        self.start(game(0, {"a": 0}), plugin_a, plugin_b, plugin_a)
        cut[0] = True
        self.assertEqual(point("x"), "cut_b<a")
        self.assertEqual(trace, ["in_b", "out_a"])

        trace.clear()
        cut[0] = False
        self.assertEqual(point("outer"), "body(body(inner)<a<a)<a<a")
        self.assertEqual(
            trace, ["in_b", "in_b", "out_a", "out_a", "out_a", "out_a"]
        )

    def test_patched_body_after_load_is_observed(self) -> None:
        """load() 之后替换 core._bodies 中的本体在无钩子与有钩子点都生效"""
        toy = Toy()
        unhooked = self.make_export(toy, "RawBody")
        hooked = self.make_export(toy, "HookedBody")

        @toy.output_hook(hooked)
        def wrap(res: str) -> str:
            return f"[{res}]"

        self.start(game(0, {"a": 0}), toy)
        with mock.patch.dict(
            core._bodies,
            {
                unhooked.name: lambda s: f"spy({s})",
                hooked.name: lambda s: f"spy({s})",
            },
        ):
            self.assertEqual(unhooked("v"), "spy(v)")
            self.assertEqual(hooked("v"), "[spy(v)]")


class KernelHookSealTest(KernelTestCase):
    """验证 core.seal / core.unseal 单一所有者封口与 HookSealed 护栏"""

    def make_export(self, owner: Toy, suffix: str) -> core.Export[str, str]:
        """登记一个归属 owner 的导出钩子点"""

        @owner.own
        def body(text: str) -> str:
            return f"body({text})"

        return core.export(owner.name(suffix))(body)

    def test_seal_single_owner_idempotency_and_validation(self) -> None:
        """同所有者重复封口幂等，不同所有者抛 HookSealed，非法参数抛类型或值错误"""
        owner, other = Toy(), Toy()
        point = self.make_export(owner, "Sealed")
        self.addCleanup(core.unseal, point, owner.module.__name__)

        core.seal(point, owner.module.__name__)
        core.seal(point, owner.module.__name__)
        with self.assertRaises(core.HookSealed):
            core.seal(point, other.module.__name__)
        with self.assertRaises(core.HookSealed):
            core.unseal(point, other.module.__name__)

        core.unseal(point, owner.module.__name__)
        core.unseal(point, owner.module.__name__)
        core.seal(point, other.module.__name__)
        self.addCleanup(core.unseal, point, other.module.__name__)

        bad_target: Any = "not_a_hook"
        with self.assertRaises(TypeError):
            core.seal(bad_target, owner.module.__name__)
        with self.assertRaises(TypeError):
            core.unseal(bad_target, owner.module.__name__)
        with self.assertRaises(ValueError):
            core.seal(point, "")

    def test_load_rejects_non_owner_hooks_atomically_and_allows_owner(
        self,
    ) -> None:
        """载入期发现非所有者输入/输出钩子立即抛 HookSealed 且保持原载入态，所有者可正常拦截"""
        owner, bad_in, bad_out, baseline = Toy(), Toy(), Toy(), Toy()
        point = self.make_export(owner, "Gate")
        core.seal(point, owner.module.__name__)
        self.addCleanup(core.unseal, point, owner.module.__name__)

        @owner.input_hook(point)
        def owner_in(text: str) -> tuple[str] | core.Intercept[str]:
            if text == "cut":
                return core.Intercept("owner_cut")
            return (f"{text}>ok",)

        @owner.output_hook(point)
        def owner_out(res: str) -> str:
            return f"<{res}>"

        @bad_in.input_hook(point)
        def rogue_in(text: str) -> tuple[str]:
            return (text,)

        @bad_out.output_hook(point)
        def rogue_out(res: str) -> str:
            return res

        events: list[str] = []
        baseline.on_unload(lambda: events.append("baseline_unload"))
        owner.on_load(lambda: events.append("owner_load"))

        core.load((baseline.module,))
        for bad in (bad_in, bad_out):
            with self.assertRaises(core.HookSealed):
                core.load((owner.module, bad.module))
            self.assertEqual(core.loaded_plugins(), (baseline.module.__name__,))
            self.assertEqual(events, [])

        core.load((owner.module,))
        self.assertEqual(point("hi"), "<body(hi>ok)>")
        self.assertEqual(point("cut"), "owner_cut")

    def test_late_registration_late_seal_and_runtime_send_guard(self) -> None:
        """已载入非所有者动态补挂、载入后封口冲突及运行期 _send 均抛 HookSealed"""
        owner, other = Toy(), Toy()
        point = self.make_export(owner, "Late")
        core.seal(point, owner.module.__name__)
        self.addCleanup(core.unseal, point, owner.module.__name__)

        core.load((owner.module, other.module))
        with self.assertRaises(core.HookSealed):

            @other.input_hook(point)
            def late_in(text: str) -> tuple[str]:
                return (text,)

        with self.assertRaises(core.HookSealed):

            @other.output_hook(point)
            def late_out(res: str) -> str:
                return res

        self.assertEqual(
            core._hooks.loaded_modules_for(point.name), frozenset()
        )

        forged_in = other.own(lambda text: core.Intercept("forged"))
        forged_out = other.own(lambda res: f"forged:{res}")
        with mock.patch.dict(
            core._dispatch, {point.name: (((2, forged_in),), ())}
        ):
            with self.assertRaises(core.HookSealed):
                point("x")
        with mock.patch.dict(
            core._dispatch, {point.name: ((), ((2, forged_out),))}
        ):
            with self.assertRaises(core.HookSealed):
                point("x")

        point2 = self.make_export(owner, "LateSeal")

        @other.input_hook(point2)
        def existing_in(text: str) -> tuple[str]:
            return (text,)

        with self.assertRaises(core.HookSealed):
            core.seal(point2, owner.module.__name__)
        self.assertNotIn(point2.name, core._sealed)

    def test_unload_isolation_reload_reactivation_and_kernel_owner(
        self,
    ) -> None:
        """封口所有者卸载后不污染其他测试，重载恢复封口；内核自有封口在任意载入下生效"""
        owner, intruder = Toy(), Toy()
        core.seal(core.pick_next_action, owner.module.__name__)
        self.addCleanup(
            core.unseal, core.pick_next_action, owner.module.__name__
        )

        @intruder.input_hook(core.pick_next_action)
        def rogue_pick(who: str) -> tuple[str]:
            return (who,)

        with self.assertRaises(core.HookSealed):
            core.load((owner.module, intruder.module))

        core.unload()
        core.load((intruder.module,))
        core.reset_state(game(0, {"a": 0}))
        core.step()
        self.assertEqual(
            core.state().characters["a"].action.action_id, core.idle.name
        )

        with self.assertRaises(core.HookSealed):
            core.load((owner.module, intruder.module))

        kpoint = self.make_export(owner, "KernelOwned")
        core.seal(kpoint, core.__name__)
        self.addCleanup(core.unseal, kpoint, core.__name__)
        core.unload()
        intruder.output_hook(kpoint)(lambda s: s)
        with self.assertRaises(core.HookSealed):
            core.load((intruder.module,))

    def test_hook_table_modules_for_python_fallback_parity(self) -> None:
        """HookTable.modules_for / loaded_modules_for 在纯 Python 回退下与 Rust 一致"""
        from Script.Kernel import hooks as hooks_mod

        with mock.patch.object(hooks_mod, "_rust", None):
            table = HookTable()

            def in_a(x: int) -> tuple[int]:
                return (x,)

            def out_b(x: int) -> int:
                return x

            in_a.__module__ = "mod_a"
            out_b.__module__ = "mod_b"
            table.add_input("pt", in_a)
            table.add_output("pt", out_b)
            self.assertEqual(
                table.modules_for("pt"), frozenset({"mod_a", "mod_b"})
            )
            self.assertEqual(table.loaded_modules_for("pt"), frozenset())
            table.load(("core", "mod_a"))
            self.assertEqual(
                table.loaded_modules_for("pt"), frozenset({"mod_a"})
            )
