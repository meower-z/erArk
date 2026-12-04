"""
行为口上池桥接与等价性快速测试（test_talk_pools）
=================================================
验证 talk_pools 与旧版 handle_talk_sub + choice_talk_from_talk_data 的
选句输出、前提缓存与随机状态逐比特一致，以及配置载入监听解耦、嵌套桶
原位变更检测与跨桶去重、匿名插件条目行为回退、缺失显示设置默认值安全回退。
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, constant_promise
from Script.Design import event, game_time, handle_premise, talk
from Script.Kernel import core
from Script.Modules.domains import action_info, activity
from Script.Modules.gameplay_resolution import (
    library_service,
    narrative_hooks,
    talk_pools,
    ui_hooks,
    working,
)
from Script.Protocol.narrative_payloads import RichText, StoryPayload
from tests import snapshot, talk_rows
from tests.fast.base import FastTestCase

_LISTENER_PROBE = """
import json, sys
from unittest import mock
from Script.Config import game_config
from Script.Core import json_handle

rows = [
    {"cid": "t_init", "behavior_id": "chat", "adv_id": 0, "version": 1, "premise": "high_1", "context": "初始"},
    {"cid": "t_reload", "behavior_id": "chat", "adv_id": 0, "version": 1, "premise": "high_1", "context": "重载"},
]
cur = [rows[0]]

def fake_load(path):
    return {"Talk": {"data": [dict(cur[0])]}} if path == game_config.character_talk_path else {}

with mock.patch.object(json_handle, "load_json", side_effect=fake_load):
    game_config.load_talk()
    imported_on_load = "Script.Modules.gameplay_resolution.talk_pools" in sys.modules
    from Script.Modules.gameplay_resolution import talk_pools

    after_import = [e.entry_id for e in talk_pools.pool("chat").entries]
    talk_pools.register("chat", lambda _s: 1.0, lambda _s: "mod", entry_id="m1", source="mod")
    cur[0] = rows[1]
    for tbl in (
        game_config.config_talk,
        game_config.config_talk_data,
        game_config.config_talk_data_by_chara_adv,
        game_config.config_talk_premise_data,
    ):
        tbl.clear()
    game_config.reload_talk_data()
    after_reload = [(e.entry_id, e.source) for e in talk_pools.pool("chat").entries]

