"""
素质、能力、刻印与妊娠结算提示出口测试
====================================
各提示均以纯提示剧情包经 narrative_hooks.emit_story 发出，片段只带原有样式与文本宽度设置。
- 素质提示：验证酒量、手动获得与常用体位素质提示。
- 能力与刻印提示：验证能力升级、额外条件与刻印结算提示，无内容时不发包。
- 妊娠提示：验证受精判定提示、无内容的受精判定不发包与身体部位成长不发包。
- 阶段提示：验证妊娠与临盆阶段变化提示按文本宽度折行。
"""

import datetime
from unittest import mock

from Script.Config import game_config
from Script.Core import game_type, get_text
from Script.Design import game_time, handle_ability, handle_talent
from Script.Design import second_behavior
from Script.Kernel import core
from Script.Modules.domains import abilities, h_state, pregnancy, relations
from Script.Modules.gameplay_resolution import achievement_service
from plugins import working_buffer as working
from Script.Protocol.narrative_payloads import StoryPayload, Text
from Script.System.Pregnancy_System import pregnancy_constant, pregnancy_handle
from tests.fast.base import FastTestCase

TARGET = 1
""" 测试使用的目标角色编号（1）。 """
NAME = "测试干员"
""" 测试使用的目标角色名称。 """
MOTHER = 2
""" body_part_grow 测试中作为 TARGET 母亲关系的角色编号（2）。 """
MACHINE = 2
""" 机械种族编号（2）。 """
DRINK_EXP = 94
""" 饮酒经验编号（94）。 """
BODY_PART_TALENTS = range(126, 133)
""" body_part_grow 读取的素质编号范围（126~132）。 """
FALL_TALENT = 201
""" gain_talent 测试使用的陷落素质编号（201）。 """
POSITION_EXP = 141
""" 体位 1 对应的体位经验编号（141）。 """
POSITION_TALENT = 250
""" 体位 1 对应的体位喜好素质编号（250）。 """
INTIMACY = 32
""" 亲密能力编号（32），该能力由 0 级升至 1 级只需一种宝珠。 """
OBEDIENCE = 31
""" 顺从能力编号（31），该能力在 3 级升级时需屈服刻印达到 1 级。 """

_ = get_text._


def notice(text: str, use_text_width: bool = False) -> StoryPayload:
    """
    构造只含一段 Text 提示的纯提示剧情包。
    Keyword arguments:
    text -- str，提示文本
    use_text_width -- bool，是否按配置文本宽度折行，默认为 False
    Return arguments:
    StoryPayload -- 预期的纯提示剧情包
    """
    return StoryPayload(notice=(Text(text, use_text_width=use_text_width),))


