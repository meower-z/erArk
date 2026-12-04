# -*- coding: UTF-8 -*-
"""
存档里的内核状态
================
- kernel_state.write 把 core.state() 写成 save.json，read 读回同一个 GameState 与当前版本。
- 存档头没有标记且没有文件 "2" 的旧槽位（版本 0），read 返回 (None, 0)。
- 玩家选行动时读档（kernel_state.load）中止这次选择，越过插件的 except Exception。
  行动不开始，step() 照常返回，下一步在读回的 GameState 上选行动。
- save_handle 存档再读档：难度取存档里的，系统设置是全局的，读档不换它。内核换成存档时的 GameState。
- 存档的内核状态里带 open 键（开始了、还没收尾的行为为真）。
  读档后 open 不为真的角色换成同样起止的 kernel.Idle，为真的保留行为，open 一律去掉。
  行为的结束函数只对还没收尾的角色各运行一次。
- 读档后，各设施当前等级够得上的待开放设施设为已开放，等级未够到的保持未开放。
存档都写在临时目录里（index.SAVE_DIR 换成它）。
"""

import itertools
import os
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from types import ModuleType
from typing import Any
from unittest import mock

from immutables import Map

from Script.Config import game_config, normal_config
from Script.Core import game_type, save_handle
from Script.Design import attr_calculation, character_handle
from Script.Kernel import core
from Script.Modules import load_order
from Script.Modules.domains import abilities, body_manage, country, facility
from Script.Modules.domains import flags, fridge, inventory, medical
from Script.Modules.domains import physical_exam, player_collection, playthrough
from Script.Modules.domains import pregnancy, roster, status, tallies, wardrobe
from Script.Modules.domains import chara_key, chara_profile, identity, relations
from Script.Modules.domains import scene_state, warehouse
from Script.Modules.gameplay_resolution import actions, edits, working
from Script.Modules.save_load import index, kernel_state, upgrade
from Script.Modules.save_load.legacy_pickle import LegacyObject
from Script.System.Pregnancy_System import pregnancy_constant
from tests import chara_projection, kernel_data, legacy_save, npc_templates
from tests.fast.base import FastTestCase

SAVE_ID = "kernel_state_test"
""" 测试用的存档id """
DORMITORY = 4
""" 宿舍区的设施id """
_serial = itertools.count()


def game(clock: int, ends: dict[str, int]) -> core.GameState:
    """
    构造测试用 GameState：每名角色执行带行动数据的 Idle 并在 ends 指定的分钟结束，角色与全局数据包含多种 JSON 值。
    每名角色的 profile.chara_setting 与 social.assistant_services 各项齐全，读档补全设置时保持不变。
    全局数据中的 base.stock、本周目设定、国家势力、在编名单与角色身份表取自当前状态
    Keyword arguments:
    clock -- 时钟
    ends -- 角色键（如 "1"）到其行动结束分钟的映射
    Return arguments:
    core.GameState -- 冻结的 GameState
    """
    characters = Map(
        {
            who: core.Character(
                core.Action(
                    who,
                    core.idle.name,
                    {"behavior_id": "share_blankly", "args": {"ids": (1, 2)}},
                    clock,
                    end - clock,
                ),
                core.frozen_data(
                    {
                        "flag": True,
                        "note": "博士",
                        "ratio": 0.5,
                        "none": None,
                        chara_profile.chara_setting.key: chara_key.int_table(
                            attr_calculation.get_chara_setting_zero()
                        ),
                        relations.assistant_services.key: chara_key.int_table(
                            attr_calculation.get_assistant_services_zero()
                        ),
                    }
                ),
            )
            for who, end in ends.items()
        }
    )
    data: dict[str, core.JSON] = {
        "ticked": clock,
        "settled_day": clock // 1440,
        "nested": ((1,), ()),
        **{
            key: core.value(core.state(), None, key)
            for key in (
                warehouse.KEY,
                playthrough.SETTINGS,
                country.KEY,
                identity.KEY,
            )
        },
    }
    core.reset_state(core.GameState(clock, characters, core.frozen_data(data)))
    return core.state()


def write() -> None:
    """以空存档头把内核状态写入测试槽位的 save.json"""
    kernel_state.write(SAVE_ID, {})


