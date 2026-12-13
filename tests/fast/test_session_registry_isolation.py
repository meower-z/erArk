"""
每局注册表重建与跨会话隔离测试
==============================
验证 core._activate_plugins 在载入、卸载、重载与 on_load 失败回滚时原地重建全部跨会话注册表：
BodyTable、ActionTable（ends <= actions）、活跃 EventTable.specs、derived_registry（卸载即清重建器）、
edits._named、starts._checks、starts._register_action 归属传播与 backend_load_order 覆盖。
"""

import os
from collections.abc import Mapping

from immutables import Map

from Script.Core import constant
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import (
    activity,
    room_interaction,
    roster,
    scene_state,
    waiting_talk,
)
from Script.Modules.gameplay_resolution import (
    actions,
    derived_registry,
    edits,
    hidden_sex_service,
    intent,
    locker_service,
    starts,
)
from Script.Modules.save_load import kernel_state
from tests.fast.kernel_toys import KernelTestCase, Toy, game


def _tag(toy: Toy) -> str:
    return toy.module.__name__.rsplit("_", 1)[-1]


def _registry_refs() -> tuple[object, ...]:
    return (
        core._bodies,
        core._hook_only,
        core._actions,
        core._ends,
        core._event_specs,
        derived_registry._derived,
        edits._named,
        starts._checks,
    )


