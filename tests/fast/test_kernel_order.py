# -*- coding: UTF-8 -*-
"""
同一分钟里的结算顺序：一步只结算一件事，core.instant() 给出 (分钟, 序号)
========================================

- 两个角色同一分钟行动结束：角色键字典序在前的先选行动并在同一步开始，下一步后者才在前者开始后的状态上选。
- 平手顺序就是角色键的字符串字典序，与构造顺序无关；时钟走动后序号回到 0。
- 同样的起点跑两遍，顺序一样。
"""

from Script.Kernel import contract, core
from tests.fast.kernel_toys import KernelTestCase, Toy, game

type Log = list[tuple[str, str, tuple[int, int]]]


class SameMinuteOrderTest(KernelTestCase):
    """同一分钟里选行动与行动开始的顺序"""

    def run_steps(self, ends: dict[str, int], steps: int) -> Log:
        """
        两个玩具角色在第 10 分钟同时结束，每次选 1 分钟的 Work，记下每次选与开始
        Keyword arguments:
        ends -- 角色键到行动结束的分钟，按名单顺序
        steps -- 跑几步
        Return arguments:
        Log -- (种类, 角色, instant()) 的列表
        """
        toy = Toy()
        log: Log = []
        self.seen: dict[str, core.Action] = {}
        self.work_name = toy.name("Work")

        @toy.action("Work")
        def work(act: core.Action) -> core.Effects:
            return ()

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            log.append(("pick", who, core.instant()))
            for other, c in core.world().snapshot().characters.items():
                self.seen.setdefault(f"{who} sees {other}", c.action)
            return core.Intercept(core.new_action(work, who, 1))

        @toy.input_hook(core.start_action)
        def start(act: core.Action) -> tuple[core.Action]:
            log.append(("start", act.who, core.instant()))
            return (act,)

        @toy.input_hook(core.time_elapse)
        def elapse(begin: int, end: int) -> tuple[int, int]:
            log.append(("elapse", "", core.instant()))
            return (begin, end)

        self.start(game(10, ends), toy)
        for _ in range(steps):
            core.step()
        return log

    def test_first_in_roster_picks_and_starts_first(self) -> None:
        """A 在 (10,0) 选并开始，B 在 (10,1) 在 A 开始后的状态上选，然后时间流逝，到 11 分序号回 0"""
        log = self.run_steps({"A": 10, "B": 10}, 4)
        self.assertEqual(
            log,
            [
                ("pick", "A", (10, 0)),
                ("start", "A", (10, 0)),
                ("pick", "B", (10, 1)),
                ("start", "B", (10, 1)),
                ("elapse", "", (11, 0)),
                ("pick", "A", (11, 1)),
                ("start", "A", (11, 1)),
            ],
        )
        a_at_b_pick = self.seen["B sees A"]
        self.assertEqual(
            (a_at_b_pick.action_id, a_at_b_pick.start), (self.work_name, 10)
        )

    def test_char_key_lex_order_decides(self) -> None:
        """构造顺序把 B 放在 A 前时仍按角色键字符串字典序先选 A"""
        log = self.run_steps({"B": 10, "A": 10}, 2)
        self.assertEqual(
            [entry[:2] for entry in log],
            [("pick", "A"), ("start", "A"), ("pick", "B"), ("start", "B")],
        )

    def test_same_start_same_order(self) -> None:
        """同样的起点跑两遍，记录一样"""
        first = self.run_steps({"A": 10, "B": 10}, 5)
        self.assertEqual(self.run_steps({"A": 10, "B": 10}, 5), first)


