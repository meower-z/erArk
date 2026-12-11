"""
叙事顺序与同事件合包回归测试（F2/F4/F5）
=======================================
- BornOrderingCopackTest（F2）：验证生产前分隔线→口上→等待文案同包按序、陈旧必显隔离与产后合包。
- PowerAchievementOrderTest（F4）：验证动力区结算摘要先于动力蚀刻章发出并可与相邻摘要合并。
- EjaculationAndSecondEffectCopackTest（F5）：验证玩家射精、寸止解放、独立 resolve_ejaculation、
  喷乳/漏尿/额外绝顶、多级与异地刻印以及 p_orgasm_small 内嵌被发现弹窗的合包与顺序。
"""

from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import constant, game_type, io_init, num
from Script.Design import basement, game_time, second_behavior, talk
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    activity,
    flags,
    h_meters,
    h_state,
    needs,
    power,
    pregnancy,
    tallies,
    warehouse,
)
from Script.Modules.gameplay_resolution import (
    born_service,
    ejaculation_service,
    hidden_sex_discovered,
    modal_hooks,
    narrative_hooks,
    pregnancy_hooks,
)
from plugins import working_buffer as working
from Script.Modules.tk_ui import narrative_callbacks
from Script.Protocol import (
    NarrativeOp,
    ScriptedUiPort,
    StoryPacket,
    SummaryPacket,
    TextOp,
    default_first_option,
)
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt
from Script.Protocol.modal_prompts import ChoiceResult
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.Settle import Second_effect as _Second_effect
from Script.Settle import default as settle_default
from tests import chara_abilities as ca
from tests import talk_rows
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import Rig

_ = _Second_effect
NPC = 1
""" 测试主干员编号（1）。 """
NPC2 = 2
""" 测试次干员编号（2）。 """


def ops_text(ops: tuple[NarrativeOp, ...]) -> str:
    """按顺序拼接叙事指令元组中的全部 TextOp 文本。"""
    return "".join(op.text for op in ops if isinstance(op, TextOp))


