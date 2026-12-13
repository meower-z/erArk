# -*- coding: UTF-8 -*-
"""
存档内核状态编码：Fraction 标签与旧存档校验标记
===============================================
- Fraction（96 位分子、88 位分母，以及分母为 1 的）写进 save.json 再读回，值与类型不变。int 读回仍是 int。
- {"$frac": [3, 4]} 与带 "$frac" 的两键映射原样读回。只有一个键 "$frac" 且值是字符串的映射不能写。
- 进行中的玩家行动带着标签样本与选择时的写入，写进 save.json 再读回不变。
- 旧存档头有标记时，文件 "2" 缺失、截断、标记不同或版本过高都抛 SaveRefused，不当版本 0 读。
- 版本 1 的旧存档文件 "2" 读回时升到当前版本：角色数据与 roster.offstage 里的每份 body.needs 补上体力、气力、
  理智与它们的上限，愤怒、熟睡、欲望、醉酒，都取默认值 0，原有的项不变。
存档都写在临时目录里（index.SAVE_DIR 换成它）。
"""

import json
import os
import tempfile
from fractions import Fraction
from types import MappingProxyType
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Core import num
from Script.Kernel import core, state as kernel_state_mod
from Script.Modules.domains import abilities, body_manage, economy, flags
from Script.Modules.domains import fridge, h_meters, inventory, needs
from Script.Modules.domains import scene_state, status, tallies, warehouse
from Script.Modules.gameplay_resolution import actions, derived_registry, starts
from Script.Modules.save_load import index, kernel_state, kernel_values, upgrade
from tests import legacy_save
from tests.fast.base import FastTestCase
from tests.fast.kernel_toys import Toy

SAVE_ID = "save_codec_test"
""" 测试用的存档id """
BIG = Fraction(3**60 + 1, 2**88 - 1)
""" 96 位分子、88 位分母的 Fraction """


def state(data: dict[str, core.JSON]) -> core.GameState:
    """
    内核换成时钟 100、只有玩家的状态。玩家的行动带着标签样本与选择时的写入，
    玩家数据里有生理需求，全局数据是 data
    Keyword arguments:
    data -- 全局数据
    Return arguments:
    GameState -- 换入后的状态
    """
    act = core.Action(
        "0",
        actions.behave.name,
        {
            "behavior_id": "wait",
            "minutes": 5,
            "tags": ((("a", "x"), {"$frac": (3, 4)}, {"$frac": (1, 2)}),),
            "effects": (
                {
                    "who": "0",
                    "key": "body.needs",
                    "op": "add",
                    "operand": {"stat": "tired", "by": Fraction(7, 72)},
                },
                {
                    "who": None,
                    "key": "base.power_strategy",
                    "old": None,
                    "new": {"4": 1},
                },
            ),
        },
        100,
        5,
    )
    player = core.Character(
        act,
        core.frozen_data(
            {
                "body.needs": core.frozen_data(
                    {
                        "tired": BIG,
                        "urine": Fraction(3, 1),
                        "hunger": 12,
                    }
                )
            }
        ),
    )
    core.reset_state(
        core.GameState(100, Map({"0": player}), core.frozen_data(data))
    )
    return core.world().snapshot_with_index()


