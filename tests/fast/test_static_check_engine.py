# -*- coding: UTF-8 -*-
"""
静态检查纯契约引擎、退化项退役、结构化严重级别与多线程安全测试
验证 check_state 与 IncrementalContractEngine 在不可变 GameState 上完全脱离实时全局状态，
分离 error 契约违例与 warning 建议，且多实例并发评估零竞态。
"""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import datetime
from typing import cast
from unittest import mock

from Script.Config import game_config
from Script.Core import num
from Script.Design import game_time
from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import (
    _store,
    abilities,
    activity,
    dirty,
    flags,
    hunger,
    identity,
    modes,
    needs,
    player_ability,
    pregnancy,
    roster,
    scene_state,
    status,
    warehouse,
    wardrobe,
)
from Script.Modules.gameplay_resolution import readonly
from plugins.game_state_invariant_check import (
    CheckFailure,
    IncrementalContractEngine,
    Severity,
    check_state,
    get_all_checks,
    get_check_specs,
)
from plugins.game_state_invariant_check.context_views import (
    DecodeCache,
    materialize_live_game,
)
from tests import kernel_data
from tests.fast.base import FastTestCase

RETIRED_IDS = (
    "NUM-01",
    "NUM-11",
    "CORE-02",
    "BEHAV-01",
    "BEHAV-03",
    "BEHAV-19",
    "BEHAV-20",
    "PLACE-01",
)


def set_char_key(
    game: core.GameState, cid: int, key: str, value: core.JSON
) -> core.GameState:
    """返回更新指定角色（在编或离场）单项数据键后的不可变 GameState。"""
    who = str(cid)
    if who in game.characters:
        return core.with_value(game, who, key, value)
    off = game.data.get(_store.OFFSTAGE)
    off_map: dict[str, core.JSON] = (
        dict(cast(Mapping[str, core.JSON], off))
        if isinstance(off, Mapping)
        else {}
    )
    rec = off_map.get(who)
    rec_map: dict[str, core.JSON] = (
        dict(cast(Mapping[str, core.JSON], rec))
        if isinstance(rec, Mapping)
        else {}
    )
    rec_map[key] = value
    off_map[who] = rec_map
    return core.with_value(game, None, _store.OFFSTAGE, off_map)


