from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import game_type, num
from Script.Design import game_time, handle_talent, settle_behavior
from Script.Modules.domains import abilities, h_state, status
from Script.Modules.gameplay_resolution import achievement_service
from Script.Settle import common_default, orgasm_settle
from tests import chara_activity, kernel_data
from tests.fast.base import FastTestCase


class SettlementRuleSelectionTest(FastTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.world.chara(0)
        self.world.chara(1)
        self.enterContext(kernel_data.scratch())

    def test_single_state_ignores_unrelated_definitions(self) -> None:
        states = game_config.config_character_state
        with (
            mock.patch.object(
                game_config, "config_character_state", mock.Mock(get=states.get)
            ),
            mock.patch.object(
                common_default, "chara_feel_state_adjust", return_value=2
            ),
            mock.patch.object(
                common_default, "chara_base_state_adjust", return_value=1
            ),
        ):
            for sid, expected in ((0, 60), (8, 30)):
                status.set(1, sid, num.Num(0))
                common_default.base_chara_state_common_settle(1, 0, sid)
                self.assertEqual(status.of(1)[sid], num.from_int(expected))

    def test_extra_feel_after_reloading_character_states(self) -> None:
        self.addCleanup(game_config.load_character_state_data)
        game_config.load_character_state_data()
        with h_state.editing(1) as hs:
            hs.orgasm_level[4] = 10
        change = game_type.CharacterStatusChange()
        change.status_data[4] = num.from_int(5000)
        with mock.patch.object(
            game_config,
            "config_character_state",
            mock.Mock(get=game_config.config_character_state.get),
        ):
            orgasm_settle.orgasm_judge(1, change)
        self.assertEqual(h_state.view(1).extra_orgasm_feel[4], 5000)

    def test_unused_feel_states_are_not_visited_during_settlement(self) -> None:
        self.addCleanup(game_config.load_character_state_data)
        rows = game_config.config_data["CharacterState"]["data"]
        extra = [dict(rows[-1], cid=sid, type=0) for sid in (999, 888, 777)]
        with mock.patch.dict(
            game_config.config_data, CharacterState={"data": rows + extra}
        ):
            game_config.load_character_state_data()
            for row in extra:
                status.set(1, row["cid"], num.Num(0))
            with h_state.editing(1) as hs:
                hs.orgasm_level.update({999: 10, 888: 10, 3: 10, 8: 10})
                hs.extra_orgasm_feel[888] = 20001
                hs.orgasm_count[4] = [3, 4]
            status.set(1, 4, num.from_int(10000))
            change = game_type.CharacterStatusChange()
            with mock.patch.dict(
                game_config.config_character_state_type_data, {0: mock.Mock()}
            ):
                orgasm_settle.orgasm_judge(1, change)
            self.assertEqual(
                list(change.status_data.items()), [(999, 0), (888, 0)]
            )
            view = h_state.view(1)
            self.assertEqual(view.extra_orgasm_count, 1)
            self.assertEqual(view.extra_orgasm_feel[888], 1)
            self.assertEqual(view.orgasm_count[4], [3, 4])
            self.assertEqual(view.orgasm_level[4], 5)
            self.assertEqual(view.orgasm_level[777], 0)

    def test_retyped_states_and_pending_levels(self) -> None:
        self.addCleanup(game_config.load_character_state_data)
        rows = game_config.config_data["CharacterState"]["data"]
        retyped = [dict(r, type=1) if r["cid"] == 4 else r for r in rows]
        with h_state.editing(1) as hs:
            hs.orgasm_level.update({4: 10, 5: 10})
            hs.extra_orgasm_feel[5] = 25
            with mock.patch.dict(
                game_config.config_data, CharacterState={"data": retyped}
            ):
                game_config.load_character_state_data()
                change = game_type.CharacterStatusChange()
                change.status_data[5] = num.from_int(-30)
                orgasm_settle.orgasm_judge(1, change)
                self.assertEqual(list(change.status_data), [5])
                self.assertEqual(hs.extra_orgasm_feel[5], 19995)
                self.assertEqual(hs.extra_orgasm_count, -1)
        self.assertEqual(h_state.view(1).extra_orgasm_count, -1)

    def test_full_view_inside_sparse_edit_keeps_pending_values(self) -> None:
        with h_state.editing(1, sparse=True) as hs:
            hs.orgasm_level[4] = 2
            with h_state.editing(1) as full:
                self.assertEqual(full.orgasm_level[4], 2)
                self.assertEqual(full.orgasm_level[5], 0)
                full.orgasm_count[5][0] += 1
            self.assertEqual(hs.orgasm_count[5], [1, 0])
        self.assertEqual(h_state.view(1).orgasm_count[5], [1, 0])

    def test_visible_changes_follow_type_then_configuration_order(self) -> None:
        chara_activity.stand(0, "wait", start_time=game_time.now())
        change = game_type.CharacterStatusChange()
        change.target_change[1] = game_type.TargetChange()
        deltas = change.target_change[1].status_data
        for sid in (21, 8, 1, 0):
            status.set(1, sid, num.from_int(2))
            deltas[sid] = num.from_int(2)
        deltas[9] = num.Num(0)
        deltas[9999] = num.from_int(1)
        with (
            mock.patch.dict(normal_config.system_setting.draw_setting, {7: 1}),
            mock.patch.object(
                settle_behavior, "handle_instruct_data", return_value=change
            ),
        ):
            text = settle_behavior.handle_settle_behavior(0, game_time.now())
        assert text is not None
        states = game_config.config_character_state
        positions = [text.index(states[sid].name) for sid in (0, 1, 21, 8)]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn(states[9].name, text)

    def test_action_end_still_applies_special_gains(self) -> None:
        talent = abilities.talent(1)
        del talent[211]
        talent[360] = 1
        abilities.experience(1)[94] = 30
        handle_talent.gain_talent(1, 0)
        self.assertEqual((talent[360], talent[353]), (0, 1))

    def test_manual_gain_bypasses_other_rules_and_target_requirements(
        self,
    ) -> None:
        talent = abilities.talent(1)
        del talent[211]
        talent[201] = 1
        with mock.patch.object(achievement_service, "settle_and_notify"):
            handle_talent.gain_talent(1, 1, 202)
        self.assertEqual((talent[201], talent[202]), (0, 1))

    def test_gain_checks_requirements_in_config_order(self) -> None:
        self.addCleanup(game_config.load_talent_gain_data)
        rows = game_config.config_data["TalentGain"]["data"]
        gains = [
            dict(rows[0], cid=9, gain_type=2, gain_need="A32|0"),
            dict(rows[1], cid=5, gain_type=2, gain_need="T201|1&A32|0"),
            dict(rows[2], cid=2, gain_type=2, gain_need="T202|1&A32|9"),
        ]
        with (
            mock.patch.dict(
                game_config.config_data, TalentGain={"data": gains}
            ),
            mock.patch.object(
                achievement_service, "settle_and_notify"
            ) as notify,
        ):
            game_config.load_talent_gain_data()
            game_config.load_talent_gain_data()
            handle_talent.gain_talent(1, 2)
            notify.assert_called_once()
        talent = abilities.talent(1)
        self.assertEqual([talent[key] for key in (201, 202, 203)], [0, 1, 0])

    def test_repeated_count_only_updates_affected_part(self) -> None:
        from Script.Settle import Second_effect

        with mock.patch.dict(
            game_config.config_character_state_type_data, {0: mock.Mock()}
        ):
            Second_effect._bump_orgasm_count(1, 4)
            Second_effect._bump_orgasm_count(1, 4)
        with h_state.editing(1) as hs:
            self.assertEqual(hs.orgasm_count[4], [2, 2])
            Second_effect._bump_orgasm_count(1, 5)
            self.assertEqual(hs.orgasm_count[5], [1, 1])
            self.assertEqual(hs.orgasm_count[6], [0, 0])
        self.assertEqual(h_state.orgasm_count_totals(1), (3, 3))