class SessionRegistryIsolationTest(KernelTestCase):
    """验证所有跨会话注册表按当前会话已载入插件原地重建并阻断未载入插件执行"""

    def test_unloaded_export_and_forged_notice_fail_fast_without_hooks(
        self,
    ) -> None:
        """卸载本体所有者后，导出调用与伪造 Notice 在 _send 快速失败，且不触发其余插件上的拦截钩子"""
        owner, watcher = Toy(), Toy()
        runs: list[str] = []

        @core.export(owner.name("Point"))
        @owner.own
        def point(val: str) -> str:
            runs.append(f"body:{val}")
            return f"ok:{val}"

        @core.hook_only(owner.name("Port"))
        @owner.own
        def port(val: str) -> None:
            runs.append(f"port:{val}")

        watcher.input_hook(point)(
            lambda v: (runs.append(f"hp:{v}"), core.Intercept(f"cut:{v}"))[1]
        )
        watcher.input_hook(port)(
            lambda v: (runs.append(f"hn:{v}"), core.Intercept(None))[1]
        )
        emit = watcher.action("EmitForged")(
            lambda _a: (core.Notice(port, ("ping",)),)
        )
        watcher.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(emit, who, 1))
        )

        self.start(game(0, {"a": 0}), owner, watcher)
        self.assertEqual(point("1"), "cut:1")
        core.step()
        self.assertEqual(runs, ["hp:1", "hn:ping"])

        runs.clear()
        core.load((watcher.module,))
        for call in (
            lambda: point("2"),
            lambda: core.Export[str, None](port.name)("2"),
        ):
            with self.assertRaisesRegex(RuntimeError, "not active"):
                call()
        core.reset_state(game(0, {"a": 0}))
        with self.assertRaisesRegex(RuntimeError, "not active"):
            core.step()
        self.assertEqual(runs, [])

        core.load((owner.module, watcher.module))
        core.reset_state(game(0, {"a": 0}))
        self.assertEqual(point("3"), "cut:3")
        core.step()
        self.assertEqual(runs, ["hp:3", "hn:ping"])

    def test_action_and_end_isolation_enforces_ends_subset_actions(
        self,
    ) -> None:
        """卸载行动或其结束所有者后强制 ends <= actions，伪造行动、结束与 Notice 均无法执行"""
        act_mod, end_mod = Toy(), Toy()
        runs: list[str] = []
        refs = _registry_refs()[:4]

        solo = act_mod.action("Solo")(lambda a: runs.append(f"s:{a.who}") or ())
        core.action_end(solo)(
            act_mod.own(lambda a: runs.append(f"se:{a.who}") or ())
        )
        split = act_mod.action("Split")(
            lambda a: runs.append(f"sp:{a.who}") or ()
        )
        split_end = core.action_end(split)(
            end_mod.own(lambda a: runs.append(f"spe:{a.who}") or ())
        )

        core.load((act_mod.module, end_mod.module))
        self.assertEqual(
            tuple(id(x) for x in _registry_refs()[:4]),
            tuple(id(x) for x in refs),
        )
        self.assertTrue(core._ends <= core._actions)
        self.assertTrue({solo.name, split.name} <= core._ends)

        core.load((act_mod.module,))
        self.assertTrue(core._ends <= core._actions)
        self.assertIn(solo.name, core._ends)
        self.assertIn(split.name, core._actions)
        self.assertNotIn(split.name, core._ends)
        self.assertNotIn(split_end.name, core._bodies)
        self.assertFalse(core.has_end(core.Action("a", split.name, None, 0, 1)))

        core.load((end_mod.module,))
        self.assertTrue(core._ends <= core._actions)
        self.assertFalse({solo.name, split.name} & core._actions)
        self.assertNotIn(split.name, core._ends)
        self.assertNotIn(split_end.name, core._bodies)

        forged = core.Action("a", split.name, None, 0, 1)
        forged_state = core.GameState(0, Map({"a": core.Character(forged)}))
        for msg, call in (
            ("not a registered action", lambda: core.reset_state(forged_state)),
            (
                "not a registered action",
                lambda: core._loop_calls(core.start_action, forged),
            ),
            (
                "has no active end",
                lambda: core._loop_calls(core.end_action, forged),
            ),
            ("not active", lambda: core._loop_calls(split_end, forged)),
        ):
            with self.assertRaisesRegex(RuntimeError, msg):
                call()
        self.assertEqual(runs, [])

        core.load((act_mod.module, end_mod.module))
        self.assertIn(split.name, core._ends)
        self.assertIn(split_end.name, core._bodies)

    def test_unloaded_event_specs_and_forged_trigger_blocked(self) -> None:
        """EventTable.specs 仅保留活跃事件；卸载后伪造触发器求值与事件回调均快速失败"""
        owner, helper = Toy(), Toy()
        calls: list[str] = []
        specs_ref = core._event_specs

        def trigger_fn(v: core.ReadOnlyWorldView) -> str | None:
            calls.append("trigger")
            return "hit" if v.get_table(None, "go") else None

        @core.event(owner.name("Ev"), trigger_fn)
        @owner.own
        def on_ev(_d: str) -> core.Effects:
            calls.append("handler")
            return (core.StateChange(None, "go", True, False),)

        forge_ev = helper.action("ForgeEv")(
            lambda _a: (
                core.Notice(core.HookOnly[str, None](on_ev.name), ("forged",)),
            )
        )
        helper.input_hook(core.pick_next_action)(
            lambda who: core.Intercept(core.new_action(forge_ev, who, 1))
        )

        self.start(
            core.with_value(game(0, {"a": 5}), None, "go", True), owner, helper
        )
        self.assertIs(core._event_specs, specs_ref)
        self.assertIn(on_ev.name, core._event_specs)
        core.step()
        self.assertEqual(calls, ["trigger", "handler", "trigger"])

        calls.clear()
        core.load((helper.module,))
        self.assertIs(core._event_specs, specs_ref)
        self.assertNotIn(on_ev.name, core._events)
        self.assertNotIn(on_ev.name, core._event_specs)
        self.assertFalse(
            {on_ev.name, f"{on_ev.name}.trigger"} & core._bodies.keys()
        )
        with self.assertRaisesRegex(RuntimeError, "not active"):
            core._trigger(on_ev.name, core.world())
        core.reset_state(game(0, {"a": 0}))
        with self.assertRaisesRegex(RuntimeError, "not active"):
            core.step()
        self.assertEqual(calls, [])

        core.load((owner.module,))
        self.assertIn(on_ev.name, core._event_specs)
        core.reset_state(core.with_value(game(0, {"a": 5}), None, "go", True))
        core.step()
        self.assertEqual(calls, ["trigger", "handler", "trigger"])

    def test_edits_starts_checks_and_starter_ownership_isolation(
        self,
    ) -> None:
        """具名编辑、行动前复查与 starts.starter 起止按归属模块隔离，卸后伪造均不可执行"""
        plug = Toy()
        runs: list[str] = []
        named_ref, checks_ref = edits._named, starts._checks
        edit_name = plug.name("edit")
        plain_kind, after_kind = f"iso_p_{_tag(plug)}", f"iso_a_{_tag(plug)}"
        plain_id, after_id = (
            intent.KIND_PREFIX + plain_kind,
            intent.KIND_PREFIX + after_kind,
        )

        @edits.edit(edit_name)
        @plug.own
        def apply_edit(who: int, args: Mapping[str, core.JSON]) -> None:
            runs.append(f"edit:{who}:{args.get('v')}")

        starts.starter(plain_kind)(
            plug.own(lambda w, _c: runs.append(f"p:{w}"))
        )
        starts.starter(
            after_kind, after_end=lambda w, _a: runs.append(f"ae:{w}")
        )(plug.own(lambda w, _c: runs.append(f"a:{w}")))
        starts.check(plain_kind)(
            plug.own(lambda w, _c: runs.append(f"chk:{w}") or None)
        )

        core.load((edits, starts, plug.module))
        self.assertIs(edits._named, named_ref)
        self.assertIs(starts._checks, checks_ref)
        self.assertIn(edit_name, edits._named)
        self.assertIn(plain_id, starts._checks)
        self.assertIs(core._bodies[f"{plain_id}.end"], actions.wrap_up)
        self.assertTrue({plain_id, after_id} <= core._ends)

        core.reset_state(game(0, {"0": 0}))
        edit_act = edits.edit_action("ui", name=edit_name, args={"v": 7})
        plain_act = intent.behavior_action(
            0, {"behavior_id": constant.Behavior.WAIT, "minutes": 1}, plain_kind
        )
        core._loop_calls(core.start_action, edit_act)
        starts.recheck(plain_act)
        self.assertEqual(runs, ["edit:0:7", "chk:0"])

        runs.clear()
        core.load((edits, starts))
        self.assertIs(edits._named, named_ref)
        self.assertIs(starts._checks, checks_ref)
        self.assertNotIn(edit_name, edits._named)
        self.assertNotIn(plain_id, starts._checks)
        for aid in (plain_id, after_id):
            self.assertNotIn(aid, core._actions)
            self.assertNotIn(aid, core._ends)
            self.assertNotIn(f"{aid}.end", core._bodies)
        for msg, call in (
            (
                "not active",
                lambda: core._loop_calls(core.start_action, edit_act),
            ),
            (
                "not a registered action",
                lambda: core._loop_calls(core.start_action, plain_act),
            ),
            (
                "has no active end",
                lambda: core._loop_calls(core.end_action, plain_act),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, msg):
                call()
        self.assertEqual(starts.recheck(plain_act), (plain_act,))
        self.assertEqual(runs, [])

        core.load((edits, starts, plug.module))
        self.assertIn(edit_name, edits._named)
        self.assertIn(plain_id, starts._checks)
        self.assertTrue({plain_id, after_id} <= core._ends)

    def test_derived_registry_isolation_and_unload_cleanup(self) -> None:
        """派生重建按插件载入序重编，卸载后立即移除重建器并清理索引，无 rebuild 且缺 owner 时报错"""
        with self.assertRaises(ValueError):
            derived_registry.register_derived("missing.owner")
        plug_a, plug_b = Toy(), Toy()
        rebuilds: list[str] = []
        derived_ref = derived_registry._derived
        key_a, key_b, key_tag = (
            plug_a.name("a"),
            plug_b.name("b"),
            plug_a.name("tag"),
        )

        derived_registry.register_derived(
            key_b,
            plug_b.own(
                lambda w: (rebuilds.append("b"), w.set_index(key_b, 2))[1]
            ),
        )
        derived_registry.register_derived(
            key_a,
            plug_a.own(
                lambda w: (rebuilds.append("a"), w.set_index(key_a, 1))[1]
            ),
        )
        derived_registry.register_derived(key_tag, owner=plug_a.module.__name__)
        self.assertNotIn(key_a, derived_registry._derived)

        core.load((plug_a.module, plug_b.module))
        self.assertIs(derived_registry._derived, derived_ref)
        self.assertIs(kernel_state._derived, derived_ref)
        self.assertTrue(
            {key_a, key_b, key_tag} <= derived_registry.derived_keys()
        )
        derived_registry.rebuild_world(core.world())
        self.assertEqual(rebuilds, ["a", "b"])

        rebuilds.clear()
        core.load((plug_b.module, plug_a.module))
        derived_registry.rebuild_world(core.world())
        self.assertEqual(rebuilds, ["b", "a"])

        rebuilds.clear()
        core.unload()
        self.assertEqual(derived_registry.derived_keys(), frozenset())
        derived_registry.rebuild_world(core.world())
        self.assertEqual(rebuilds, [])

        core.load((roster, scene_state, room_interaction, waiting_talk))
        room_a, room_b = ("中枢", "博士房间"), ("中枢", "走廊")
        core.reset_state(
            game(
                10,
                {"0": 20, "1": 20},
                {
                    "0": {activity.POSITION: room_a},
                    "1": {activity.POSITION: room_a},
                },
            )
        )
        derived_registry.rebuild_world(core.world())
        self.assertIsNotNone(core.world().get_index(scene_state.BY_ROOM))

        core.load((roster, room_interaction, waiting_talk))
        self.assertNotIn(scene_state.BY_ROOM, derived_registry._derived)
        self.assertIsNone(core.world().get_index(scene_state.BY_ROOM))
        self.assertIsNone(core.world().get_index(scene_state.CHAR_ROOM))
        derived_registry.rebuild_world(core.world())
        self.assertIsNone(core.world().get_index(scene_state.BY_ROOM))
        decoded = kernel_state.decode_world(
            kernel_state.encode(core.world()), tagged=True
        )
        self.assertIsNone(decoded.get_index(scene_state.BY_ROOM))
        self.assertIsNone(decoded.get_index(scene_state.CHAR_ROOM))
        self.assertIsNotNone(decoded.get_index(room_interaction.INDEX))

        core.world().set_table("1", activity.POSITION, room_b)
        self.assertEqual(
            set(scene_state.occupants_view(os.sep.join(room_b))), {1}
        )
        self.assertEqual(
            set(scene_state.occupants_view(os.sep.join(room_a))), {0}
        )

        core.unload()
        self.assertEqual(derived_registry.derived_keys(), frozenset())
        for idx in (
            roster.ACTIVE_INDEX,
            waiting_talk.INDEX,
            room_interaction.INDEX,
            room_interaction.LOCATIONS,
        ):
            self.assertIsNone(core.world().get_index(idx))
        derived_registry.rebuild_world(core.world())
        self.assertIsNone(core.world().get_index(roster.ACTIVE_INDEX))
        self.assertIsNone(core.world().get_index(waiting_talk.INDEX))

    def test_on_load_failure_rolls_back_every_registry_in_place(self) -> None:
        """任一入场插件 on_load 失败时，全部内核与模块注册表原地回滚到保留集合且无残留"""
        base, arr1, arr2 = Toy(), Toy(), Toy()
        log: list[str] = []
        refs = _registry_refs()

        base_pt = core.export(base.name("Pt"))(base.own(lambda: "base"))
        pts, acts, evs, ed_names, kinds, keys = [], [], [], [], [], []
        for idx, mod in enumerate((arr1, arr2), 1):
            pts.append(core.export(mod.name("Pt"))(mod.own(lambda: "x")))
            act = mod.action("Act")(lambda _a: ())
            core.action_end(act)(mod.own(lambda _a: ()))
            acts.append(act)
            evs.append(mod.event("Ev", lambda _v: None)(lambda _d: ()))
            en = mod.name("edit")
            edits.edit(en)(mod.own(lambda _w, _a: None))
            ed_names.append(en)
            k = f"rb{idx}_{_tag(mod)}"
            starts.check(k)(mod.own(lambda _w, _c: None))
            kinds.append(intent.KIND_PREFIX + k)
            dk = mod.name("idx")
            derived_registry.register_derived(dk, mod.own(lambda _w: None))
            keys.append(dk)

        arr1.on_load(lambda: log.append("arr1_load"))
        arr1.on_unload(lambda: log.append("arr1_unload"))

        @arr2.on_load
        def fail_load() -> None:
            log.append("arr2_load")
            raise RuntimeError("arr2 boom")

        core.load((edits, starts, base.module))
        with self.assertRaisesRegex(RuntimeError, "arr2 boom"):
            core.load((edits, starts, base.module, arr1.module, arr2.module))

        self.assertEqual(log, ["arr1_load", "arr2_load", "arr1_unload"])
        self.assertEqual(
            core.loaded_plugins(),
            (edits.__name__, starts.__name__, base.module.__name__),
        )
        self.assertEqual(
            tuple(id(x) for x in _registry_refs()),
            tuple(id(x) for x in refs),
        )
        self.assertEqual(base_pt(), "base")
        for pt in pts:
            with self.assertRaisesRegex(RuntimeError, "not active"):
                pt()
        for act_h in acts:
            self.assertNotIn(act_h.name, core._actions)
            self.assertNotIn(act_h.name, core._ends)
        for ev_h in evs:
            self.assertNotIn(ev_h.name, core._events)
            self.assertNotIn(ev_h.name, core._event_specs)
        for en in ed_names:
            self.assertNotIn(en, edits._named)
        for k in kinds:
            self.assertNotIn(k, starts._checks)
        for dk in keys:
            self.assertNotIn(dk, derived_registry._derived)

    def test_backend_load_order_activates_and_unloads_services(self) -> None:
        """BACKEND_LOAD_ORDER 包含 locker_service 与 hidden_sex_service，卸载后两者注册全部停用"""
        discovery_id = intent.KIND_PREFIX + hidden_sex_service.DISCOVERY
        core.load(backend_load_order.BACKEND_LOAD_ORDER)
        self.assertIn(locker_service.SHOOT_EDIT, edits._named)
        self.assertIn(discovery_id, core._actions)
        self.assertIn(discovery_id, core._ends)

        core.unload()
        self.assertNotIn(locker_service.SHOOT_EDIT, edits._named)
        self.assertNotIn(discovery_id, core._actions)
        self.assertNotIn(discovery_id, core._ends)

    def test_on_activate_sync_error_not_retained_and_loaded_plugins_fresh(
        self,
    ) -> None:
        """首次同步抛错的 on_activate 回调不会被保留；激活回调内可见新 loaded_plugins"""
        plug = Toy()
        seen: list[tuple[str, ...]] = []

        def broken(_plugins: tuple[str, ...]) -> None:
            raise RuntimeError("bad activate")

        def observe(_plugins: tuple[str, ...]) -> None:
            seen.append(core.loaded_plugins())

        with self.assertRaisesRegex(RuntimeError, "bad activate"):
            core.on_activate(broken)
        core.on_activate(observe)
        self.addCleanup(core._lifecycle._on_activate.remove, observe)
        core.load((plug.module,))
        self.assertEqual(seen[-1], (plug.module.__name__,))