class AdvanceClockSubStepTest(KernelTestCase):
    """验证 advance_clock 在时钟推进、同刻后续步与零分钟流逝时的子步一致性"""

    def tearDown(self) -> None:
        contract.mount_plugins(())
        super().tearDown()

    def test_advance_clock_resets_sub_for_time_elapse_view_and_index(
        self,
    ) -> None:
        """时钟推进后 time_elapse、契约 View 与监听时钟的派生索引都看到 (new_clock, 0)"""
        toy = Toy()
        clamp_seen: list[tuple[tuple[int, int], int]] = []
        elapse_seen: list[tuple[tuple[int, int], int, int, int, int]] = []
        index_seen: list[tuple[int, int]] = []

        plugin = contract.Plugin("clock_sub_probe")

        def build_clock_snap(view: contract.BaseView) -> tuple[int, int]:
            index_seen.append((view.clock, view.sub))
            return (view.clock, view.sub)

        plugin.index(
            "clock_snap",
            sources=(contract.CLOCK,),
            build=build_clock_snap,
        )

        @plugin.on_time_elapse
        def on_elapse(view: contract.WriteHandle, start: int, end: int) -> None:
            elapse_seen.append(
                (
                    core.instant(),
                    core.world().sub,
                    core.read_only_world().sub,
                    view.clock,
                    view.sub,
                )
            )

        @toy.input_hook(core.clamp_time_elapse)
        def spy_clamp(start: int, end: int) -> tuple[int, int]:
            clamp_seen.append((core.instant(), core.world().sub))
            return (start, end)

        self.start(game(10, {"A": 10, "B": 10}), toy)
        contract.mount_plugins((plugin,))
        core.step()
        core.step()
        self.assertEqual(core.instant(), (10, 2))
        self.assertEqual(core.world().sub, 2)
        index_seen.clear()

        core.step()
        self.assertEqual(clamp_seen, [((10, 2), 2)])
        self.assertEqual(index_seen, [(11, 0)])
        self.assertEqual(elapse_seen, [((11, 0), 0, 0, 11, 0)])
        self.assertEqual(core.instant(), (11, 1))
        self.assertEqual(core.world().sub, 1)

    def test_time_elapse_keyed_rng_isolated_from_prior_minute_substeps(
        self,
    ) -> None:
        """上一分钟内的额外角色行动或无关插件事件不改变下一时间流逝步的 view.sub 与键控随机数"""

        def run_case(
            ends: dict[str, int], *, with_extra_event: bool
        ) -> tuple[int, tuple[int, int, int]]:
            toy = Toy()
            pre_sub: list[int] = []
            rolls: list[tuple[int, int, int]] = []

            roller = contract.Plugin("rng_probe")

            @roller.on_time_elapse
            def on_elapse(
                view: contract.WriteHandle, start: int, end: int
            ) -> None:
                val = view.rng("jitter", "A").randint(0, 100000)
                rolls.append((view.clock, view.sub, val))

            plugins: list[contract.Plugin] = [roller]
            if with_extra_event:
                extra = contract.Plugin("unrelated_event_probe")
                fired = extra.global_field(
                    "fired", contract.ValueKind.BOOL, False
                )

                def on_ping(view: contract.WriteHandle, data: object) -> None:
                    view.set(fired, True)

                extra.event(
                    "ping",
                    watch=(fired,),
                    trigger=lambda v: None if v.get(fired) else True,
                    handler=on_ping,
                )

                plugins.append(extra)

            @toy.input_hook(core.clamp_time_elapse)
            def spy_clamp(start: int, end: int) -> tuple[int, int]:
                pre_sub.append(core.instant()[1])
                return (start, end)

            seed_state = core.with_value(
                game(100, ends), None, contract.SAVE_SEED_KEY, 7777
            )
            self.start(seed_state, toy)
            contract.mount_plugins(tuple(plugins))
            while not rolls:
                core.step()
            contract.mount_plugins(())
            self.assertEqual(len(pre_sub), 1)
            self.assertEqual(len(rolls), 1)
            return pre_sub[0], rolls[0]

        sub_base, roll_base = run_case({"A": 100}, with_extra_event=False)
        sub_npc, roll_npc = run_case(
            {"A": 100, "B": 100}, with_extra_event=False
        )
        sub_evt, roll_evt = run_case({"A": 100}, with_extra_event=True)

        self.assertEqual((sub_base, sub_npc, sub_evt), (1, 2, 2))
        self.assertEqual(roll_base[:2], (101, 0))
        self.assertEqual(roll_npc, roll_base)
        self.assertEqual(roll_evt, roll_base)

    def test_zero_minute_time_elapse_preserves_sub_and_increments_on_commit(
        self,
    ) -> None:
        """clamp_time_elapse 返回 start 时时钟未动，time_elapse 保留原 sub 并在提交后递增"""
        toy = Toy()
        seen: list[tuple[tuple[int, int], int, int]] = []
        plugin = contract.Plugin("zero_elapse_sub")

        @plugin.on_time_elapse
        def on_elapse(view: contract.WriteHandle, start: int, end: int) -> None:
            seen.append((core.instant(), core.world().sub, view.sub))

        @toy.input_hook(core.clamp_time_elapse)
        def clamp_zero(start: int, end: int) -> core.Intercept[int]:
            return core.Intercept(start)

        self.start(game(10, {"A": 10, "B": 10}), toy)
        contract.mount_plugins((plugin,))
        core.step()
        core.step()
        self.assertEqual(core.instant(), (10, 2))

        core.step()
        self.assertEqual(seen, [((10, 2), 2, 2)])
        self.assertEqual(core.instant(), (10, 3))
        self.assertEqual(core.world().sub, 3)

    def test_time_elapse_and_following_step_have_distinct_instant_and_rng(
        self,
    ) -> None:
        """#1794: 时钟推进后的 time_elapse 与紧接着同刻下一步拥有不同 (clock, sub) 与 RNG 序列"""
        toy = Toy()
        seen: list[tuple[str, tuple[int, int], int, int]] = []
        plugin = contract.Plugin("sub_distinct_probe")

        @plugin.on_time_elapse
        def on_elapse(view: contract.WriteHandle, start: int, end: int) -> None:
            roll = view.rng("shared_tag", "A").randint(0, 1_000_000)
            seen.append(("elapse", core.instant(), view.sub, roll))

        def start_work(view: contract.WriteHandle, act: core.Action) -> None:
            roll = view.rng("shared_tag", act.who).randint(0, 1_000_000)
            seen.append(("start", core.instant(), view.sub, roll))

        plugin.action("work", start=start_work)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(
                core.Action(
                    who, "sub_distinct_probe.work", None, core.clock(), 1
                )
            )

        seed_state = core.with_value(
            game(10, {"A": 10}), None, contract.SAVE_SEED_KEY, 4242
        )
        self.start(seed_state, toy)
        contract.mount_plugins((plugin,))

        core.step()
        self.assertEqual(core.instant(), (10, 1))
        seen.clear()

        core.step()
        core.step()
        self.assertEqual(
            [item[:3] for item in seen],
            [
                ("elapse", (11, 0), 0),
                ("start", (11, 1), 1),
            ],
        )
        self.assertNotEqual(seen[0][3], seen[1][3])

    def test_failed_time_elapse_crashes_directly_without_rollback(self) -> None:
        """time_elapse 抛错时直接向上传播且不回滚时钟与子步"""
        toy = Toy()

        @toy.input_hook(core.time_elapse)
        def boom_elapse(start: int, end: int) -> tuple[int, int]:
            raise RuntimeError("elapse_boom")

        self.start(game(10, {"A": 10, "B": 10}), toy)
        core.step()
        core.step()
        self.assertEqual(core.instant(), (10, 2))

        with self.assertRaisesRegex(RuntimeError, "elapse_boom"):
            core.step()
        self.assertEqual(core._context.phase, "idle")
        self.assertEqual(core.instant(), (11, 0))

    def test_mount_plugins_after_world_rebuilds_layout_on_next_access(
        self,
    ) -> None:
        """已有 World 后挂载插件会脱离旧布局，后续访问自动重建匹配新 Schema 的 World"""
        toy = Toy()
        self.start(game(10, {"A": 10}), toy)
        before_world = core.world()
        before_world.set_table(None, "pending", 8)

        plugin = contract.Plugin("late_mount_map")
        bag = plugin.character_map("bag", contract.ValueKind.INT)
        plugin.command("put", lambda view, args: view.put(bag, "k", 7, "A"))
        plugin.index(
            "size",
            sources=("pending",),
            build=lambda view: len(view.map(bag, "A")),
        )
        contract.mount_plugins((plugin,))

        self.assertEqual(core.state().data["pending"], 8)
        self.assertIsNot(core.world(), before_world)
        contract.run_command("late_mount_map.put")
        self.assertEqual(
            dict(contract.ReadView(core.world()).map(bag, "A")), {"k": 7}
        )

    def test_action_end_registration_keeps_world_and_open_draft(self) -> None:
        self.start(game(10, {"A": 10}), Toy())
        contract.mount_plugins(())
        world = core.world()
        plugin = contract.Plugin("end_probe")
        plugin.action("run", start=lambda h, a: None, end=lambda h, a: None)
        contract.mount_plugins((plugin,))
        self.assertIs(core.world(), world)
        draft = core.begin_pick_draft()
        try:
            core._register_action("draft_probe", lambda a: ())
            core._register_end("draft_probe", lambda a: ())
            self.assertIs(core.world(), world)
        finally:
            core._remove_action("draft_probe")
            core.end_pick_draft(draft)

    def test_failed_step_discards_only_the_open_draft(self) -> None:
        toy = Toy()
        plugin = contract.Plugin("fail_pending_probe")
        val = plugin.global_field("val", contract.ValueKind.INT, 0)

        def start_fail(view: contract.WriteHandle, act: core.Action) -> None:
            view.set(val, 99)
            core.begin_pick_draft()
            view.set(val, 100)

        plugin.action("fail_act", start=start_fail)

        @toy.input_hook(core.pick_next_action)
        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(
                core.Action(
                    who, "fail_pending_probe.fail_act", None, core.clock(), 1
                )
            )

        @toy.output_hook(core.start_action)
        def crash_after_start(effects: core.Effects) -> core.Effects:
            raise RuntimeError("after_start_boom")

        self.start(game(10, {"A": 10}), toy)
        contract.mount_plugins((plugin,))
        with self.assertRaisesRegex(RuntimeError, "after_start_boom"):
            core.step()

        self.assertFalse(core.in_pick_draft())
        self.assertFalse(core.world().journal.has_active_marks)
        self.assertEqual(core.world().get_table(None, val.key), 99)

    def test_reset_rejects_world_with_pre_mount_layout(self) -> None:
        self.start(game(10, {"A": 10}), Toy())
        incoming = core.World.from_game_state(core.state())
        plugin = contract.Plugin("layout_probe")
        plugin.character_map("items", contract.ValueKind.INT)
        contract.mount_plugins((plugin,))
        with self.assertRaises(ValueError):
            core.reset_world(incoming)

    def test_reset_world_rejects_mismatched_schema(self) -> None:
        """core.reset_world 拒绝与运行时 Schema 实例不匹配的 World"""
        from Script.Kernel.schema import Schema

        toy = Toy()
        self.start(game(10, {"A": 10}), toy)
        foreign = core.World(Schema(), clock=10)
        with self.assertRaises(ValueError):
            core.reset_world(foreign)
