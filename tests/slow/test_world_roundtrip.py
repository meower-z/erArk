# -*- coding: UTF-8 -*-
"""
完整世界 GameState 与列式 World 无损往返与投机回滚慢速测试
==========================================================
在 FullWorld 中校验初始状态与真实多步模拟推进后状态的
World.from_game_state(game, default_schema()).to_game_state() 与原 GameState
在 canonical_digest 和 diff_states 上完全位级一致，并验证 speculate() 混合修改热冷列
及角色增删后零差异回滚。
"""

import importlib
from fractions import Fraction

from tests.slow.base import SlowTestCase
from tests.step_oracle import build_oracle_world, run_rest_scenario
from tests.step_oracle_digest import canonical_digest, diff_states
from tests.world import SEED


class WorldRoundtripTest(SlowTestCase):
    """验证 FullWorld 真实模拟状态下的 World 无损往返与投机回滚"""

    def test_full_world_initial_and_simulated_roundtrip_and_speculate(
        self,
    ) -> None:
        """校验初始态与 60 分钟多角色模拟后状态的位级往返一致，以及 speculate() 零差异回滚"""
        core = importlib.import_module("Script.Kernel.core")
        kstate = importlib.import_module("Script.Kernel.state")
        schema = importlib.import_module("Script.Kernel.schema")
        kworld = importlib.import_module("Script.Kernel.world")
        reg = schema.default_schema()

        build_oracle_world(self.world, npc_count=12)
        initial_game = core.world().snapshot_with_index()
        w_initial = kworld.World.from_game_state(initial_game, reg)
        rt_initial = w_initial.to_game_state()
        self.assertEqual(rt_initial.index, kstate.EMPTY_DATA)
        self.assertEqual(diff_states(initial_game, rt_initial), [])
        self.assertEqual(
            canonical_digest(rt_initial), canonical_digest(initial_game)
        )

        trace = run_rest_scenario(
            self.world, minutes=60, forced_1min=False, seed=SEED
        )
        self.assertGreater(len(trace), 0)
        after_game = core.world().snapshot_with_index()
        w_after = kworld.World.from_game_state(after_game, reg)
        rt_after = w_after.to_game_state()
        self.assertEqual(rt_after.index, kstate.EMPTY_DATA)
        self.assertEqual(diff_states(after_game, rt_after), [])
        after_digest = canonical_digest(after_game)
        self.assertEqual(canonical_digest(rt_after), after_digest)

        keys = w_after.character_keys()
        self.assertGreaterEqual(len(keys), 2)
        keep_who = keys[0]
        drop_who = keys[-1]
        flag_field = next(iter(reg.table("chara.flags").fields))
        flag_spec = reg.table("chara.flags").fields[flag_field]
        flag_val = True if flag_spec.kind is schema.ColumnKind.BOOL else 999
        with w_after.speculate():
            w_after.clock = after_game.clock + 123
            w_after.set_struct_field(
                keep_who, "body.needs", "hunger", Fraction(1, 18_226_196_000)
            )
            w_after.set_struct_field(
                keep_who, "chara.flags", flag_field, flag_val
            )
            w_after.set_family_entry(keep_who, "abilities.talent", "999", 5)
            w_after.set_table(None, "roster.offstage", {"temp": {"k": 1}})
            w_after.remove_character(drop_who)
            added_row = w_after.add_character("speculative_temp")
            self.assertEqual(w_after.key_of(added_row), "speculative_temp")
            self.assertNotEqual(
                canonical_digest(w_after.to_game_state()), after_digest
            )

        rt_post_spec = w_after.to_game_state()
        self.assertEqual(diff_states(after_game, rt_post_spec), [])
        self.assertEqual(canonical_digest(rt_post_spec), after_digest)
