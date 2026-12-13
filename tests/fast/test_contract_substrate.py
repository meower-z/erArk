from __future__ import annotations

import itertools
import sys
from types import ModuleType
from typing import Any, cast

from Script.Kernel import contract, core, schema
from Script.Kernel.state import Action, ActionStatus, Character, GameState
from plugins.sampling import SamplingRng
from tests.fast.base import FastTestCase

_serial = itertools.count()


def _toy_module(prefix: str) -> ModuleType:
    mod = ModuleType(f"tests.fast.{prefix}_{next(_serial)}")
    sys.modules[mod.__name__] = mod
    return mod


def _fresh_game(clock: int = 10, chars: tuple[str, ...] = ("1",)) -> GameState:
    return GameState(
        clock,
        core.EMPTY_CHARACTERS.update(
            {
                who: Character(
                    Action(
                        who,
                        core.idle.name,
                        None,
                        clock,
                        0,
                        ActionStatus.FINISHED,
                        None,
                        True,
                    ),
                    core.EMPTY_DATA,
                )
                for who in chars
            }
        ),
        core.EMPTY_DATA,
    )


class ContractSubstrateTest(FastTestCase):
    def tearDown(self) -> None:
        contract.set_strict_watch(False)
        contract.mount_plugins(())
        super().tearDown()

    def test_plugin_declaration_has_zero_global_side_effects(self) -> None:
        """创建 Plugin 并声明字段、行动、事件、命令与索引时不污染全局内核与模式"""
        before_ver = schema.default_schema().version
        before_actions = set(core._actions)
        p = contract.Plugin("demo_zero")
        level = p.character_field(
            "level",
            contract.ValueKind.NUM,
            0,
            min_value=0,
            max_value=240 * contract.NUM_SCALE,
            scale=contract.NUM_SCALE,
        )
        p.global_field("flag", contract.ValueKind.BOOL, False)
        p.character_map("tags", contract.ValueKind.INT)
        p.action("eat", start=lambda view, act: view.set(level, 0, act.who))
        p.command("reset", lambda view, args: view.set(level, 0, args))
        p.event(
            "starve",
            watch=(level,),
            trigger=lambda tv: None,
            handler=lambda view, data: None,
        )
        p.index("hot", sources=(level,), build=lambda view: {})
        self.assertEqual(schema.default_schema().version, before_ver)
        self.assertEqual(set(core._actions), before_actions)
        self.assertNotIn("demo_zero.level", schema.default_schema().tables())

    def test_value_kind_rejects_bag_and_enforces_bounds(self) -> None:
        """契约字段拒绝 BAG 与非法边界，set 越界立即抛 ValueError"""
        p = contract.Plugin("bounds_demo")
        with self.assertRaises(TypeError):
            p.character_field("bad", cast(Any, schema.ColumnKind.BAG), None)
        meter = p.character_field(
            "meter", contract.ValueKind.INT, 10, min_value=0, max_value=100
        )
        with self.assertRaises(ValueError):
            contract.WriteHandle(core.World()).set(meter, 101, "1")
        with self.assertRaises(ValueError):
            contract.WriteHandle(core.World()).set(meter, -1, "1")
        with self.assertRaises(ValueError):
            p.character_field(
                "bad_range",
                contract.ValueKind.INT,
                5,
                min_value=10,
                max_value=2,
            )

    def test_synthetic_view_and_trigger_watch_guard(self) -> None:
        """SyntheticView 零内核启动测试处理器，TriggerView 无 rng 且拦截未声明读取"""
        p = contract.Plugin("synth_demo")
        hp = p.character_field(
            "hp", contract.ValueKind.INT, 50, min_value=0, max_value=100
        )
        score = p.global_field("score", contract.ValueKind.INT, 0)
        bag = p.character_map("items", contract.ValueKind.INT)
        idx = p.index("rank", sources=(hp,), build=lambda v: {"top": "1"})

        sv = contract.SyntheticView(
            clock=120,
            sub=2,
            save_seed=42,
            plugin_id=p.id,
            characters={"1": {hp: 80, bag: {"apple": 3}}},
            globals_={score: 7},
            indexes={idx: {"top": "1"}},
        )
        self.assertEqual(sv.clock, 120)
        self.assertEqual(sv.get(hp, "1"), 80)
        self.assertEqual(sv.get(score), 7)
        self.assertEqual(sv.map(bag, "1")["apple"], 3)
        self.assertEqual(sv.lookup(idx, "top"), "1")
        with self.assertRaises(contract.ReadOnlyViolationError):
            cast(Any, sv).extra = 1

        tv = sv.as_trigger(watch=(hp,), strict_watch=True)
        self.assertFalse(hasattr(tv, "rng"))
        self.assertEqual(tv.get(hp, "1"), 80)
        with self.assertRaises(contract.UndeclaredWatchError):
            _ = tv.clock
        with self.assertRaises(contract.UndeclaredWatchError):
            tv.get(score)
        with self.assertRaises(contract.UndeclaredWatchError):
            tv.lookup(idx, "top")

    def test_live_handle_observes_earlier_hooks(self) -> None:
        p = contract.Plugin("boundary_demo")
        val = p.character_field("val", contract.ValueKind.INT, 10)
        idx = p.index(
            "by_val",
            sources=(val,),
            build=lambda v: {w: v.get(val, w) for w in v.characters()},
        )
        observed: dict[str, Any] = {}
        held_views: list[contract.WriteHandle] = []

        def start_act(view: contract.WriteHandle, act: Action) -> None:
            observed["val"] = view.get(val, act.who)
            observed["act_id"] = view.action(act.who).action_id
            observed["idx"] = view.lookup(idx, act.who)
            held_views.append(view)
            view.set(val, 99, act.who)

        p.action("probe", start=start_act)
        toy = _toy_module("outer_mutate")

        def pick_probe(who: str) -> core.Intercept[Action]:
            return core.Intercept(
                Action(who, "boundary_demo.probe", None, core.clock(), 10)
            )

        def outer_mutate(act: Action) -> tuple[Action]:
            w = core.world()
            w.set_table(act.who, val.key, 777)
            w.set_index(idx.key, {act.who: 777})
            return (act,)

        pick_probe.__module__ = toy.__name__
        outer_mutate.__module__ = toy.__name__
        core.input_hook(core.pick_next_action)(pick_probe)
        core.input_hook(core.start_action)(outer_mutate)

        core.load((toy,))
        contract.mount_plugins((p,))
        core.reset_state(_fresh_game(clock=20, chars=("1",)))
        core.world().set_table("1", val.key, 15)
        contract.refresh_indexes(core.world(), force_rebuild=True)

        core.step()
        self.assertEqual(observed["val"], 777)
        self.assertEqual(observed["act_id"], "boundary_demo.probe")
        self.assertEqual(observed["idx"], 777)
        self.assertEqual(core.world().get_table("1", val.key), 99)
        self.assertEqual(
            core.world().get_index(idx.key), core.frozen_data({"1": 99})
        )
        with self.assertRaises(contract.StaleViewError):
            _ = held_views[0].clock

    def test_immediate_writes_clamp_per_call(self) -> None:
        p1 = contract.Plugin("alpha")
        p2 = contract.Plugin("beta")
        meter = p1.character_field(
            "meter", contract.ValueKind.INT, 5, min_value=0, max_value=10
        )
        note = p1.character_field("note", contract.ValueKind.INT, 0)
        mp = p1.character_map("bag", contract.ValueKind.INT)
        contract.mount_plugins((p1, p2))
        core.reset_state(_fresh_game(clock=0, chars=("1",)))
        w = core.world()

        handle = contract.WriteHandle(w, plugin_id=p2.id)
        reader = handle.read_for_plugin(p1.id)
        for name in ("set", "add", "put", "delete", "interrupt"):
            self.assertFalse(hasattr(reader, name))
        handle.add(meter, 8, "1")
        self.assertEqual(reader.get(meter, "1"), 10)
        handle.add(meter, -3, "1")
        self.assertEqual(handle.get(meter, "1"), 7)
        handle.set(note, 42, "1")
        handle.set(note, 7, "1")
        self.assertEqual(reader.get(note, "1"), 7)
        handle.put(mp, "k", 1, "1")
        handle.put(mp, "k", 2, "1")
        self.assertEqual(reader.map(mp, "1")["k"], 2)
        handle.delete(mp, "k", "1")
        self.assertNotIn("k", reader.map(mp, "1"))
        with self.assertRaises(TypeError):
            handle.set(note, 0)
        with self.assertRaises(ValueError):
            handle.set(meter, 11, "1")
        self.assertEqual(reader.get(note, "1"), 7)

    def test_time_hooks_see_writes_and_triggers_are_read_only(self) -> None:
        first = contract.Plugin("first")
        second = contract.Plugin("second")
        flag = first.global_field("flag", contract.ValueKind.INT, 0)
        seen: list[core.JSON] = []

        def trigger(view: contract.TriggerView) -> bool | None:
            self.assertFalse(hasattr(view, "set"))
            return True if view.get(flag) == 2 else None

        first.on_time_elapse(lambda handle, start, end: handle.set(flag, 1))

        def observe(handle: contract.WriteHandle, start: int, end: int) -> None:
            seen.append(handle.get(flag))
            handle.add(flag, 1)

        second.on_time_elapse(observe)
        first.event(
            "clean",
            watch=(flag,),
            trigger=trigger,
            handler=lambda handle, data: handle.set(flag, 3),
        )
        core.load(())
        contract.mount_plugins((first, second))
        core.reset_state(_fresh_game())
        core.step()
        core.step()
        self.assertEqual(seen, [1])
        core.step()
        self.assertEqual(core.world().get_table(None, flag.key), 3)

    def test_derived_index_parity_on_commit_and_undo(self) -> None:
        """派生索引增量更新与 build 规范等价，且投机与步回滚后索引完整复原"""
        p = contract.Plugin("idx_demo")
        lvl = p.character_field("lvl", contract.ValueKind.INT, 0)

        def build_sum(view: contract.BaseView) -> int:
            total = 0
            for w in view.characters():
                cur = view.get(lvl, w)
                assert isinstance(cur, int)
                total += cur
            return total

        def update_sum(
            view: contract.BaseView, prev: Any, changed: frozenset[Any]
        ) -> int:
            return build_sum(view)

        idx = p.index(
            "total", sources=(lvl,), build=build_sum, update=update_sum
        )
        p.command("bump", lambda view, args: view.add(lvl, args[1], args[0]))
        core.load(())
        contract.mount_plugins((p,))
        core.reset_state(_fresh_game(chars=("1", "2")))
        contract.refresh_indexes(core.world(), force_rebuild=True)

        contract.run_command("idx_demo.bump", ("1", 4))
        self.assertEqual(core.world().get_index(idx.key), 4)
        contract.verify_index_parity(core.world())

        with core.world().speculate() as sw:
            contract.WriteHandle(sw).add(lvl, 6, "2")
            contract.refresh_indexes(sw, frozenset({("c", "2", lvl.key)}))
            self.assertEqual(sw.get_index(idx.key), 10)
        self.assertEqual(core.world().get_index(idx.key), 4)
        contract.verify_index_parity(core.world())

    def test_command_runs_only_at_stationary_boundary(self) -> None:
        """零耗时管理命令在静止边界生效且不改行动槽，结算期内调用报错"""
        p = contract.Plugin("cmd_demo")
        gold = p.global_field("gold", contract.ValueKind.INT, 10)
        p.command("spend", lambda view, amt: view.add(gold, -amt))

        def bad_start(view: contract.WriteHandle, act: Action) -> None:
            contract.run_command("cmd_demo.spend", 1)

        p.action("bad_call", start=bad_start)
        toy = _toy_module("cmd_settle")

        def pick_bad(who: str) -> core.Intercept[Action]:
            return core.Intercept(
                Action(who, "cmd_demo.bad_call", None, core.clock(), 5)
            )

        pick_bad.__module__ = toy.__name__
        core.input_hook(core.pick_next_action)(pick_bad)
        core.load((toy,))
        contract.mount_plugins((p,))
        core.reset_state(_fresh_game(clock=5, chars=("1",)))

        contract.run_command("cmd_demo.spend", 3)
        self.assertEqual(core.world().get_table(None, gold.key), 7)
        self.assertEqual(core.world().action("1").action_id, core.idle.name)
        with self.assertRaises(RuntimeError):
            core.step()
        self.assertEqual(core.world().get_table(None, gold.key), 7)

    def test_keyed_rng_isolation_and_sampling_parity(self) -> None:
        """键控 RNG 按元键确定性隔离、命中固定黄金序列并与 SamplingRng 逐位一致"""
        r1 = contract.KeyedRng.derived(99, 120, 1, "hunger", "jitter", "1")
        r2 = contract.KeyedRng.derived(99, 120, 1, "hunger", "jitter", "1")
        r_other = contract.KeyedRng.derived(
            99, 120, 1, "canteen", "jitter", "1"
        )
        self.assertEqual(r1.seed, 8965983935590368235)
        self.assertEqual(r1.seed, r2.seed)
        self.assertEqual(r1.next_u64(), 12543906902400854067)
        self.assertEqual(r2.next_u64(), 12543906902400854067)
        fresh_a = contract.KeyedRng(r1.seed)
        fresh_ref = SamplingRng(r1.seed)
        seq_a = [fresh_a.randint(80, 120) for _ in range(5)]
        seq_ref = [fresh_ref.randint(80, 120) for _ in range(5)]
        self.assertEqual(seq_a, [86, 83, 85, 81, 94])
        self.assertEqual(seq_a, seq_ref)
        self.assertNotEqual(r1.seed, r_other.seed)

    def test_field_preserves_explicit_none_against_default(self) -> None:
        p = contract.Plugin("none_demo")
        extra_time = p.global_field("t", contract.ValueKind.TIME, 42)
        absent_time = p.global_field("absent_t", contract.ValueKind.TIME, 42)
        core.load(())
        core.reset_state(_fresh_game())
        w = core.world()
        w.set_table(None, extra_time.key, None)
        reader = contract.ReadView(w)
        self.assertIsNone(reader.get(extra_time))
        self.assertEqual(reader.get(absent_time), 42)

    def test_strict_watch_runtime(self) -> None:
        p = contract.Plugin("guard_demo")
        a = p.global_field("a", contract.ValueKind.INT, 0)
        b = p.global_field("b", contract.ValueKind.INT, 0)
        p.event(
            "sneaky",
            watch=(a,),
            trigger=lambda tv: tv.get(b),
            handler=lambda view, data: None,
        )
        core.load(())
        contract.mount_plugins((p,))
        contract.set_strict_watch(True)
        core.reset_state(_fresh_game())
        with self.assertRaises(contract.UndeclaredWatchError):
            core.step()