class BridgeCase(FastTestCase):
    """接入真实 Tk 叙事桥接与 ScriptedUiPort 的叙事包回归测试基类。"""

    def setUp(self) -> None:
        """创建协议端口、玩家与主干员，并接入 publish_story 与 publish_summary。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.world.chara(NPC, "阿米娅", adv=1)
        self.enterContext(working.based_on(core.state()))
        self.port = ScriptedUiPort(default_first_option(), session_id="s")
        self.enterContext(mock.patch.object(io_init, "_port", self.port))
        self.enterContext(
            mock.patch.object(
                narrative_hooks, "_stories", [narrative_callbacks.publish_story]
            )
        )
        self.enterContext(
            mock.patch.object(
                narrative_hooks,
                "_summaries",
                [narrative_callbacks.publish_summary],
            )
        )
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.draw_setting, {2: 1}, clear=False
            )
        )
        activity.set_target(0, NPC)
        activity.set_target(NPC, 0)

    def packets(self) -> list[StoryPacket | SummaryPacket]:
        """刷出端口缓冲并返回全部 StoryPacket 与 SummaryPacket。"""
        self.port.flush()
        return [
            ev
            for ev in self.port.events
            if isinstance(ev, (StoryPacket, SummaryPacket))
        ]

    def reset_events(self) -> None:
        """刷出并清空协议端口已记录事件。"""
        self.port.flush()
        self.port.events.clear()


class BornOrderingCopackTest(BridgeCase):
    """F2：生产前顺序与产后同包验证。"""

    def test_pre_birth_order_stale_drain_and_postpartum_copack(self) -> None:
        """验证生产前先排空陈旧必显，再单包依次发出分隔线→产前口上→等待文案，产后口上与结果同包后接蚀刻章。"""
        timeline: list[tuple[str, object]] = []
        real_publish = narrative_callbacks.publish_story

        def record_story(payload: StoryPayload) -> None:
            before = len(self.port.events)
            real_publish(payload)
            self.port.flush()
            for ev in self.port.events[before:]:
                if isinstance(ev, StoryPacket):
                    timeline.append(("story", ev))

        def answer(prompt: ChoicePrompt) -> ChoiceResult:
            timeline.append(("ask", prompt.prompt_id))
            return ChoiceResult(prompt.prompt_id, prompt.options[0].option_id)

        def name_child(ask_text: str, validate: object) -> str:
            timeline.append(("name", ask_text))
            return "小阿米娅"

        self.enterContext(
            mock.patch.object(narrative_hooks, "_stories", [record_story])
        )
        self.enterContext(mock.patch.object(modal_hooks, "_ask", answer))
        self.enterContext(
            mock.patch.object(pregnancy_hooks, "_name_input", name_child)
        )
        rows = (
            talk_rows.row("pregnancy", "陈旧妊娠必显口上。"),
            talk_rows.row("born", "产前紧握双手对话。"),
            talk_rows.row("postpartum", "产后安心微笑对话。"),
        )
        talent = ca.talent(NPC)
        talent[22] = 1
        talent[26] = 1
        pregnancy.update(NPC, fetus_count=1, acceleration_days=1.0)
        second_behavior.character_get_second_behavior(NPC, "pregnancy")
        with talk_rows.only(*rows):
            born_service.resolve_born(NPC)

        ask_idx = next(
            i
            for i, item in enumerate(timeline)
            if item == ("ask", born_service.WAIT_PROMPT_ID)
        )
        pre_packets = [ev for kind, ev in timeline[:ask_idx] if kind == "story"]
        self.assertEqual(len(pre_packets), 2)
        assert isinstance(pre_packets[0], StoryPacket)
        assert isinstance(pre_packets[1], StoryPacket)
        self.assertIn("陈旧妊娠必显口上。", ops_text(pre_packets[0].ops))
        pre_text = ops_text(pre_packets[1].ops)
        self.assertIn("-" * normal_config.config_normal.text_width, pre_text)
        self.assertLess(
            pre_text.index("----"), pre_text.index("产前紧握双手对话。")
        )
        self.assertLess(
            pre_text.index("产前紧握双手对话。"),
            pre_text.index("目送着她被推入产房"),
        )

        post_packets = [
            ev
            for kind, ev in timeline[ask_idx + 1 :]
            if kind == "story"
            and isinstance(ev, StoryPacket)
            and (
                "产后安心微笑对话。" in ops_text(ev.ops)
                or "从[临盆]转变为[产后]" in ops_text(ev.ops)
                or "获得蚀刻章" in ops_text(ev.ops)
            )
        ]
        self.assertGreaterEqual(len(post_packets), 2)
        post_text = ops_text(post_packets[0].ops)
        self.assertLess(
            post_text.index("产后安心微笑对话。"),
            post_text.index("从[临盆]转变为[产后]"),
        )
        self.assertIn("获得蚀刻章", ops_text(post_packets[1].ops))


class PowerAchievementOrderTest(BridgeCase):
    """F4：动力区结算摘要先于动力蚀刻章并可合并摘要测试。"""

    def test_power_summary_emits_before_power_achievements_and_merges(
        self,
    ) -> None:
        """验证 settle_semen 后执行 settle_office_work 时，两段摘要连续发出、动力蚀刻章在后且摘要同页合并。"""
        for rid in game_config.config_resouce:
            warehouse.set(rid, 0)
        tallies.set(tallies.SEMEN, 50)
        power.set_plant(aux_reactors=0, clean=(50, 50, 50))
        basement.settle_semen()
        basement.settle_office_work()
        pkts = self.packets()
        self.assertGreaterEqual(len(pkts), 3)
        self.assertIsInstance(pkts[0], SummaryPacket)
        self.assertIsInstance(pkts[1], SummaryPacket)
        self.assertIn("○动力区结算", ops_text(pkts[1].ops))
        self.assertIsInstance(pkts[2], StoryPacket)
        self.assertIn("获得蚀刻章", ops_text(pkts[2].ops))
        rig = Rig(h=400)
        rig.send(*pkts)
        unread = "".join(rig.surface.unread())
        self.assertIn("矿石病药材", unread)
        self.assertIn("○动力区结算", unread)


class EjaculationAndSecondEffectCopackTest(BridgeCase):
    """F5：射精、二段效果、多级/异地刻印与内嵌被发现弹窗合包测试。"""

    def setUp(self) -> None:
        """准备 H 状态与自动射精配置，避免测试进入部位选择弹窗。"""
        super().setUp()
        flags.set(0, is_h=True)
        flags.set(NPC, is_h=True)
        h_meters.set(
            0,
            eja=num.from_int(10000),
            eja_max=10000,
            semen=num.from_int(100),
            semen_max=100,
        )
        h_state.set(NPC, insert_position=6)
        self.enterContext(
            mock.patch.dict(
                normal_config.system_setting.base_setting,
                {3: 0, 11: 0},
                clear=False,
            )
        )

    def test_player_ejaculation_copacks_with_talk_before_achievement(
        self,
    ) -> None:
        """验证 check_second_effect(0) 将精液细节、闭合分隔线、博士射精与口上合一包，第一滴精在其后。"""
        saved = talk_rows.row("p_orgasm_small", "玩家射精口上正文。")
        with talk_rows.only(saved):
            second_behavior.check_second_effect(
                0, game_type.CharacterStatusChange()
            )
        pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertGreaterEqual(len(pkts), 2)
        first = ops_text(pkts[0].ops)
        dash = "-" * normal_config.config_normal.text_width
        self.assertEqual(first.count(dash), 2)
        self.assertLess(first.index("ml精液"), first.rindex(dash))
        self.assertLess(first.rindex(dash), first.index("博士射精"))
        self.assertLess(
            first.index("博士射精"), first.index("玩家射精口上正文。")
        )
        self.assertIn("第一滴精", ops_text(pkts[1].ops))

    def test_stop_endurance_shoot_and_standalone_resolve_order(self) -> None:
        """验证 handle_stop_endurance_shoot 与独立 resolve_ejaculation 均将蚀刻章置于闭合分隔线之后。"""
        h_state.set(0, endure_not_shot_count=1)
        saved = talk_rows.row("p_orgasm_normal", "解放射精口上。")
        with talk_rows.only(saved):
            settle_default.handle_stop_endurance_shoot(
                0, 1, game_type.CharacterStatusChange(), game_time.now()
            )
        pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertGreaterEqual(len(pkts), 2)
        body = ops_text(pkts[0].ops)
        self.assertIn("ml精液", body)
        self.assertIn("解放射精口上。", body)
        self.assertIn("第一滴精", ops_text(pkts[1].ops))

        self.reset_events()
        h_meters.set(0, semen=num.from_int(100), semen_max=100)
        with mock.patch.object(
            ejaculation_service.achievement_service,
            "settle_and_notify",
            side_effect=lambda *a: narrative_hooks.emit_milestone(
                StoryPayload(notice=(Text("射精章", style="gold_enrod"),))
            ),
        ):
            ejaculation_service.resolve_ejaculation()
        standalone = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertEqual(len(standalone), 2)
        dash = "-" * normal_config.config_normal.text_width
        self.assertEqual(ops_text(standalone[0].ops).count(dash), 2)
        self.assertIn("射精章", ops_text(standalone[1].ops))

    def test_second_effect_milk_pee_extra_orgasm_copack(self) -> None:
        """验证 b_orgasm_to_milk、u_orgasm_to_pee 与 extra_orgasm 各自将口上与效果提示合为一包。"""
        pregnancy.set_milk_max(NPC, 200)
        needs.set(NPC, milk=num.from_int(180), urine=num.from_int(180))
        h_state.set(NPC, extra_orgasm_count=2)
        rows = (
            talk_rows.row("b_orgasm_to_milk", "喷乳口上。"),
            talk_rows.row("u_orgasm_to_pee", "放尿口上。"),
            talk_rows.row("extra_orgasm", "额外绝顶口上。"),
        )
        cases = (
            ("b_orgasm_to_milk", "喷乳口上。", "喷出了"),
            ("u_orgasm_to_pee", "放尿口上。", "漏出了"),
            ("extra_orgasm", "额外绝顶口上。", "连续额外绝顶"),
        )
        with talk_rows.only(*rows):
            for bid, talk_txt, eff_txt in cases:
                with self.subTest(bid=bid):
                    self.reset_events()
                    activity.set_second_behavior(NPC, bid, 1)
                    second_behavior.second_behavior_effect(
                        NPC, game_type.CharacterStatusChange(), [bid]
                    )
                    pkts = [
                        p for p in self.packets() if isinstance(p, StoryPacket)
                    ]
                    self.assertEqual(len(pkts), 1)
                    joined = ops_text(pkts[0].ops)
                    self.assertLess(
                        joined.index(talk_txt), joined.index(eff_txt)
                    )

    def test_mark_effect_multilevel_and_offscene_copack(self) -> None:
        """验证多级苦痛刻印各自与对应口上同包，异地刻印未进必显者先发、进必显者与必显口上同包。"""
        abilities.ability(NPC)[15] = 0
        abilities.ability(NPC)[36] = 0
        abilities.ability(NPC)[17] = 3
        abilities.ability(NPC)[18] = 3
        lv2 = game_config.config_mark_up_data[22].need_state_all_value
        change = game_type.CharacterStatusChange()
        change.status_data[17] = num.from_int(lv2 // 5 + 1)
        rows = (
            talk_rows.row("pain_mark_1", "一级苦痛口上。"),
            talk_rows.row("pain_mark_2", "二级苦痛口上。"),
        )
        with talk_rows.only(*rows):
            second_behavior.check_second_effect(NPC, change)
        pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertEqual(len(pkts), 2)
        p1, p2 = ops_text(pkts[0].ops), ops_text(pkts[1].ops)
        self.assertLess(p1.index("受虐提升至1级"), p1.index("一级苦痛口上。"))
        self.assertLess(p2.index("受虐提升至3级"), p2.index("二级苦痛口上。"))

        self.reset_events()
        self.world.scene(["中枢", "休息室"])
        self.world.chara(NPC2, "能天使", ["中枢", "休息室"])
        abilities.ability(NPC2)[15] = 0
        abilities.ability(NPC2)[36] = 0
        abilities.ability(NPC2)[17] = 3
        abilities.ability(NPC2)[18] = 3
        off_change = game_type.CharacterStatusChange()
        off_change.status_data[17] = num.from_int(lv2 // 5 + 1)
        must_show_list = [
            cid
            for cid in game_config.config_behavior_must_show_cid_list
            if cid != "pain_mark_1"
        ]
        if "pain_mark_2" not in must_show_list:
            must_show_list.append("pain_mark_2")
        with (
            mock.patch.object(
                game_config,
                "config_behavior_must_show_cid_list",
                must_show_list,
            ),
            mock.patch.object(
                talk,
                "must_show_talk_check_with_notices",
                wraps=talk.must_show_talk_check_with_notices,
            ) as spy_with_notices,
            talk_rows.only(*rows),
        ):
            second_behavior.check_second_effect(NPC2, off_change)
        self.assertGreaterEqual(spy_with_notices.call_count, 1)
        self.assertEqual(activity.must_show(NPC2), [])
        off_pkts = [p for p in self.packets() if isinstance(p, StoryPacket)]
        self.assertEqual(len(off_pkts), 2)
        p1_off = ops_text(off_pkts[0].ops)
        self.assertIn("受虐提升至1级", p1_off)
        self.assertNotIn("一级苦痛口上。", p1_off)
        self.assertNotIn("受虐提升至3级", p1_off)
        p2_off = ops_text(off_pkts[1].ops)
        self.assertLess(
            p2_off.index("受虐提升至3级"), p2_off.index("二级苦痛口上。")
        )

    def test_sex_be_discovered_prompt_inside_p_orgasm_small_flushes_first(
        self,
    ) -> None:
        """验证 p_orgasm_small 效果触发被发现弹窗前先刷出射精与口上包及暂存蚀刻章。"""
        timeline: list[tuple[str, object]] = []
        real_publish = narrative_callbacks.publish_story

        def record_story(payload: StoryPayload) -> None:
            before = len(self.port.events)
            real_publish(payload)
            self.port.flush()
            for ev in self.port.events[before:]:
                if isinstance(ev, StoryPacket):
                    timeline.append(("story", ev))

        def ask_discovered(prompt: ChoicePrompt) -> ChoiceResult:
            timeline.append(("ask", prompt.prompt_id))
            return ChoiceResult(prompt.prompt_id, prompt.options[0].option_id)

        def trigger_discovered(
            cid: int, change_data: game_type.CharacterStatusChange
        ) -> None:
            modal_hooks.ask(
                ChoicePrompt(
                    hidden_sex_discovered.DISCOVERED_PROMPT_ID,
                    (ChoiceOption("hide", "装作无事"),),
                    "被发现了",
                    title="H中被发现",
                )
            )

        self.enterContext(
            mock.patch.object(narrative_hooks, "_stories", [record_story])
        )
        self.enterContext(
            mock.patch.object(modal_hooks, "_ask", ask_discovered)
        )
        saved = talk_rows.row("p_orgasm_small", "隐奸射精口上。")
        with (
            talk_rows.only(saved),
            mock.patch.dict(
                game_config.config_behavior_effect_data,
                {"p_orgasm_small": [99999]},
            ),
            mock.patch.dict(
                constant.settle_second_behavior_effect_data,
                {99999: trigger_discovered},
            ),
        ):
            second_behavior.check_second_effect(
                0, game_type.CharacterStatusChange()
            )
        ask_idx = next(
            i
            for i, item in enumerate(timeline)
            if item == ("ask", hidden_sex_discovered.DISCOVERED_PROMPT_ID)
        )
        pre_stories = [
            ev
            for kind, ev in timeline[:ask_idx]
            if kind == "story" and isinstance(ev, StoryPacket)
        ]
        self.assertGreaterEqual(len(pre_stories), 2)
        self.assertIn("隐奸射精口上。", ops_text(pre_stories[0].ops))
        self.assertIn("ml精液", ops_text(pre_stories[0].ops))
        self.assertIn("第一滴精", ops_text(pre_stories[1].ops))
