"""
Script/Design 提示文本出口测试
==============================
- 提示出口：验证两个 Script/Design 模块的四处提示按预期参数经 ui_hooks.emit_notice 发出并由 Tk 回调绘制。
"""

from unittest import mock

from Script.Config import game_config, normal_config
from Script.Core import get_text
from Script.Design import clothing, handle_npc_ai_in_h
from Script.Kernel import core
from Script.Modules.domains import activity, flags, wardrobe
from Script.Modules.gameplay_resolution import ui_hooks, working
from Script.UI.Moudle import draw
from tests.fast.base import FastTestCase

TARGET = 1
""" 测试使用的目标角色编号（1）。 """
NAME = "测试干员"
""" 测试使用的目标角色名称。 """
PLAYER = "博士"
""" 测试使用的玩家角色名称。 """
SOCKS = 1002
""" 测试使用的袜子服装模板编号（1002）。 """

type Notice = tuple[str, str | None, bool]
""" 一条提示的参数元组类型，依次为文本、样式名与是否按文本宽度排版。 """

_ = get_text._


class DesignNoticeTest(FastTestCase):
    """两个 Script/Design 模块四处提示的 ui_hooks 派发参数与 Tk 回调绘制测试。"""

    def setUp(self) -> None:
        """
        创建玩家与目标角色，打开工作集，在已登记的提示回调旁追加记录回调，
        并拦截 NormalDraw 与 WaitDraw 的 draw 方法。
        """
        super().setUp()
        self.world.chara(0, PLAYER)
        self.world.chara(TARGET, NAME)
        self.enterContext(working.based_on(core.state()))
        self.notices: list[Notice] = []
        self.enterContext(
            mock.patch.object(
                ui_hooks, "_notices", [*ui_hooks._notices, self.record]
            )
        )
        self.drawn: list[tuple[str, float, str, str]] = []
        for cls in (draw.NormalDraw, draw.WaitDraw):
            self.enterContext(
                mock.patch.object(
                    cls, "draw", autospec=True, side_effect=self.keep
                )
            )

    def record(
        self, text: str, *, style: str | None, use_text_width: bool
    ) -> None:
        """
        记录一条经 ui_hooks.emit_notice 派发的提示参数。
        Keyword arguments:
        text -- str，提示文本
        style -- str | None，文本样式名，为 None 时使用默认样式
        use_text_width -- bool，是否按配置文本宽度排版
        Return arguments:
        None -- 无返回值
        """
        self.notices.append((text, style, use_text_width))

    def keep(self, now: draw.NormalDraw) -> None:
        """
        记录被拦截绘制对象的类名、宽度、样式与文本。
        Keyword arguments:
        now -- draw.NormalDraw，调用 draw 方法的绘制对象实例
        Return arguments:
        None -- 无返回值
        """
        self.drawn.append((type(now).__name__, now.width, now.style, now.text))

    def assert_notice(self, *expected: Notice) -> None:
        """
        依次核对 Tk 回调绘出的绘制对象列表与 ui_hooks 记录的提示列表。
        Keyword arguments:
        expected -- Notice，按顺序预期的提示参数元组
        Return arguments:
        None -- 无返回值
        """
        width = normal_config.config_normal.text_width
        self.assertEqual(
            self.drawn,
            [
                (
                    "NormalDraw",
                    width if use_text_width else 0,
                    style or draw.NormalDraw.style,
                    text,
                )
                for text, style, use_text_width in expected
            ],
        )
        self.assertEqual(self.notices, list(expected))

    def test_panties_notice(self) -> None:
        """验证 pl_get_chara_pan 获取目标内裤时，按文本宽度发出一条不等待确认的获得提示。"""
        cloth = wardrobe.of(TARGET).cloth_wear[9][-1]
        clothing.pl_get_chara_pan(TARGET)
        text = _("\n获得了{0}的{1}，可在藏品馆里纳入收藏\n").format(
            NAME, game_config.config_clothing_tem[cloth].name
        )
        self.assert_notice((text, None, True))

    def test_socks_notice(self) -> None:
        """验证 pl_get_chara_socks 获取目标袜子时，按文本宽度发出一条不等待确认的获得提示。"""
        wardrobe.set_part(TARGET, "cloth_wear", 10, [SOCKS])
        clothing.pl_get_chara_socks(TARGET)
        text = _("\n获得了{0}的{1}，可在藏品馆里纳入收藏\n").format(
            NAME, game_config.config_clothing_tem[SOCKS].name
        )
        self.assert_notice((text, None, True))

    def test_recover_notice(self) -> None:
        """
        验证交互对象的 unconscious_h 为 1 时，
        recover_from_unconscious_h 按文本宽度发出一条不等待确认的恢复提示。
        """
        activity.set_target(0, TARGET)
        flags.set(TARGET, unconscious_h=1)
        handle_npc_ai_in_h.recover_from_unconscious_h(0)
        text = _("\n{0}从无意识状态中恢复过来\n").format(NAME)
        self.assert_notice((text, None, True))

    def test_noise_wake_notice(self) -> None:
        """验证目标角色的 unconscious_h 为 2 时，wake_by_noise 按文本宽度发出一条不等待确认的唤醒提示。"""
        flags.set(TARGET, unconscious_h=2)
        handle_npc_ai_in_h.wake_by_noise(0, TARGET)
        text = _("\n{0}被{1}的动静吵醒了\n").format(NAME, PLAYER)
        self.assert_notice((text, None, True))