class KernelStateTest(FastTestCase):
    """存档里的内核状态：写、读、读档"""

    def setUp(self) -> None:
        """复原小世界，存档写进临时目录，换上空的事件表，模板表只留一个合成模板"""
        super().setUp()
        self.enterContext(npc_templates.only(npc_templates.template()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))
        self.enterContext(mock.patch.object(core, "_events", []))

    def test_write_then_read_gives_equal_state(self) -> None:
        """写下的 GameState 读回来相等，角色的先后不变"""
        saved = game(100, {"0": 100, "2": 130, "1": 160})
        write()
        kernel_state.reset_clock(0)
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual((loaded, version), (saved, upgrade.CURRENT))
        assert loaded is not None
        self.assertEqual(set(loaded.characters), {"0", "2", "1"})

    def test_read_without_kernel_state_is_none(self) -> None:
        """存档头无标记且缺少文件 "2" 的旧槽位，kernel_state.read 返回 (None, 0)"""
        legacy_save.write_head(SAVE_ID, {})
        self.assertEqual(kernel_state.read(SAVE_ID), (None, 0))

    def test_load_inside_pick_restarts_step(self) -> None:
        """
        选行动的钩子在 except Exception 里读档：这次选择中止，Work 不开始，step() 返回；
        下一步在读回的 GameState 上选行动，Work 开始
        """
        saved = game(500, {"0": 500})
        write()
        game(10, {"0": 10})
        trace: list[tuple[str, int]] = []
        toy = ModuleType(f"tests.fast.kernel_state_toy_{next(_serial)}")
        sys.modules[toy.__name__] = toy

        def own[F: Callable[..., Any]](fn: F) -> F:
            fn.__module__ = toy.__name__
            return fn

        @core.action(f"{toy.__name__}.Work")
        @own
        def work(_act: core.Action) -> core.Effects:
            trace.append(("start", core.state().clock))
            return ()

        @core.input_hook(core.pick_next_action)
        @own
        def pick(who: str) -> core.Intercept[core.Action]:
            trace.append(("pick", core.state().clock))
            if len(trace) == 1:
                try:
                    kernel_state.load(SAVE_ID)
                except Exception:
                    trace.append(("swallowed", 0))
            return core.Intercept(core.new_action(work, who, 5))

        core.load((toy,))
        core.step()
        self.assertEqual(trace, [("pick", 10)])
        self.assertEqual(core.state(), saved)
        core.step()
        self.assertEqual(trace, [("pick", 10), ("pick", 500), ("start", 500)])

    def test_load_takes_difficulty_from_save(self) -> None:
        """
        存档时难度 1 为 3、系统设置 1 号为 0。之后把难度改成 1、系统设置改成 1，再读档。
        难度回到 3，系统设置还是 1、还是同一个对象。
        内核的 GameState 除去全局键（roster.offstage、医疗部的三个键、体检设置、
        待开放设施开放情况、基地计数）和角色数据里的 abilities 四个键、玩家收藏品键，
        以及角色的状态值、道具、身体管理和服装之外，与存档时相同。这几项存档里没有，是读档修补补上的。
        身份表（identity.characters）在最前保留存档时的角色顺序与内容，末尾追加读档补上的模板角色
        """
        self.world.chara(0, "博士")
        kernel_data.written(country.fill)
        kernel_data.written(playthrough.reset_difficulty_and_birth)
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 1, 3
        )
        normal_config.system_setting.base_setting[1] = 0
        start = core.state().clock
        saved = game(start + 800, {"0": start + 800})
        save_handle.establish_save(SAVE_ID)
        kernel_data.set_world(
            playthrough.set_setting, playthrough.DIFFICULTY, 1, 1
        )
        settings = normal_config.system_setting
        settings.base_setting[1] = 1
        game(start + 20, {"0": start + 20})
        save_handle.input_load_save(SAVE_ID)
        self.assertEqual(playthrough.setting(playthrough.DIFFICULTY, 1), 3)
        self.assertIs(normal_config.system_setting, settings)
        self.assertEqual(settings.base_setting[1], 1)
        loaded = core.state()
        data = dict(loaded.data)
        data.pop("roster.offstage")
        for key in (
            medical.KEY,
            medical.CLINIC,
            medical.WARD,
            physical_exam.SETTING,
            facility.OPEN,
            tallies.KEY,
            scene_state.BY_ROOM,
        ):
            data.pop(key, None)
        tables = abilities.PICKLED.values()
        filled = {
            *tables,
            status.KEY,
            inventory.ITEMS,
            body_manage.KEY,
            wardrobe.KEY,
        }
        characters = Map(
            {
                who: replace(
                    c,
                    data=Map(
                        {
                            k: v
                            for k, v in c.data.items()
                            if k not in filled
                            and not (who == "0" and k == player_collection.KEY)
                        }
                    ),
                )
                for who, c in loaded.characters.items()
            }
        )
        loaded = replace(loaded, characters=characters)
        saved_table = list(identity.table(saved).items())
        loaded_table = list(identity.table(loaded).items())
        self.assertEqual(loaded_table[: len(saved_table)], saved_table)
        data.pop(identity.KEY)
        saved_data = {k: v for k, v in saved.data.items() if k != identity.KEY}
        self.assertEqual(
            replace(loaded, data=Map(data)),
            replace(saved, data=Map(saved_data)),
        )

    def test_open_keys_load_and_no_end_runs_twice(self) -> None:
        """
        存档里玩家的行为已收尾（open 为 None），干员1的行为已结束而还没收尾，干员2的行为还在进行（两人的 open 为真）。
        读档后玩家是同样起止的 kernel.Idle，两名干员保留行为，三人的角色数据里都没有 open。
        走到三人都选过行动，结束函数对干员1在读档的这一分钟、对干员2在她的行为结束时各运行一次，对玩家不运行
        """
        self.assertIn(actions.behave.name, core._actions, load_order.__name__)
        for cid in range(3):
            self.world.chara(cid, f"角色{cid}")
        kernel_data.written(country.fill)
        clock = core.state().clock + 800
        data: core.JSON = {"behavior_id": "share_blankly", "minutes": 10}
        ended_at = {"0": (None, clock - 10), "1": (True, clock - 10)}
        characters = Map(
            {
                who: core.Character(
                    core.Action(who, actions.behave.name, data, start, 10),
                    Map({"open": opened}),
                )
                for who, (opened, start) in {
                    **ended_at,
                    "2": (True, clock - 5),
                }.items()
            }
        )
        core.reset_state(
            core.GameState(
                clock,
                characters,
                core.frozen_data(
                    {
                        "ticked": clock,
                        "settled_day": clock // 1440,
                        identity.KEY: core.value(
                            core.state(), None, identity.KEY
                        ),
                    }
                ),
            )
        )
        save_handle.establish_save(SAVE_ID)
        game(10, {"0": 10})
        save_handle.input_load_save(SAVE_ID)
        loaded = core.state().characters
        self.assertEqual(
            {
                who: (c.action.action_id, c.action.start, c.action.duration)
                for who, c in loaded.items()
            },
            {
                "0": (core.idle.name, clock - 10, 10),
                "1": (actions.behave.name, clock - 10, 10),
                "2": (actions.behave.name, clock - 5, 10),
            },
        )
        self.assertEqual(
            ["open" in c.data for c in loaded.values()], [False] * 3
        )
        ended: list[str] = []

        def end(act: core.Action) -> core.Effects:
            ended.append(act.who)
            return ()

        toy = ModuleType(f"tests.fast.kernel_state_toy_{next(_serial)}")
        sys.modules[toy.__name__] = toy

        def pick(who: str) -> core.Intercept[core.Action]:
            return core.Intercept(core.new_action(core.idle, who, 60))

        pick.__module__ = toy.__name__
        core.input_hook(core.pick_next_action)(pick)
        core.load((toy,))
        self.enterContext(
            mock.patch.dict(core._bodies, {actions.behave.name + ".end": end})
        )
        picked: set[str] = set()
        while len(picked) < 3:
            core.step()
            picked = {
                who
                for who, c in core.state().characters.items()
                if c.action.duration == 60
            }
        self.assertEqual(ended, ["1", "2"], "还没收尾的两名干员各收尾一次")

    def test_load_opens_rooms_the_levels_reach(self) -> None:
        """
        宿舍区设为 2 级且 2 级待开放设施都未开放时存档再读档。读档后 2 级待开放设施全部设为已开放，
        3 级待开放设施仍未开放
        """
        self.world.chara(0, "博士")
        kernel_data.written(country.fill)
        name = game_config.config_facility[DORMITORY].name
        effects = game_config.config_facility_effect_data[name]
        rooms = {
            level: [
                cid
                for cid, room in game_config.config_facility_open.items()
                if room.zone_cid == effects[level]
            ]
            for level in (2, 3)
        }
        self.assertTrue(rooms[2] and rooms[3])
        kernel_data.written(facility.set_level, DORMITORY, 2)
        self.assertFalse(any(facility.is_open(cid) for cid in rooms[2]))
        save_handle.establish_save(SAVE_ID)
        save_handle.input_load_save(SAVE_ID)
        self.assertTrue(all(facility.is_open(cid) for cid in rooms[2]))
        self.assertFalse(any(facility.is_open(cid) for cid in rooms[3]))

    def test_v0_all_system_setting_soft_egg_off_preserves_pregnancy(
        self,
    ) -> None:
        """极旧存档的无壳卵生开关仅在 all_system_setting 且关闭时，完整读档不清空正常孕程"""
        soft_race = next(
            cid
            for cid, race in game_config.config_race.items()
            if getattr(race, "birth_type", 1) == 12
        )
        soft_tem = npc_templates.template(Race=soft_race)
        soft_cid = soft_tem.AdvNpc
        self.enterContext(npc_templates.only(soft_tem))
        self.world.chara(0, "博士")
        kernel_data.put(
            character_handle.init_character,
            soft_cid,
            soft_tem,
            collect_reset=False,
        )
        kernel_data.put(roster.set_active, {soft_cid})
        kernel_data.written(country.fill)
        kernel_data.written(playthrough.reset_difficulty_and_birth)
        save_handle.establish_save(SAVE_ID)
        head = index.head(SAVE_ID)
        os.remove(index.file(SAVE_ID, index.SAVE_FILE))
        legacy_save.write_head(SAVE_ID, head)

        for soft_egg_flag, expect_pregnant in ((0, 1), (1, 0)):
            legacy = legacy_save.old("Cache")
            setting = LegacyObject()
            vars(setting)["birth_type_setting"] = {
                pregnancy_constant.BIRTH_TYPE_EGG_SOFT: soft_egg_flag
            }
            vars(legacy)["all_system_setting"] = setting
            legacy.npc_id_got = {0, soft_cid}
            legacy.forbidden_npc_id = set()
            legacy.npc_name_data = {"博士", soft_tem.Name}
            vars(legacy)[
                "character_data"
            ] = chara_projection.pickled_characters()
            saved_npc = vars(legacy)["character_data"][soft_cid]
            vars(saved_npc)["talent"] = {21: 1, 26: 1}
            preg = game_type.PREGNANCY()
            preg.fetus_count = 1
            preg.acceleration_days = 5.0
            vars(saved_npc)["pregnancy"] = preg
            legacy_save.write_cache(SAVE_ID, legacy)
            save_handle.input_load_save(SAVE_ID)
            self.assertEqual(
                abilities.talent(soft_cid).get(21, 0), expect_pregnant
            )
            self.assertEqual(
                pregnancy.of(soft_cid).fetus_count, expect_pregnant
            )

    def test_edit_picks_round_trip_and_replay_identically(self) -> None:
        """十类玩家选择 Edit 与离场能力表经真实槽位存读后动作、状态与基线重放均完全一致"""
        seed = game(100, {"0": 100, "1": 200})
        with working.based_on(seed) as setup_buf:
            abilities.ability(0).replace({1: 1, 2: 2})
            abilities.talent(0).replace({5: 1})
            abilities.ability(1).replace({1: 8, 3: 6})
            abilities.experience(1).replace({2: 9})
            abilities.ability(7).replace({1: 4})
            status.replace(0, {1: 1, 2: Fraction(1, 2)})
            inventory.replace_items(0, {10: 1})
            fridge.add(fridge.MILK, 1, 80)
            flags.set(0, rest=True)
            body_manage.set(0, 1, 1)
            base = core.preview(seed, setup_buf.effects())

        ab, st, inv, fr = abilities, status, inventory, fridge
        cases: tuple[tuple[str, Callable[[], object]], ...] = (
            ("ability_input", lambda: ab.ability(0).replace({1: 3, 2: 5})),
            ("ability_table", lambda: ab.ability(0).replace(ab.ability(1))),
            ("ability_empty", lambda: ab.ability(0).replace({})),
            ("abilities_clear", lambda: ab.clear(0)),
            ("abilities_copy", lambda: ab.copy_tables(1, 0)),
            (
                "status_replace",
                lambda: st.replace(0, {1: 4, 2: Fraction(3, 2)}),
            ),
            ("inventory_replace", lambda: inv.replace_items(0, {10: 2, 20: 7})),
            (
                "fridge_ops",
                lambda: (fr.take(fr.MILK, 1), fr.add(fr.URINE, 1, 30)),
            ),
            ("flags_set", lambda: flags.set(0, tired=True, is_follow=2)),
            ("whole_value", lambda: body_manage.set(0, 1, 2)),
            ("offstage_ability", lambda: ab.ability(7).replace({1: 9, 4: 2})),
        )

        def replay_on(
            base_s: core.GameState, act: core.Action
        ) -> core.GameState:
            with working.based_on(base_s) as replay_buf:
                core._bodies[edits.EDIT](act)
                return core.preview(base_s, replay_buf.effects())

        for name, mutate in cases:
            with self.subTest(name):
                core.reset_state(base)
                buf = working.open_pick()
                mutate()
                carried, interrupts = working.finish_pick(buf)
                core.reset_state(
                    core.with_action(
                        base, "0", edits.edit_action(name, interrupts, carried)
                    )
                )
                saved_state = core.state()
                act = saved_state.characters["0"].action
                write()
                loaded, version = kernel_state.read(SAVE_ID)
                self.assertEqual(
                    (loaded, version), (saved_state, upgrade.CURRENT)
                )
                assert loaded is not None
                loaded_act = loaded.characters["0"].action
                self.assertEqual(loaded_act, act)
                post = replay_on(base, loaded_act)
                self.assertEqual(post, replay_on(base, act))
                self.assertNotEqual(post, base)
