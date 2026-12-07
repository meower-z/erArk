"""
状态事件 GateFilter 迁移等价性与剪枝测试
========================================
- 线性参考预言机等价性：对比原线性分桶扫描与 GateFilter 预筛路径在真实事件表与多角色状态下的候选事件、权重与抽签结果。
- 剪枝与工作量下降断言：验证普通移动/等待 NPC 触发事件筛选时对玩家专属（sys_0）与子事件（option_son）前提的求值次数归零。
- 确定性顺序与缓存失效：验证全分桶顺序、触发记录掩码与底层配置表替换后的索引自动重建。
"""

import dataclasses
import random
from unittest import mock

from Script.Config import game_config
from Script.Core import constant, game_type
from Script.Design import event, handle_premise
from Script.Kernel import core
from Script.Modules.domains import (
    activity,
    flags,
    h_state,
    history,
    identity,
    relations,
)
from Script.Modules.gameplay_resolution import working
from tests import kernel_data
from tests.chara_activity import aim, place, stand
from tests.fast.base import FastTestCase
from tests.world import DEFAULT_SCENE


def _linear_event_oracle(
    character_id: int, event_before_instrust_flag: bool = False
) -> tuple[list[str], list[float]]:
    """原线性分桶扫描参考实现，返回 (候选事件id列表, 对应权重列表) 供等价性比对。"""
    behavior_id = activity.behavior(character_id).behavior_id
    if behavior_id not in game_config.config_event_status_data:
        return [], []
    self_adv = identity.of(character_id).adv
    target_adv = identity.of(activity.target(character_id)).adv
    buckets: dict[str, dict[int, list[str]]] = {
        "sys0": {},
        "sys1": {},
        "both": {},
        "any": {},
    }
    universal: list[str] = []
    for eid in game_config.config_event_status_data.get(behavior_id, ()):
        cfg = game_config.config_event[eid]
        if cfg.adv_id in {"", "0", 0}:
            universal.append(eid)
            continue
        eadv = int(cfg.adv_id)
        s0, s1 = "sys_0" in cfg.premise, "sys_1" in cfg.premise
        bname = (
            "both"
            if (s0 and s1)
            else ("sys0" if s0 else ("sys1" if s1 else "any"))
        )
        buckets[bname].setdefault(eadv, []).append(eid)
    candidates = list(universal)
    candidates += buckets["sys0"].get(target_adv, ())
    candidates += buckets["sys1"].get(self_adv, ())
    candidates += buckets["any"].get(self_adv, ())
    if target_adv != self_adv:
        candidates += buckets["any"].get(target_adv, ())
    if self_adv == target_adv:
        candidates += buckets["both"].get(self_adv, ())

    ids: list[str] = []
    weights: list[float] = []
    calc: dict[str, float] = {}
    for eid in candidates:
        now_weight: float = 1
        cfg = game_config.config_event[eid]
        if event_before_instrust_flag and cfg.type == 1:
            continue
        prem = cfg.premise
        if "this_event_in_triggered_record" in prem and not history.triggered(
            eid
        ):
            continue
        if "this_event_not_in_triggered_record" in prem and history.triggered(
            eid
        ):
            continue
        if (
            "this_event_in_today_triggered_record" in prem
            and not history.triggered_today(eid)
        ):
            continue
        if (
            "this_event_not_in_today_triggered_record" in prem
            and history.triggered_today(eid)
        ):
            continue
        if len(prem):
            now_weight, calc = handle_premise.get_weight_from_premise_dict(
                prem, character_id, calc, unconscious_pass_flag=True
            )
        if now_weight:
            ids.append(eid)
            weights.append(now_weight)
    return ids, weights


def _gate_filter_candidates(
    character_id: int, event_before_instrust_flag: bool = False
) -> tuple[list[str], list[float]]:
    """捕获 event.handle_event 新路径在抽签前送入 random.choices 的完整候选列表与权重。"""
    captured: list[tuple[list[str], list[float]]] = []
    orig_choices = random.choices

    def _spy_choices(population, weights=None, *, cum_weights=None, k=1):
        captured.append((list(population), list(weights or ())))
        return orig_choices(
            population, weights=weights, cum_weights=cum_weights, k=k
        )

    with mock.patch.object(event.random, "choices", _spy_choices):
        event.handle_event(character_id, event_before_instrust_flag)
    return captured[0] if captured else ([], [])


def _make_event(
    uid: str,
    behavior_id: str,
    *,
    kind: int = 1,
    adv_id: str = "",
    premise: dict[str, int] | None = None,
) -> game_type.Event:
    """构造测试用 Event 配置对象。"""
    ev = game_type.Event()
    ev.uid = uid
    ev.behavior_id = behavior_id
    ev.type = kind
    ev.adv_id = adv_id
    ev.premise = {} if premise is None else dict(premise)
    ev.text = "事件正文"
    ev.effect = {}
    return ev