def build_bulk_game(
    base_clock: int, active_count: int, offstage_count: int
) -> core.GameState:
    """构造含玩家、active_count 名在编干员与 offstage_count 名离场角色的不可变 GameState。"""
    ability_map = kernel_state.frozen_data(
        {str(k): 0 for k in game_config.config_ability}
    )
    exp_map = kernel_state.frozen_data(
        {str(k): 0 for k in game_config.config_experience}
    )
    juel_map = kernel_state.frozen_data(
        {str(k): 0 for k in game_config.config_juel}
    )
    talent_map = kernel_state.frozen_data(
        {str(k): 0 for k in game_config.config_talent}
    )
    status_cfg = getattr(game_config, "status_data", {})
    status_map = kernel_state.frozen_data(
        {str(k): 0 for k in status_cfg} if isinstance(status_cfg, dict) else {}
    )
    cloth_default = kernel_state.frozen(_store.default_for(wardrobe.KEY))
    needs_default = kernel_state.frozen_data(
        {
            "tired": num.from_int(10),
            "urine": num.Num(0),
            "milk": num.Num(0),
            "hit": num.from_int(500),
            "hit_max": 1000,
            "mana": num.from_int(500),
            "mana_max": 1000,
            "sanity": num.from_int(50),
            "sanity_max": 100,
            "angry": 0,
            "sleep": num.Num(0),
            "desire": 0,
            "drunk": num.Num(0),
        }
    )
    beh_default = kernel_state.frozen_data(
        {
            "behavior_id": "share_blankly",
            "start_time": base_clock,
            "duration": 5,
        }
    )
    pos_default = ("中枢", "博士房间")
    shared_data = kernel_state.frozen_data(
        {
            abilities.ABILITY: ability_map,
            abilities.EXPERIENCE: exp_map,
            abilities.JUEL: juel_map,
            abilities.TALENT: talent_map,
            status.KEY: status_map,
            wardrobe.KEY: cloth_default,
            needs.KEY: needs_default,
            hunger.KEY: num.from_int(100),
            activity.BEHAVIOR: beh_default,
            activity.POSITION: pos_default,
            activity.TARGET: 0,
            pregnancy.KEY: kernel_state.frozen_data({"milk_max": 200}),
        }
    )
    act0 = core.Action(
        who="0", action_id="", action_data=None, start=base_clock, duration=0
    )
    chars_mut = kernel_state.EMPTY_CHARACTERS.mutate()
    ident_batch = kernel_state.MapBatch()
    off_batch = kernel_state.MapBatch()
    base_ident = kernel_state.frozen_data(
        {
            "name": "干员",
            "sex": 2,
            "talk_size": 0,
            "text_color": "#ffffff",
            "birthday": (2000, 1, 1),
            "adv": 0,
            "profession": 0,
            "race": 0,
            "token_text": "",
        }
    )
    ident_batch["0"] = kernel_state.map_set(base_ident, "name", "博士")
    chars_mut["0"] = core.Character(action=act0, data=shared_data)
    for cid in range(1, active_count + 1):
        who = str(cid)
        ident_batch[who] = base_ident
        chars_mut[who] = core.Character(
            action=core.Action(
                who=who,
                action_id="",
                action_data=None,
                start=base_clock,
                duration=0,
            ),
            data=shared_data,
        )
    start_off = active_count + 1
    for cid in range(start_off, start_off + offstage_count):
        who = str(cid)
        ident_batch[who] = base_ident
        off_batch[who] = shared_data

    stock_map = kernel_state.frozen_data(
        {str(k): 0 for k in game_config.config_resouce}
    )
    gdata = kernel_state.frozen_data(
        {
            identity.KEY: ident_batch.finish(),
            _store.OFFSTAGE: off_batch.finish(),
            warehouse.KEY: stock_map,
            "ticked": base_clock,
            "settled_day": 0,
        }
    )
    game = core.GameState(
        clock=base_clock,
        characters=chars_mut.finish(),
        data=gdata,
    )
    game = roster.rebuild_state(game)
    return scene_state.rebuild_state(game)


