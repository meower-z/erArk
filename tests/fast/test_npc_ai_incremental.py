from unittest import mock

from Script.Config import game_config
from Script.Core import num
from Script.Design import npc_ai_target_filter as targets
from Script.Kernel import core
from Script.Modules.domains import flags, needs
from tests import hunger_level as hunger
from tests import kernel_data
from tests.fast.base import FastTestCase


class NpcIncrementalFilterTest(FastTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0, "A")
        self.world.chara(1, "B")
        self.world.chara(2, "C")
        self.enterContext(kernel_data.scratch())
        self.enterContext(
            mock.patch.object(targets, "_target_tier_filters", {})
        )
        premises = {
            "b": {"hunger.ge_80"},
            "e": {"tired_ge_85"},
            "c": {"sleep_flag_1", "hunger.ge_80"},
            "a": {"sleep_flag_1"},
        }
        self.enterContext(
            mock.patch.object(
                game_config, "config_target_premise_data", premises
            )
        )
        self.enterContext(
            mock.patch.object(
                game_config, "config_target_type_index", {0: list(premises)}
            )
        )
        for cid in (1, 2):
            needs.set(cid, tired=num.from_int(10))
            hunger.set(cid, num.from_int(50))
            flags.set(cid, sleep=0)

    def match(self, cid: int) -> list[str]:
        return targets.match_target_tier(
            0, targets.TargetSnapshot(cid, {}), {}, {}, set(), set()
        )

    def test_only_touched_fields_and_rows_are_read_again(self) -> None:
        self.assertEqual(self.match(1), [])
        self.assertEqual(self.match(2), [])
        needs.set(1, tired=num.from_int(150))
        hunger.set(1, num.from_int(230))
        flags.set(2, sleep=1)
        premise = targets.handle_premise
        with (
            mock.patch.object(
                premise, "handle_premise", wraps=premise.handle_premise
            ) as read_premise,
            mock.patch.object(needs, "get", wraps=needs.get) as read_needs,
            mock.patch.object(flags, "get", wraps=flags.get) as read_flag,
        ):
            self.assertEqual(self.match(1), ["b", "e"])
            self.assertEqual(self.match(1), ["b", "e"])
            read_needs.assert_called_once_with(1, "tired")
            read_flag.assert_not_called()
            self.assertEqual(
                read_premise.call_args_list,
                [mock.call("hunger.ge_80", 1)] * 2,
            )
        self.assertEqual(self.match(2), ["a"])
        flags.set(1, sleep=1)
        self.assertEqual(self.match(1), ["b", "e", "c", "a"])
        flags.reset(1)
        self.assertEqual(self.match(1), ["b", "e"])

    def test_pending_writes_rollback_and_reused_row(self) -> None:
        self.assertEqual(self.match(1), [])
        world = core.world()
        with world.speculate():
            hunger.set(1, num.from_int(220))
            flags.set(1, sleep=1)
            self.assertEqual(self.match(1), ["b", "c", "a"])
        self.assertEqual(self.match(1), [])
        flags.set(1, sleep=1)
        self.assertEqual(self.match(1), ["a"])
        with world.speculate():
            world.remove_character("1")
            world.add_character("1")
            self.assertEqual(self.match(1), ["b"])
        self.assertEqual(self.match(1), ["a"])

    def test_reload_after_in_place_rule_and_state_changes(self) -> None:
        from Script.Modules import load_order, plugins

        self.assertEqual(self.match(1), [])
        core.load(())
        try:
            kernel_data.put(flags.set, 1, sleep=1)
            game_config.config_target_premise_data["b"] = {"sleep_flag_1"}
        finally:
            plugins.SESSION.enter_session(
                load_order.LOAD_ORDER, plugins.PluginSelection()
            )
        self.assertEqual(self.match(1), ["b", "a"])