class EventGateFilterTest(FastTestCase):
    """验证事件系统迁移到 GateFilter 后的等价性、剪枝效果与确定性顺序。"""

    def setUp(self) -> None:
        """初始化玩家与多名测试角色，并挂起工作态缓冲区。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "干员甲")
        self.world.chara(2, "干员乙")
        self.enterContext(working.based_on(core.state()))
        self.enterContext(mock.patch.object(event, "_event_index", {}))
        for cid in (0, 1, 2):
            place(cid, DEFAULT_SCENE)
        aim(0, 1)
        aim(1, 0)
        aim(2, 0)

    def _find_scene_with_tag(self, tag: str) -> list[str] | None:
        """查找包含指定 scene_tag 的第一个真实地图路径。"""
        for path_str, scene_data in constant.scene_data.items():
            if tag in scene_data.scene_tag:
                return (
                    path_str.split("\\")
                    if "\\" in path_str
                    else path_str.split("/")
                )
        return None

    def test_move_npc_prunes_player_and_option_son_premises(self) -> None:
        """验证普通移动 NPC 在 move 上触发 handle_event 时对 sys_0 与 option_son 的求值为零。"""
        stand(1, "move")
        other_scene = self._find_scene_with_tag("Corridor") or ["0", "0"]
        for scene in (other_scene, DEFAULT_SCENE):
            place(1, scene)
            for before_flag in (False, True):
                with (
                    mock.patch.object(
                        handle_premise,
                        "get_weight_from_premise_dict",
                        wraps=handle_premise.get_weight_from_premise_dict,
                    ) as spy_gw,
                    mock.patch.object(
                        handle_premise,
                        "handle_premise",
                        wraps=handle_premise.handle_premise,
                    ) as spy_hp,
                ):
                    self.assertIsNone(event.handle_event(1, before_flag))
                self.assertEqual(spy_gw.call_count, 0)
                self.assertEqual(spy_hp.call_count, 0)

    def test_wait_npc_and_no_event_behavior_prune_completely(self) -> None:
        """验证 wait 行为普通 NPC 及无配置事件行为（share_blankly）不触发前提计权。"""
        for beh in ("wait", "share_blankly"):
            stand(1, beh)
            with mock.patch.object(
                handle_premise,
                "get_weight_from_premise_dict",
                wraps=handle_premise.get_weight_from_premise_dict,
            ) as spy_gw:
                self.assertIsNone(event.handle_event(1, False))
                self.assertIsNone(event.handle_event(1, True))
            self.assertEqual(spy_gw.call_count, 0)

    def test_real_config_equivalence_across_diverse_states(self) -> None:
        """在真实事件表与多种角色状态下验证新旧路径候选事件与权重完全一致。"""
        ladies_scene = self._find_scene_with_tag("Ladies_Only")
        bar_scene = self._find_scene_with_tag("Bar")

        def _assert_same(cid: int, beh: str) -> None:
            stand(cid, beh)
            for before_flag in (False, True):
                self.assertEqual(
                    _gate_filter_candidates(cid, before_flag),
                    _linear_event_oracle(cid, before_flag),
                    msg=f"cid={cid} beh={beh} before={before_flag}",
                )

        for cid in (0, 1):
            for beh in ("move", "wait", "sleep", "rest", "end_h"):
                _assert_same(cid, beh)

        flags.set(1, help_buy_food=3)
        _assert_same(1, "move")
        flags.set(1, help_buy_food=0, help_make_food=2)
        _assert_same(1, "move")
        flags.set(1, help_make_food=0, npc_masturebate_for_player=1)
        _assert_same(1, "move")
        _assert_same(1, "wait")
        flags.set(1, npc_masturebate_for_player=0)

        if ladies_scene is not None:
            for cid in (0, 1):
                place(cid, ladies_scene)
                activity.update_behavior(cid, move_target=list(ladies_scene))
            _assert_same(0, "move")
            _assert_same(1, "move")
            for cid in (0, 1):
                place(cid, DEFAULT_SCENE)

        if bar_scene is not None:
            place(0, bar_scene)
            place(1, bar_scene)
        relations.assistant_character_id.set(0, 1)
        flags.set(1, is_follow=1)
        h_state.set(1, h_in_bathroom=True)
        for beh in ("move", "wait", "chat", "rest", "stroke"):
            _assert_same(0, beh)
            _assert_same(1, beh)

    def test_synthetic_buckets_order_triggered_records_and_rng_parity(
        self,
    ) -> None:
        """用全分桶与触发记录合成事件表验证候选顺序、权重与同随机种子抽签等价。"""
        beh = "synthetic_gate_event_beh"
        kernel_data.put(
            identity.put, dataclasses.replace(identity.of(1), adv=101)
        )
        kernel_data.put(
            identity.put, dataclasses.replace(identity.of(2), adv=202)
        )
        aim(1, 2)
        stand(1, beh)

        table = {
            "e_univ_1": _make_event(
                "e_univ_1", beh, kind=1, premise={"high_2": 1}
            ),
            "e_univ_2": _make_event(
                "e_univ_2", beh, kind=2, premise={"high_5": 1}
            ),
            "e_son": _make_event(
                "e_son", beh, kind=1, premise={"option_son": 1, "high_5": 1}
            ),
            "e_sys0_only": _make_event(
                "e_sys0_only", beh, kind=0, adv_id="202", premise={"sys_0": 1}
            ),
            "e_sys1_match": _make_event(
                "e_sys1_match",
                beh,
                kind=0,
                adv_id="101",
                premise={"sys_1": 1, "high_2": 1},
            ),
            "e_sys1_other": _make_event(
                "e_sys1_other", beh, kind=0, adv_id="999", premise={"sys_1": 1}
            ),
            "e_any_target": _make_event(
                "e_any_target", beh, kind=0, adv_id="202", premise={"high_1": 1}
            ),
            "e_any_self": _make_event(
                "e_any_self", beh, kind=0, adv_id="101", premise={"high_2": 1}
            ),
            "e_both": _make_event(
                "e_both",
                beh,
                kind=0,
                adv_id="101",
                premise={"sys_0": 1, "sys_1": 1},
            ),
            "e_trig_in": _make_event(
                "e_trig_in",
                beh,
                kind=0,
                premise={"this_event_in_triggered_record": 1},
            ),
            "e_trig_not_in": _make_event(
                "e_trig_not_in",
                beh,
                kind=0,
                premise={"this_event_not_in_triggered_record": 1},
            ),
            "e_today_in": _make_event(
                "e_today_in",
                beh,
                kind=0,
                premise={"this_event_in_today_triggered_record": 1},
            ),
            "e_today_not_in": _make_event(
                "e_today_not_in",
                beh,
                kind=0,
                premise={"this_event_not_in_today_triggered_record": 1},
            ),
        }
        with (
            mock.patch.object(game_config, "config_event", table),
            mock.patch.object(
                game_config, "config_event_status_data", {beh: list(table)}
            ),
        ):
            for before_flag in (False, True):
                exp = _linear_event_oracle(1, before_flag)
                act = _gate_filter_candidates(1, before_flag)
                self.assertEqual(act, exp)
                if "e_any_self" in act[0] and "e_any_target" in act[0]:
                    self.assertLess(
                        act[0].index("e_any_self"), act[0].index("e_any_target")
                    )

            history.trigger("e_trig_in")
            history.trigger("e_trig_not_in")
            history.trigger_today("e_today_in")
            history.trigger_today("e_today_not_in")
            for before_flag in (False, True):
                exp = _linear_event_oracle(1, before_flag)
                act = _gate_filter_candidates(1, before_flag)
                self.assertEqual(act, exp)
                self.assertIn("e_trig_in", act[0])
                self.assertNotIn("e_trig_not_in", act[0])
                self.assertIn("e_today_in", act[0])
                self.assertNotIn("e_today_not_in", act[0])

            for seed in range(20):
                random.seed(seed)
                exp_ids, exp_w = _linear_event_oracle(1, False)
                exp_pick = random.choices(exp_ids, weights=exp_w, k=1)[0]
                random.seed(seed)
                fired = event.handle_event(1, False)
                assert fired is not None
                self.assertEqual(fired.event_id, exp_pick)

    def test_cache_rebuilds_when_config_replaced(self) -> None:
        """验证替换 game_config.config_event_status_data 后索引自动失效并重建。"""
        beh = "synthetic_cache_beh"
        stand(1, beh)
        ev_a = _make_event("ev_a", beh, kind=2)
        ev_b = _make_event("ev_b", beh, kind=2)
        with (
            mock.patch.object(
                game_config, "config_event", {"ev_a": ev_a, "ev_b": ev_b}
            ),
            mock.patch.object(
                game_config, "config_event_status_data", {beh: ["ev_a"]}
            ),
        ):
            first = event.handle_event(1, True)
            assert first is not None
            self.assertEqual(first.event_id, "ev_a")
            with mock.patch.object(
                game_config, "config_event_status_data", {beh: ["ev_b"]}
            ):
                second = event.handle_event(1, True)
                assert second is not None
                self.assertEqual(second.event_id, "ev_b")