class SaveCodecTest(FastTestCase):
    """存档内核状态的编码与旧存档读档前检查"""

    def setUp(self) -> None:
        """存档写进临时目录"""
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))

    def write(self) -> None:
        """把内核状态写入测试槽位的 save.json，存档头含游戏时间与存档时间"""
        when = "2026-06-01T08:00:00"
        kernel_state.write(SAVE_ID, {"game_time": when, "save_time": when})

    def test_round_trip_keeps_values_and_types(self) -> None:
        """Fraction、分母为 1 的 Fraction、int、值为元组的 "$frac" 与带 "$frac" 的两键映射读回不变"""
        saved = state({"two": {"$frac": "1/2", "n": 1}, "big": -BIG})
        self.write()
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        self.assertTrue(loaded == saved, "读回的状态与写下的相等")
        assert loaded is not None
        needs = loaded.characters["0"].data["body.needs"]
        assert kernel_state_mod.is_persistent_map(needs)
        self.assertEqual(
            {k: type(v) for k, v in needs.items()},
            {"tired": Fraction, "urine": Fraction, "hunger": int},
        )

    def test_literal_tag_is_refused(self) -> None:
        """只有一个键 "$frac"、值是字符串的映射读回会变成 Fraction，所以写的时候报 TypeError"""
        with self.assertRaisesRegex(TypeError, "reads back as a Fraction"):
            kernel_state.encode(state({"tag": {"$frac": "1/2"}}))

    def test_broken_files_are_refused(self) -> None:
        """
        存档头带标记的旧槽位中，文件 "2" 截断、标记不符、缺失或版本过高都抛 SaveRefused 且消息含槽位名
        """
        path = index.file(SAVE_ID, kernel_state.LEGACY_FILE)
        state({})
        self.write()
        legacy_save.to_legacy(SAVE_ID, legacy_save.old("Cache"))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        token = f'"{kernel_state.TOKEN}": "legacy-token"'
        self.assertIn(token, text)
        cases = {
            "truncated": text[: len(text) // 2],
            "other token": text.replace(token, f'"{kernel_state.TOKEN}": "u"'),
            "too new": text.replace(
                '"version": 27', f'"version": {upgrade.CURRENT + 1}', 1
            ),
            "missing": None,
        }
        for name, body in cases.items():
            with self.subTest(name):
                if body is None:
                    os.remove(path)
                else:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(body)
                with self.assertRaisesRegex(index.SaveRefused, SAVE_ID):
                    kernel_state.read(SAVE_ID)

    def test_version_1_gains_the_new_stats(self) -> None:
        """版本 1 的文件读回后版本为当前版本，玩家与 roster.offstage 里的 body.needs 补上十项默认值 0，原有的项不变"""
        parked: core.JSON = {
            "7": {"body.needs": {"tired": 3, "hunger": Fraction(5, 2)}}
        }
        state({"roster.offstage": parked})
        self.write()
        legacy_save.to_legacy(SAVE_ID, legacy_save.old("Cache"), version=1)
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded is not None
        added = dict.fromkeys(upgrade.PICKLED_NEEDS.values(), 0)
        player = loaded.characters["0"].data["body.needs"]
        offstage = loaded.data["roster.offstage"]
        assert kernel_state_mod.is_persistent_map(player)
        assert kernel_state_mod.is_persistent_map(offstage)
        self.assertEqual(
            dict(player),
            {
                **added,
                "tired": num.exact(BIG),
                "urine": num.from_int(3),
                "hunger": 12,
            },
        )
        self.assertEqual(
            dict(offstage["7"]["body.needs"]),
            {**added, "tired": 3, "hunger": num.exact(Fraction(5, 2))},
        )

    def test_character_field_named_offstage_round_trips(self) -> None:
        """角色数据里出现名为 roster.offstage 且值为普通映射的字段时，存读档完整往返不抛错"""
        saved = core.with_value(
            state({}), "0", "roster.offstage", {"note": "kept"}
        )
        core.reset_state(saved)
        self.write()
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        self.assertEqual(loaded, saved)
        assert loaded is not None
        field = loaded.characters["0"].data["roster.offstage"]
        self.assertTrue(kernel_state_mod.is_persistent_map(field))
        self.assertEqual(dict(field), {"note": "kept"})

    def test_register_derived_omits_strips_and_rebuilds_in_order(self) -> None:
        """通用派生索引扩展点：game.index 天然不落盘，解码剥离旧档 data 脏值并按登记顺序重建 game.index"""
        order: list[str] = []

        def rebuild_first(world: core.World) -> None:
            order.append("first")
            world.set_index("plugin.first", len(world.character_keys()))

        def rebuild_second(world: core.World) -> None:
            order.append("second")
            first = world.get_index("plugin.first")
            world.set_index("plugin.second", first)

        toy = Toy()
        self.enterContext(
            mock.patch.dict(
                derived_registry._derived,
                derived_registry._derived.copy(),
                clear=True,
            )
        )
        core.load((starts, toy.module))
        kernel_state.register_derived("plugin.transient")
        kernel_state.register_derived("plugin.first", toy.own(rebuild_first))
        kernel_state.register_derived("plugin.second", toy.own(rebuild_second))
        saved = core.GameState(
            state({"keep": 7}).clock,
            state({"keep": 7}).characters,
            state({"keep": 7}).data,
            core.frozen_data(
                {
                    "plugin.transient": "drop-me",
                    "plugin.first": 999,
                    "plugin.second": 999,
                }
            ),
        )
        encoded = kernel_state.encode(saved)
        self.assertEqual(encoded["data"]["keep"], 7)
        for key in ("plugin.transient", "plugin.first", "plugin.second"):
            self.assertNotIn(key, encoded["data"])
        encoded["data"]["plugin.transient"] = "dirty-disk"
        encoded["data"]["plugin.first"] = "dirty-disk"
        encoded["data"]["plugin.second"] = "dirty-disk"
        decoded = kernel_state.decode(encoded, tagged=True)

        self.assertEqual(order, ["first", "second"])
        self.assertEqual(decoded.data.get("keep"), 7)
        for key in ("plugin.transient", "plugin.first", "plugin.second"):
            self.assertNotIn(key, decoded.data)
        self.assertNotIn("plugin.transient", decoded.index)
        self.assertEqual(decoded.index.get("plugin.first"), 1)
        self.assertEqual(decoded.index.get("plugin.second"), 1)

    def test_nested_maps_empty_hash_verified_and_literal_tag(self) -> None:
        """任意深度嵌套映射、空映射、$map 字面量、可哈希与已校验 O(1) 冻结往返均统一为持久化 Map"""
        hashable = core.frozen_data(
            {"n": 1, "f": Fraction(3, 4), "t": (2, core.frozen_data({"k": 9}))}
        )
        mixed = MappingProxyType(
            {
                "z": core.frozen_data(
                    {"inner": MappingProxyType({"b": 2, "a": 1})}
                ),
                "a": (core.EMPTY_DATA, MappingProxyType({})),
                "m": MappingProxyType({"$map": MappingProxyType({"x": 1})}),
            }
        )
        saved = state(
            {
                "hashable": hashable,
                "mixed": mixed,
                "empty_map": core.EMPTY_DATA,
                "empty_proxy": MappingProxyType({}),
                "map_tag": core.frozen_data(
                    {"$map": core.frozen_data({"x": 1})}
                ),
            }
        )
        self.write()
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        self.assertEqual(loaded, saved)
        assert loaded is not None

        got_hashable = loaded.data["hashable"]
        assert kernel_state_mod.is_persistent_map(got_hashable)
        self.assertEqual(hash(got_hashable), hash(hashable))
        self.assertTrue(kernel_state_mod._is_verified_map(got_hashable))
        self.assertIs(kernel_state_mod.frozen(got_hashable), got_hashable)
        self.assertIs(kernel_state_mod.frozen_data(got_hashable), got_hashable)

        got_mixed = loaded.data["mixed"]
        assert kernel_state_mod.is_persistent_map(got_mixed)
        self.assertTrue(kernel_state_mod._is_verified_map(got_mixed))
        inner_map = got_mixed["z"]
        assert kernel_state_mod.is_persistent_map(inner_map)
        self.assertTrue(kernel_state_mod._is_verified_map(inner_map))
        inner_child = inner_map["inner"]
        assert kernel_state_mod.is_persistent_map(inner_child)
        self.assertTrue(kernel_state_mod._is_verified_map(inner_child))
        self.assertEqual(dict(inner_child), {"b": 2, "a": 1})

        pair = got_mixed["a"]
        assert isinstance(pair, tuple)
        self.assertIs(pair[0], core.EMPTY_DATA)
        self.assertIs(pair[1], core.EMPTY_DATA)
        self.assertIs(loaded.data["empty_map"], core.EMPTY_DATA)
        self.assertIs(loaded.data["empty_proxy"], core.EMPTY_DATA)
        self.assertEqual(
            dict(cast(Map[str, Any], got_mixed["m"])["$map"]),
            {"x": 1},
        )
        self.assertIs(
            type(loaded.data["map_tag"]), kernel_state_mod.PersistentMap
        )

    def test_encode_omits_map_paths_and_derived_keys(self) -> None:
        """存档编码不再写出 map_paths，GameState.index 天然不落盘；解码将所有 JSON 对象统一还原为持久化 Map"""
        toy = Toy()
        self.enterContext(
            mock.patch.dict(
                derived_registry._derived,
                derived_registry._derived.copy(),
                clear=True,
            )
        )
        core.load((toy.module,))
        kernel_state.register_derived("plugin.map")
        bare = core.GameState(
            10,
            Map(
                {
                    "0": core.Character(
                        core.Action("0", core.idle.name, None, 10, 0)
                    )
                }
            ),
            core.frozen_data({"plain": {"k": 1}}),
            core.frozen_data({"plugin.map": core.frozen_data({"a": 2})}),
        )
        encoded = kernel_state.encode(bare)
        self.assertNotIn("map_paths", encoded)
        self.assertNotIn("plugin.map", encoded["data"])
        decoded = kernel_state.decode(encoded, tagged=True)
        self.assertIs(
            type(decoded.data["plain"]), kernel_state_mod.PersistentMap
        )
        self.assertTrue(
            kernel_state_mod._is_verified_map(decoded.data["plain"])
        )

    def test_non_string_mapping_keys_are_rejected(self) -> None:
        """整数键与元组键在编码前即报 TypeError，避免 json.dumps 静默强转丢项"""
        bad_values: tuple[tuple[str, object], ...] = (
            ("proxy int collision", MappingProxyType({0: 5, "0": 6})),
            ("map int key", Map({0: 5})),
            ("proxy tuple key", MappingProxyType({(1, 2): 5})),
            ("map tuple key", Map({(1, 2): 5})),
        )
        for name, bad in bad_values:
            with self.subTest(name):
                with self.assertRaises(TypeError):
                    kernel_values.encode_value(cast(core.JSON, bad))

    def test_legacy_v33_documents_with_or_without_map_paths_decode_to_uniform_maps(
        self,
    ) -> None:
        """无论旧 v33 存档缺省还是携带遗留 map_paths（含空表或过时路径），读档均静默解码为全树持久化 Map"""
        char_keys = (
            *abilities.PICKLED.values(),
            body_manage.KEY,
            flags.KEY,
            h_meters.KEY,
            inventory.ITEMS,
            needs.KEY,
            status.KEY,
        )
        global_keys = (
            economy.SHELVES,
            economy.SUPPLY,
            economy.TRADED,
            economy.TRADERS,
            economy.AUTO_TRADE,
            needs.NOISE,
            scene_state.CLOSED,
            tallies.KEY,
            warehouse.KEY,
        )
        doc: dict[str, Any] = {
            "version": upgrade.CURRENT,
            "clock": 100,
            "characters": {
                "0": {
                    "action": {
                        "action_id": core.idle.name,
                        "action_data": {"note": "v33"},
                        "start": 100,
                        "duration": 0,
                        "status": core.ActionStatus.FINISHED.value,
                        "interrupted_at": None,
                        "end_settled": True,
                    },
                    "data": {
                        **{k: {"z": 1, "a": 2} for k in char_keys},
                        "custom": {"z": 1, "a": 2},
                    },
                }
            },
            "data": {
                **{k: {"z": 1, "a": 2} for k in global_keys},
                economy.SHELVES: {
                    "5": {"10": {"u2": 6, "u1": 4}, "2": {"u3": 5}}
                },
                fridge.KEY: {fridge.MILK: {"z": 50, "a": 10}, fridge.URINE: {}},
                "unknown_global": {"b": 2, "a": 1},
            },
            "head": {"game_time": "2026-06-01T08:00:00", "save_time": ""},
        }
        os.makedirs(index.path(SAVE_ID), exist_ok=True)
        for label, payload in (
            ("without_map_paths", doc),
            ("empty_map_paths", {**doc, "map_paths": []}),
            (
                "stale_map_paths",
                {
                    **doc,
                    "map_paths": [
                        ["data", "missing"],
                        ["data", "scene.closed"],
                    ],
                },
            ),
        ):
            with self.subTest(label):
                with open(
                    index.file(SAVE_ID, index.SAVE_FILE), "w", encoding="utf-8"
                ) as f:
                    json.dump(payload, f, ensure_ascii=False)
                loaded, version = kernel_state.read(SAVE_ID)
                self.assertEqual(version, upgrade.CURRENT)
                assert loaded is not None
                cdata = loaded.characters["0"].data
                pm_cls = kernel_state_mod.PersistentMap
                for key in (*char_keys, "custom"):
                    self.assertIs(type(cdata[key]), pm_cls, key)
                for key in (*global_keys, "unknown_global"):
                    self.assertIs(type(loaded.data[key]), pm_cls, key)
                shelves = cast(Map[str, Any], loaded.data[economy.SHELVES])
                self.assertIs(type(shelves["5"]), pm_cls)
                self.assertIs(type(shelves["5"]["10"]), pm_cls)
                got_fridge = cast(Map[str, Any], loaded.data[fridge.KEY])
                self.assertEqual(
                    (
                        type(got_fridge),
                        type(got_fridge[fridge.MILK]),
                        type(got_fridge[fridge.URINE]),
                    ),
                    (pm_cls, pm_cls, pm_cls),
                )
                self.assertIs(
                    type(loaded.characters["0"].action.action_data), pm_cls
                )

    def test_v33_upgrade_preserves_food_bag_and_commission_order(self) -> None:
        """v33 升当前版在解码前将 food_bag 与 commission.ongoing 转为显式列表，保留顺序并剥离 map_paths"""
        u1 = "ffffffff-0000-0000-0000-000000000001"
        u2 = "00000000-0000-0000-0000-000000000002"
        idle = {
            "action_id": "kernel.Idle",
            "action_data": None,
            "start": 0,
            "duration": 0,
            "status": "finished",
            "interrupted_at": None,
            "end_settled": True,
        }
        bag_in = {
            u1: {"recipe": 1, "quality": 3},
            u2: {"recipe": 2, "quality": 5},
        }
        off_in = {
            u1: {"recipe": 3, "quality": 2},
            u2: {"recipe": 4, "quality": 4},
        }
        doc: dict[str, Any] = {
            "version": 33,
            "clock": 120,
            "map_paths": [["data", "scene.closed"]],
            "characters": {
                "0": {"action": idle, "data": {"inventory.food_bag": bag_in}}
            },
            "data": {
                "base.commission": {
                    "ongoing": {
                        "9": {"team": [1], "end": 200, "vehicles": []},
                        "2": {"team": [2], "end": 200, "vehicles": []},
                    },
                    "finished": [],
                    "shut_down": [],
                },
                "roster.offstage": {"5": {"inventory.food_bag": off_in}},
            },
            "head": {"game_time": "2026-06-01T08:00:00", "save_time": ""},
        }
        os.makedirs(index.path(SAVE_ID), exist_ok=True)
        with open(
            index.file(SAVE_ID, index.SAVE_FILE), "w", encoding="utf-8"
        ) as f:
            json.dump(doc, f, ensure_ascii=False)
        loaded, version = kernel_state.read(SAVE_ID)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded is not None
        bag = cast(Any, loaded.characters["0"].data["inventory.food_bag"])
        off_bag = cast(Any, loaded.data["roster.offstage"])["5"][
            "inventory.food_bag"
        ]
        ongoing = cast(Any, loaded.data["base.commission"])["ongoing"]
        self.assertEqual(tuple(k for k, _ in bag), (u1, u2))
        self.assertEqual(tuple(k for k, _ in off_bag), (u1, u2))
        self.assertEqual(tuple(k for k, _ in ongoing), ("9", "2"))
        encoded = kernel_state.encode(loaded)
        self.assertEqual(encoded["version"], upgrade.CURRENT)
        self.assertNotIn("map_paths", encoded)