class PureContractAndSeverityTest(FastTestCase):
    """纯函数契约隔离性、退化项退役、结构化严重级别与多线程安全测试。"""

    def test_retired_checks_removed_and_specs_pure(self) -> None:
        """退化与重复检查已退役，其余全部已注册检查均声明了方向 A 依赖元数据。"""
        all_checks = get_all_checks()
        specs = get_check_specs()
        for retired in RETIRED_IDS:
            self.assertNotIn(retired, all_checks)
            self.assertNotIn(retired, specs)
        self.assertGreater(len(specs), 240)
        for cid, spec in specs.items():
            self.assertTrue(spec.accepts_ctx, f"{cid} 未接入 CheckContext")
            self.assertFalse(spec.deps.always_run, f"{cid} 未声明精确依赖")

    def test_pure_check_state_isolated_from_live_globals(self) -> None:
        """check_state 只依赖传入 GameState，不受实时全局状态影响且不写全局读缓存。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        snap_clean = build_bulk_game(clock, active_count=2, offstage_count=1)
        snap_bad = set_char_key(snap_clean, 1, activity.TARGET, 999999)

        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.scratch():
            modes.set_debug(True)
            readonly._views.clear()
            identity._built.clear()
            rep_clean = check_state(snap_clean, include_external_config=False)
            rep_bad = check_state(snap_bad, include_external_config=False)
            self.assertEqual(len(readonly._views), 0)
            self.assertEqual(len(identity._built), 0)

        self.assertNotIn("PLACE-16", {f.check_id for f in rep_clean.errors})
        self.assertIn("PLACE-16", {f.check_id for f in rep_bad.errors})

    def test_structured_severity_and_mind_18_fix(self) -> None:
        """分离 error 与 warning，验证 CheckReport.ok、debug 降级与 MIND-18 修复。"""
        inferred = CheckFailure("TEST-W", "warn", "[warning] advisory", [])
        self.assertIs(inferred.severity, Severity.WARNING)
        self.assertTrue(inferred.is_warning)

        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        base = build_bulk_game(clock, active_count=2, offstage_count=0)
        base_needs = cast(
            Mapping[str, core.JSON], base.characters["1"].data[needs.KEY]
        )

        warn_only = set_char_key(
            base,
            1,
            needs.KEY,
            kernel_state.map_set(base_needs, "urine", num.from_int(350)),
        )
        rep_warn = check_state(warn_only, check_ids=("NUM-28", "NUM-29"))
        self.assertTrue(rep_warn.ok)
        self.assertEqual(rep_warn.errors, ())
        self.assertEqual([f.check_id for f in rep_warn.warnings], ["NUM-29"])
        self.assertFalse(rep_warn.warnings[0].message.startswith("[warning] "))

        err_state = set_char_key(
            base, 1, needs.KEY, kernel_state.map_set(base_needs, "urine", -5)
        )
        rep_err = check_state(err_state, check_ids=("NUM-28", "NUM-29"))
        self.assertFalse(rep_err.ok)
        self.assertEqual([f.check_id for f in rep_err.errors], ["NUM-28"])

        p24_base = set_char_key(base, 0, flags.KEY, {"is_follow": 1})
        rep_p24_err = check_state(p24_base, check_ids=("PLACE-24",))
        self.assertEqual(len(rep_p24_err.errors), 1)
        p24_dbg = core.with_value(p24_base, None, modes.DEBUG, True)
        rep_p24_warn = check_state(p24_dbg, check_ids=("PLACE-24",))
        self.assertTrue(rep_p24_warn.ok)
        self.assertEqual(len(rep_p24_warn.warnings), 1)

        room = ("中枢", "博士房间")
        m18_ok = set_char_key(
            base, 0, player_ability.KEY, {"air_hypnosis_position": room}
        )
        m18_ok = set_char_key(m18_ok, 1, flags.KEY, {"unconscious_h": 5})
        self.assertEqual(
            check_state(m18_ok, check_ids=("MIND-18",)).warnings, ()
        )
        m18_bad = set_char_key(
            m18_ok, 1, activity.POSITION, ("中枢", "控制中枢")
        )
        rep_m18 = check_state(m18_bad, check_ids=("MIND-18",))
        self.assertEqual([f.check_id for f in rep_m18.warnings], ["MIND-18"])

    def test_concurrent_thread_safety(self) -> None:
        """多个线程各自持有独立 IncrementalContractEngine 并发评估不同快照无竞态。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        base = build_bulk_game(clock, active_count=4, offstage_count=2)
        snaps = [replace(base, clock=clock + i * 5) for i in range(4)]
        snaps[1] = set_char_key(snaps[1], 1, activity.TARGET, 88888)
        n2 = cast(
            Mapping[str, core.JSON], snaps[2].characters["2"].data[needs.KEY]
        )
        snaps[2] = set_char_key(
            snaps[2], 2, needs.KEY, kernel_state.map_set(n2, "urine", -1)
        )
        expected = [
            check_state(s, include_external_config=False).failures
            for s in snaps
        ]

        def worker(idx: int) -> None:
            engine = IncrementalContractEngine()
            for step in range(4):
                target_idx = (idx + step) % len(snaps)
                rep = engine.evaluate(
                    snaps[target_idx], include_external_config=False
                )
                if rep.failures != expected[target_idx]:
                    raise AssertionError(f"thread {idx} step {step} mismatch")

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(worker, i) for i in range(4)]
            for fut in futs:
                fut.result()

    def test_body_12_and_32_aggregate_single_warning(self) -> None:
        """BODY-12 与 BODY-32 多角色命中时均聚合为至多一条 warning。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        base = build_bulk_game(clock, active_count=3, offstage_count=0)
        flow: tuple[core.JSON, ...] = (
            {
                "source": {"type": 1, "id": 1},
                "targets": ({"type": 2, "id": 0, "remaining_volume": 10},),
            },
        )
        dirty_bad = kernel_state.frozen_data(
            {
                "body_semen": {"1": (num.from_int(20), 1, 5)},
                "semen_flow": flow,
            }
        )
        base_cloth = cast(
            Mapping[str, core.JSON], base.characters["1"].data[wardrobe.KEY]
        )
        cloth_empty = kernel_state.map_set(
            base_cloth, "cloth_wear", kernel_state.frozen_data({"1": ()})
        )
        g = set_char_key(base, 1, dirty.KEY, dirty_bad)
        g = set_char_key(g, 1, wardrobe.KEY, cloth_empty)
        g = set_char_key(g, 2, dirty.KEY, dirty_bad)
        g = set_char_key(g, 2, wardrobe.KEY, cloth_empty)
        rep = check_state(g, check_ids=("BODY-12", "BODY-32"))
        self.assertTrue(rep.ok)
        self.assertEqual(
            [w.check_id for w in rep.warnings], ["BODY-12", "BODY-32"]
        )
        self.assertEqual(rep.warnings[0].involved_character_ids, [1, 2])
        self.assertEqual(rep.warnings[1].involved_character_ids, [1, 2])

    def test_materialize_live_game_drops_forgotten_pending(self) -> None:
        """materialize_live_game 对先写离场再 forget 的离场角色应保持已删除。"""
        clock = game_time.minutes(datetime.datetime(2020, 9, 10, 10, 0))
        base = build_bulk_game(clock, active_count=2, offstage_count=2)
        w = core.World.from_game_state(base, schema.default_schema())
        with mock.patch.object(core, "world", return_value=w):
            with w.transaction():
                _store.put("3", activity.TARGET, 1)
                _store.forget_offstage(w, "3")
            snap = materialize_live_game()
        self.assertNotIn("3", snap.characters)
        off = snap.data.get(_store.OFFSTAGE)
        self.assertIsInstance(off, Mapping)
        self.assertNotIn("3", cast(Mapping[str, object], off))

    def test_decode_cache_reuses_equal_tuples_without_dead_entry_growth(
        self,
    ) -> None:
        """DecodeCache 对等值新元组应命中复用、区分元素类型且不为不可哈希元组堆积死条目。"""
        cache = DecodeCache(max_entries=16)
        calls = 0

        def build(val: tuple[object, ...]) -> tuple[object, ...]:
            nonlocal calls
            calls += 1
            return tuple((x, type(x)) for x in val)

        t1 = tuple([1, 2, 3])
        t2 = tuple([1, 2, 3])
        self.assertIsNot(t1, t2)
        first = cache.get_or_build("active_set", t1, lambda: build(t1))
        second = cache.get_or_build("active_set", t2, lambda: build(t2))
        self.assertIs(second, first)
        self.assertEqual(calls, 1)
        self.assertEqual(len(cache._entries), 1)

        t_bool = (True, 2, 3)
        third = cache.get_or_build("active_set", t_bool, lambda: build(t_bool))
        self.assertNotEqual(third, first)
        self.assertEqual(calls, 2)

        unhashable = ({"k": 1},)
        res = cache.get_or_build("unhashable", unhashable, lambda: "ok")
        self.assertEqual(res, "ok")
        self.assertEqual(len(cache._entries), 2)