class NoticeCase(FastTestCase):
    """提示出口测试基类，创建玩家角色并打开工作集，剧情包由小世界记入 self.world.stories。"""

    def setUp(self) -> None:
        """创建玩家角色并在当前内核状态上打开工作集。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))

    def assert_notices(self, *expected: StoryPayload) -> None:
        """
        核对小世界记下的纯提示剧情包与预期一致，略过只含剧情段的对话包。
        Keyword arguments:
        expected -- StoryPayload，按顺序预期的纯提示剧情包
        Return arguments:
        None -- 无返回值
        """
        got = [story for story in self.world.stories if story.story == ()]
        self.assertEqual(got, list(expected))


class TalentNoticeTest(NoticeCase):
    """handle_talent 素质提示的纯提示剧情包测试。"""

    def test_drink_talent_notices(self) -> None:
        """验证 chara_settle_drink_talent 在满足三档酒量条件时依次发出三条酒量素质结算提示。"""
        self.world.chara(TARGET, NAME)
        abilities.talent(TARGET)[360] = 1
        abilities.talent(TARGET)[353] = 0
        abilities.talent(TARGET)[354] = 0
        abilities.experience(TARGET)[DRINK_EXP] = 300
        handle_talent.chara_settle_drink_talent(TARGET)
        texts = (
            _(
                "\n{0}因为稍微习惯了酒精（饮酒经验>=30），因此对酒精的耐受力稍微提高了\n"
            ).format(NAME)
            + _("{0}失去了[酒量差]\n").format(NAME)
            + _("{0}获得了[酒量差]\n").format(NAME),
            _(
                "\n{0}因为经常饮酒（饮酒经验>=100），因此对酒精的耐受力提高了\n"
            ).format(NAME)
            + _("{0}失去了[酒量差]\n").format(NAME),
            _(
                "\n{0}因为长期性地饮酒（饮酒经验>=300），因此对酒精的耐受力大大提高了\n"
            ).format(NAME)
            + _("{0}获得了[好酒量]\n").format(NAME),
        )
        self.assert_notices(*map(notice, texts))

    def test_manual_gain_notice(self) -> None:
        """验证手动调用 gain_talent 授予 FALL_TALENT 时写入素质并发出一条获得提示。"""
        self.world.chara(TARGET, NAME)
        self.enterContext(
            mock.patch.object(achievement_service, "settle_and_notify")
        )
        handle_talent.gain_talent(TARGET, 1, FALL_TALENT)
        self.assertEqual(abilities.talent(TARGET)[FALL_TALENT], 1)
        name = game_config.config_talent[FALL_TALENT].name
        text = _("\n{0}获得了【{1}】\n").format(NAME, name)
        self.assert_notices(notice(text))

    def test_favorite_position_notice(self) -> None:
        """验证经验 POSITION_EXP 达到 100 时，settle_favorite_sex_position 返回 1 并发出一条提示。"""
        self.world.chara(TARGET, NAME)
        abilities.experience(TARGET)[POSITION_EXP] = 100
        self.assertEqual(handle_talent.settle_favorite_sex_position(TARGET), 1)
        position = game_config.config_sex_position_data[1].name
        talent = game_config.config_talent[POSITION_TALENT].name
        text = _("\n○{0}因为经常使用{1}体位，获得了【{2}】\n").format(
            NAME, position, talent
        )
        self.assert_notices(notice(text))


class AbilityNoticeTest(NoticeCase):
    """handle_ability 能力提示与 second_behavior 刻印提示的纯提示剧情包测试。"""

    def setUp(self) -> None:
        """在基类之上创建目标角色。"""
        super().setUp()
        self.world.chara(TARGET, NAME)

    def test_ability_upgrade_notice(self) -> None:
        """验证目标拥有亲密 0 级所需宝珠时，gain_ability 将该能力升至 1 级并发出一条升级提示。"""
        for need in game_config.config_ability_up_data[INTIMACY][0]:
            juel_key, amount = need.split("|")
            abilities.juel(TARGET)[int(juel_key[1:])] = int(amount)
        handle_ability.gain_ability(TARGET)
        self.assertEqual(abilities.ability(TARGET)[INTIMACY], 1)
        text = _("{0}的{1}提升到{2}级\n").format(
            NAME, game_config.config_ability[INTIMACY].name, "1"
        )
        self.assert_notices(notice(text))

    def test_extra_condition_notice(self) -> None:
        """验证顺从达到 3 级且缺少屈服刻印时，extra_ability_check 返回 0 并发出一条额外条件提示。"""
        abilities.ability(TARGET)[OBEDIENCE] = 3
        judge = handle_ability.extra_ability_check(OBEDIENCE, TARGET)
        self.assertEqual(judge, 0)
        text = (
            _("\n○顺从能力的提升需要额外满足以下条件：\n")
            + _("  屈服刻印等级大于等于{0}级\n").format(1)
            + _("  当前屈服刻印等级为{0}级\n").format(0)
        )
        self.assert_notices(notice(text))

    def test_no_extra_condition_sends_nothing(self) -> None:
        """验证没有额外条件的能力经 extra_ability_check 判定通过且不发包。"""
        self.assertEqual(
            handle_ability.extra_ability_check(INTIMACY, TARGET), 1
        )
        self.assert_notices()

    def test_mark_notice(self) -> None:
        """
        验证类型 0 状态的累计计数达到 20 时，mark_effect 将能力 13（快乐刻印）升至 2 级
        并返回以刻印二段行为为键的前置提示映射；没有新刻印时返回空字典且不发包。
        """
        happy = next(
            sid
            for sid, state in game_config.config_character_state.items()
            if state.type == 0
        )
        self.assertEqual(
            second_behavior.mark_effect(
                TARGET, game_type.CharacterStatusChange()
            ),
            {},
        )
        self.assert_notices()
        with h_state.editing(TARGET) as hs:
            hs.orgasm_count[happy] = [0, 20]
        notices = second_behavior.mark_effect(
            TARGET, game_type.CharacterStatusChange()
        )
        self.assertEqual(abilities.ability(TARGET)[13], 2)
        text = _("在快乐刻印的影响下，{0}的欲望提升至3级\n").format(NAME)
        self.assertEqual(notices, {"happy_mark_2": (Text(text + "\n"),)})
        self.assert_notices()


class PregnancyNoticeTest(NoticeCase):
    """pregnancy_handle 提示的纯提示剧情包测试。"""

    def test_machine_fertilization_notice(self) -> None:
        """验证 check_fertilization 在机械体无素质 171 分支中返回 None，并按文本宽度发出受精判定提示。"""
        self.world.chara(TARGET, NAME, race=MACHINE)
        abilities.talent(TARGET)[171] = 0
        with pregnancy.editing(TARGET) as preg:
            preg.ovulation_flag = True
            preg.fertilization_rate = 50
        self.assertEqual(pregnancy_handle.check_fertilization(TARGET), None)
        text = _("\n{0}是机械体，且未安装生育模组，无法受精\n").format(NAME)
        self.assert_notices(notice(text, use_text_width=True))

    def test_silent_fertilization_sends_nothing(self) -> None:
        """验证受精概率为 0 且未用避孕药时，check_fertilization 消费排卵标记、返回 None 且不发包。"""
        self.world.chara(TARGET, NAME)
        pregnancy.update(TARGET, ovulation_flag=True, fertilization_rate=0)
        self.assertEqual(pregnancy_handle.check_fertilization(TARGET), None)
        self.assertFalse(pregnancy.of(TARGET).ovulation_flag)
        self.assert_notices()

    def test_body_part_grow_sends_nothing(self) -> None:
        """验证素质 126~132 为 0 时，body_part_grow 返回空串且不发包。"""
        self.world.chara(MOTHER, "母亲")
        self.world.chara(TARGET, NAME)
        relations.mother_id.set(TARGET, MOTHER)
        for cid in (TARGET, MOTHER):
            for talent_id in BODY_PART_TALENTS:
                abilities.talent(cid)[talent_id] = 0
        self.assertEqual(pregnancy_handle.body_part_grow(TARGET), "")
        self.assert_notices()

    def test_stage_change_notices(self) -> None:
        """验证 check_pregnancy 与 check_near_born 达到对应天数时各发出一个按文本宽度折行的阶段转变提示包。"""
        self.world.chara(TARGET, NAME)
        abilities.talent(TARGET)[20] = 1
        for check, days in (
            (
                pregnancy_handle.check_pregnancy,
                pregnancy_constant.PREGNANCY_DAY,
            ),
            (
                pregnancy_handle.check_near_born,
                pregnancy_constant.PARTURIENT_DAY,
            ),
        ):
            when = game_time.now() - datetime.timedelta(days=days)
            pregnancy.update(TARGET, fertilization_time=when)
            check(TARGET)
        marks = (
            _("\n{0}从[受精]转变为[妊娠]\n").format(NAME),
            _("\n{0}从[妊娠]转变为[临盆]\n").format(NAME),
        )
        got = [story for story in self.world.stories if story.story == ()]
        self.assertEqual(len(got), len(marks))
        for story, mark in zip(got, marks, strict=True):
            match story.notice:
                case (Text(text=text, style=None, use_text_width=True),):
                    self.assertIn(mark, text)
                case other:
                    self.fail(f"unexpected notice {other!r}")