print(json.dumps({"imported": imported_on_load, "init": after_import, "reload": after_reload}))
"""


class TalkPoolsParityTest(FastTestCase):
    """talk_pools 桥接层等价性、同步检测与插件集成测试。"""

    def setUp(self) -> None:
        """构造玩家与干员角色，并隔离口上输出钩子与全局口上池状态。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(1, "阿米娅", adv=8001)
        self.enterContext(working.based_on(core.state()))
        activity.set_target(0, 1)
        self.emitted: list[str] = []

        def record_story(payload: StoryPayload) -> None:
            """收集剧情载荷里的富文本口上正文。"""
            for piece in payload.story:
                if isinstance(piece, RichText):
                    self.emitted.append(piece.text)

        self.enterContext(
            mock.patch.object(narrative_hooks, "_stories", [record_story])
        )
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting,
                {2: 1, 13: 3, 14: 10, 15: 5},
                clear=False,
            )
        )
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.character_text_version,
                {8001: 1},
                clear=False,
            )
        )
        self.addCleanup(talk_pools.ACTION_POOLS.clear)
        self.addCleanup(talk_pools._synced_behaviors.clear)

    def _assert_parity(
        self, character_id: int, behavior_id: str, seed: int
    ) -> None:
        """在相同随机种子下断言 talk_pools.sample_talk 与旧版选句输出、缓存及 RNG 状态一致。"""
        random.seed(seed)
        legacy_data, legacy_cache = talk.handle_talk_sub(
            character_id, behavior_id, {}
        )
        legacy_pick = talk.choice_talk_from_talk_data(legacy_data, behavior_id)
        legacy_state = random.getstate()

        random.seed(seed)
        text, tid, common_bid, pool_cache = talk_pools.sample_talk(
            character_id, behavior_id, {}
        )
        self.assertEqual((text, tid, common_bid), legacy_pick)
        self.assertEqual(pool_cache, legacy_cache)
        self.assertEqual(random.getstate(), legacy_state)

    def test_exact_parity_with_legacy_talk_selection_and_rng(self) -> None:
        """真实前提、特殊情境权重加成与纸娃娃回退下，与旧版选句结果及 RNG 逐比特一致。"""
        bid = constant.Behavior.CHAT
        gprem = constant_promise.Premise.GROUP_SEX_MODE_ON
        rows = (
            talk_rows.row(bid, "低权甲", premise="high_1&sys_0", cid="g_low_a"),
            talk_rows.row(bid, "低权乙", premise="high_1&sys_0", cid="g_low_b"),
            talk_rows.row(bid, "高权", premise="high_10&sys_0", cid="g_high"),
            talk_rows.row(
                bid, "特殊加成", premise=f"high_2&{gprem}", cid="g_special"
            ),
            talk_rows.row(bid, "无效", premise="high_10&sys_1", cid="g_off"),
            talk_rows.row(
                bid, "专属", premise="high_1&sys_0", adv_id=8001, cid="c_8001"
            ),
            talk_rows.row(
                bid, "他员", premise="high_10&sys_0", adv_id=9999, cid="c_9999"
            ),
        )
        with (
            talk_rows.only(*rows),
            mock.patch.dict(
                game_config.config_talk_common_cid_list_by_type,
                {bid: ["dummy_common"]},
                clear=False,
            ),
            mock.patch.object(
                handle_premise, "handle_group_sex_mode_on", return_value=1
            ),
            mock.patch.dict(
                constant.handle_premise_data,
                {gprem: lambda _cid: 1},
                clear=False,
            ),
        ):
            talk_pools.register_config_talks()
            for seed in range(40):
                self._assert_parity(0, bid, seed)

        self.assertEqual(len(game_config.config_talk), 0)
        self.assertEqual(talk_pools.sample_talk(0, bid, {})[:3], ("", "", None))

    def test_config_load_reload_hook_without_upward_import(self) -> None:
        """game_config 不向上导入玩法模块，预载入、重载与注销监听均按约定生效。"""
        proc = subprocess.run(
            [sys.executable, "-c", _LISTENER_PROBE],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertFalse(data["imported"])
        self.assertEqual(data["init"], ["t_init"])
        self.assertEqual(
            data["reload"],
            [["m1", "mod"], ["t_reload", talk_pools.CONFIG_TALK_SOURCE]],
        )

        def probe() -> None:
            return None

        game_config.register_talk_load_listener(probe)
        game_config.register_talk_load_listener(probe)
        self.addCleanup(game_config.unregister_talk_load_listener, probe)
        self.assertEqual(game_config._talk_load_listeners.count(probe), 1)
        game_config.unregister_talk_load_listener(probe)
        self.assertNotIn(probe, game_config._talk_load_listeners)

    def test_nested_bucket_mutation_sync_and_cross_bucket_dedup(self) -> None:
        """原位改动嵌套版本字典或 cid 列表会触发重同步，且同行为跨桶重名 cid 只登记一次。"""
        bid = constant.Behavior.CHAT
        row_a = talk_rows.row(bid, "旧通用", premise="high_1&sys_0", cid="a")
        row_b = talk_rows.row(bid, "新追加", premise="high_90&sys_0", cid="b")
        row_c = talk_rows.row(bid, "替换首项", premise="high_90&sys_0", cid="c")
        row_v2 = talk_rows.row(
            bid, "二版专属", premise="high_50&sys_0", adv_id=8001, cid="v2"
        )
        with talk_rows.only(row_a):
            self.assertEqual(talk_pools.sample_talk(0, bid, {})[0], "旧通用")
            for row in (row_b, row_c, row_v2):
                game_config.config_talk[row.cid] = row
                game_config.config_talk_premise_data[row.cid] = set(
                    row.premise.split("&")
                )

            adv_map = game_config.config_talk_data_by_chara_adv[bid]
            adv_map[0][1].append(row_b.cid)
            talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))
            pool_obj = talk_pools.get_pool(bid)
            assert pool_obj is not None
            self.assertEqual([e.entry_id for e in pool_obj.entries], ["a", "b"])

            adv_map[0][1][0] = row_c.cid
            talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))
            self.assertEqual([e.entry_id for e in pool_obj.entries], ["c", "b"])

            adv_map[8001] = {1: [row_c.cid], 2: [row_v2.cid, row_v2.cid]}
            with mock.patch.dict(
                normal_config.system_setting.character_text_version,
                {8001: 2},
                clear=False,
            ):
                talk_pools.sample_talk(0, bid, {}, rng=random.Random(1))
            self.assertEqual(
                [e.entry_id for e in pool_obj.entries], ["c", "b", "v2"]
            )

    def test_anonymous_plugin_entry_draw_triggers_active_behavior_hook(
        self,
    ) -> None:
        """空 entry_id 的纯函数插件条目中选后仍能解析当前行为并触发读书摘录钩子。"""
        bid = constant.Behavior.READ_BOOK
        activity.update_behavior(0, behavior_id=bid, book_id=9001)
        talk_pools.register(
            bid,
            lambda _s: 100.0,
            lambda _s: "匿名插件读书口上",
            source="anon_mod",
        )
        book_calls: list[int] = []
        with (
            talk_rows.only(),
            mock.patch.object(
                library_service,
                "book_excerpt",
                side_effect=book_calls.append,
            ),
        ):
            talk.handle_talk(0)
        self.assertEqual(book_calls, [9001])
        self.assertEqual(self.emitted, ["匿名插件读书口上"])

    def test_missing_draw_setting_keys_use_safe_defaults(self) -> None:
        """极简夹具缺少 draw_setting 键时安全采用默认值，不抛出 KeyError。"""
        bid = constant.Behavior.CHAT
        row = talk_rows.row(bid, "默认口上", premise="high_1&sys_0", cid="min")
        with (
            mock.patch.dict(
                normal_config.system_setting.draw_setting, {}, clear=True
            ),
            mock.patch.dict(
                game_config.config_talk_common_cid_list_by_type,
                {bid: ["dummy_common"]},
                clear=False,
            ),
        ):
            with talk_rows.only():
                self.assertEqual(
                    talk_pools.sample_talk(0, bid, {})[:3],
                    ("{" + bid + "}", "", bid),
                )
            with talk_rows.only(row):
                snap = talk_pools.build_talk_snapshot(0, bid, {})
                self.assertEqual(
                    (
                        snap.use_generic_talk,
                        snap.chara_talk_mult,
                        snap.special_mult,
                    ),
                    (True, 10, 5),
                )
                text2 = talk_pools.sample_talk(
                    0, bid, {}, rng=random.Random(3)
                )[0]
                self.assertIn(text2, {"默认口上", "{" + bid + "}"})

    def test_plugin_entry_coexists_with_config_talk_and_survives_reload(
        self,
    ) -> None:
        """外部插件直接登记到行为池的纯函数条目可被 handle_talk 抽中绘制，且配置重载后保留。"""
        bid = constant.Behavior.CHAT
        activity.update_behavior(0, behavior_id=bid)
        plugin_renders = 0

        def plugin_render(snapshot: talk_pools.TalkSnapshot) -> str:
            nonlocal plugin_renders
            plugin_renders += 1
            return f"插件口上：{snapshot.behavior_id}"

        talk_pools.register(
            bid,
            lambda s: 10000.0 if s.target_adv == 8001 else 0.0,
            plugin_render,
            entry_id="mod_test:chat_1",
            source="mod_test",
        )
        row = talk_rows.row(bid, "配置口上", premise="high_1&sys_0", cid="cfg")
        with talk_rows.only(row):
            talk_pools.register_config_talks()
            pool_obj = talk_pools.get_pool(bid)
            assert pool_obj is not None
            self.assertEqual(len(pool_obj), 2)

            random.seed(1)
            talk.handle_talk(0)
            self.assertEqual(plugin_renders, 1)
            self.assertEqual(self.emitted, [f"插件口上：{bid}"])

            talk_pools.register_config_talks()
            self.assertEqual(
                {entry.source for entry in pool_obj.entries},
                {"mod_test", talk_pools.CONFIG_TALK_SOURCE},
            )

    def test_version_generic_toggle_and_second_behavior_parity(self) -> None:
        """通用开关、干员文本版本过滤与二段行为快照字段均与旧版选句逻辑完全一致。"""
        bid = constant.Behavior.CHAT
        second_bid = "test_second_event"
        activity.update_behavior(0, behavior_id=bid)
        rows = (
            talk_rows.row(bid, "通用", premise="high_1&sys_0", cid="g_only"),
            talk_rows.row(
                bid, "专属v1", premise="high_1&sys_0", adv_id=8001, cid="c_v1"
            ),
            talk_rows.row(
                second_bid, "二段口上", premise="high_5&sys_0", cid="sec_line"
            ),
        )
        with talk_rows.only(*rows):
            talk_pools.register_config_talks()
            for draw2, ver in ((1, 1), (0, 1), (1, 0), (0, 0), (1, 2)):
                with (
                    self.subTest(draw2=draw2, ver=ver),
                    mock.patch.dict(
                        normal_config.system_setting.draw_setting,
                        {2: draw2},
                        clear=False,
                    ),
                    mock.patch.dict(
                        normal_config.system_setting.character_text_version,
                        {8001: ver},
                        clear=False,
                    ),
                ):
                    self._assert_parity(0, bid, 11)

            snap = talk_pools.build_talk_snapshot(
                0, second_bid, {}, unconscious_pass_flag=True
            )
            self.assertEqual(
                (
                    snap.behavior_id,
                    snap.action_behavior_id,
                    snap.unconscious_pass_flag,
                ),
                (second_bid, bid, True),
            )
            talk.handle_second_talk(0, second_bid)
            self.assertEqual(self.emitted, ["二段口上"])

    def test_move_plugin_greeting_uses_move_behavior_id_without_notice(
        self,
    ) -> None:
        """玩家移动触发同房非跟随干员的插件口上时按 MOVE 规则过滤并传给文本AI，不发二段提示也不误触原行为抑制。"""
        move = constant.Behavior.MOVE
        wait = constant.Behavior.WAIT
        activity.update_behavior(0, behavior_id=move)
        activity.update_behavior(1, behavior_id=wait)
        talk_pools.register(
            move,
            lambda s: 100.0 if s.character_id == 1 else 0.0,
            lambda _s: "移动问候",
            entry_id="mod_test:move_greet",
            source="mod_test",
        )
        payloads: list[StoryPayload] = []
        ai_calls: list[tuple[int, str, str, bool]] = []

        def spy_ai(
            cid: int,
            bid: str,
            text: str,
            *,
            translator: bool,
            prefix: tuple[object, ...] = (),
            base_style: str = "standard",
        ) -> str:
            ai_calls.append((cid, bid, text, translator))
            return text

        with (
            talk_rows.only(),
            mock.patch.object(narrative_hooks, "_stories", [payloads.append]),
            mock.patch.object(ui_hooks, "_text_ais", [spy_ai]),
            mock.patch.dict(
                normal_config.ai_setting.ai_chat_setting, {1: 1}, clear=False
            ),
            mock.patch.object(
                normal_config.ai_setting, "ai_chat_translator_setting", 0
            ),
            mock.patch.object(normal_config.config_normal, "language", "zh_CN"),
        ):
            with mock.patch.dict(
                normal_config.system_setting.draw_setting, {8: 0}, clear=False
            ):
                talk.handle_talk(0)
            self.assertEqual(payloads, [])
            self.assertEqual(ai_calls, [])
            self.assertFalse(
                action_info.get(1, "have_shown_waiting_in_now_instruct")
            )

            with mock.patch.dict(
                normal_config.system_setting.draw_setting, {8: 1}, clear=False
            ):
                talk.handle_talk(0)
                talk.handle_talk(0)

            self.assertEqual(len(payloads), 1)
            self.assertEqual(payloads[0].notice, ())
            self.assertEqual(
                [p.text for p in payloads[0].story if isinstance(p, RichText)],
                ["移动问候"],
            )
            self.assertEqual(ai_calls, [(1, move, "移动问候", False)])
            self.assertEqual(
                action_info.get(1, "move_talk_time"), game_time.now()
            )
            self.assertFalse(
                action_info.get(1, "have_shown_waiting_in_now_instruct")
            )

    def test_action_log_wrapper_forwards_move_behavior_id(self) -> None:
        """安装快照 ActionLog 包装器后，handle_talk 仍能正常记录口上并透传 MOVE 行为标识。"""
        move = constant.Behavior.MOVE
        wait = constant.Behavior.WAIT
        activity.update_behavior(0, behavior_id=move)
        activity.update_behavior(1, behavior_id=wait)
        talk_pools.register(
            move,
            lambda s: 100.0 if s.character_id == 1 else 0.0,
            lambda _s: "移动问候",
            entry_id="mod_test:move_greet",
            source="mod_test",
        )
        ai_calls: list[tuple[int, str, str, bool]] = []

        def spy_ai(
            cid: int,
            bid: str,
            text: str,
            *,
            translator: bool,
            prefix: tuple[object, ...] = (),
            base_style: str = "standard",
        ) -> str:
            ai_calls.append((cid, bid, text, translator))
            return text

        log = snapshot.ActionLog()
        with (
            talk_rows.only(),
            mock.patch.object(talk, "handle_talk_draw", talk.handle_talk_draw),
            mock.patch.object(event, "handle_event", event.handle_event),
            mock.patch.object(ui_hooks, "_text_ais", [spy_ai]),
            mock.patch.dict(
                normal_config.system_setting.draw_setting, {8: 1}, clear=False
            ),
            mock.patch.dict(
                normal_config.ai_setting.ai_chat_setting, {1: 1}, clear=False
            ),
            mock.patch.object(
                normal_config.ai_setting, "ai_chat_translator_setting", 0
            ),
            mock.patch.object(normal_config.config_normal, "language", "zh_CN"),
        ):
            log.install()
            talk.handle_talk(0)

        self.assertEqual(ai_calls, [(1, move, "移动问候", False)])
        self.assertEqual(
            log.take(), {"log.talk": [[1, "mod_test:move_greet", ""]]}
        )
