from unittest import mock

from Script.Core import constant
from Script.Design import character_behavior, talk
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import action_info, roster, waiting_talk
from Script.Modules.save_load import kernel_state
from tests import kernel_data
from tests.fast.base import FastTestCase

_SHOWN = "have_shown_waiting_in_now_instruct"


class WaitingTalkTest(FastTestCase):
    def setUp(self) -> None:
        super().setUp()
        for cid in range(4):
            self.world.chara(cid, str(cid))

    def test_reset_only_visits_marked_npcs(self) -> None:
        wait = constant.Behavior.WAIT
        with kernel_data.writing():
            self.assertFalse(talk.check_not_draw_talk(1, wait, 0))
            self.assertTrue(talk.check_not_draw_talk(1, wait, 0))
            action_info.set(0, _SHOWN, True)
            action_info.set(2, "talk_count", 5)
        with kernel_data.writing():
            read = core.World.get_struct_field
            visited: set[str | None] = set()

            def observe(world, who, key, field):
                if (key, field) == (action_info.KEY, _SHOWN):
                    visited.add(who)
                return read(world, who, key, field)

            with mock.patch.object(core.World, "get_struct_field", observe):
                character_behavior.judge_before_pl_behavior()
                self.assertLessEqual(visited, {"1"})
                core.sync_world_derived()
                visited.clear()
                character_behavior.judge_before_pl_behavior()
                self.assertFalse(visited)
            self.assertTrue(action_info.get(0, _SHOWN))
            self.assertEqual(action_info.get(2, "talk_count"), 5)
            self.assertFalse(talk.check_not_draw_talk(1, wait, 0))

    def test_reset_respects_leave_rejoin_and_rollback(self) -> None:
        with kernel_data.writing():
            action_info.set(1, _SHOWN, True)
            action_info.copy_to(1, 2)
            roster.remove(1)
            character_behavior.judge_before_pl_behavior()
            self.assertTrue(action_info.get(1, _SHOWN))
            self.assertFalse(action_info.get(2, _SHOWN))
        with kernel_data.scratch():
            roster.add(1)
            character_behavior.judge_before_pl_behavior()
            self.assertFalse(action_info.get(1, _SHOWN))
        self.assertFalse(roster.has(1))
        self.assertTrue(action_info.get(1, _SHOWN))
        with kernel_data.writing():
            roster.add(1)
        with kernel_data.scratch():
            character_behavior.judge_before_pl_behavior()
            core.sync_world_derived()
            self.assertFalse(action_info.get(1, _SHOWN))
        self.assertTrue(action_info.get(1, _SHOWN))
        kernel_data.written(character_behavior.judge_before_pl_behavior)
        self.assertFalse(action_info.get(1, _SHOWN))

    def test_load_preserves_pending_reset(self) -> None:
        kernel_data.written(action_info.set, 3, _SHOWN, True)
        saved = kernel_state.encode_world(core.world())
        core.reset_state(kernel_state.decode(saved, tagged=True))
        self.assertTrue(action_info.get(3, _SHOWN))
        kernel_data.written(character_behavior.judge_before_pl_behavior)
        self.assertFalse(action_info.get(3, _SHOWN))

    def test_replayed_marks_reset_after_row_reuse(self) -> None:
        kernel_data.written(roster.remove, 3)
        draft = core.begin_pick_draft()
        try:
            for cid in (1, 2, 3):
                action_info.set(cid, _SHOWN, True)
            core.sync_world_derived()
        finally:
            effects, interrupts = core.end_pick_draft(draft)
        self.assertFalse(any(action_info.get(i, _SHOWN) for i in (1, 2, 3)))
        with kernel_data.writing():
            core.replay_pick_draft(effects, interrupts)
            roster.remove(1)
            roster.add(3)
            self.assertTrue(all(action_info.get(i, _SHOWN) for i in (1, 2, 3)))
            character_behavior.judge_before_pl_behavior()
            self.assertTrue(action_info.get(1, _SHOWN))
            self.assertFalse(action_info.get(2, _SHOWN))
            self.assertFalse(action_info.get(3, _SHOWN))

    def test_reload_picks_up_marks_written_while_unloaded(self) -> None:
        modules = load_order.LOAD_ORDER
        core.load(tuple(m for m in modules if m is not waiting_talk))
        try:
            kernel_data.written(action_info.set, 1, _SHOWN, True)
        finally:
            core.load(modules)
        kernel_data.written(character_behavior.judge_before_pl_behavior)
        self.assertFalse(action_info.get(1, _SHOWN))
