"""
群交、隐奸与露出面板交互测试
============================
SexSystemUiFreeTest 在无界面子进程中验证 Script.System.Sex_System 各模块无需界面即可导入。
GroupSexTemplatePanelTest 依托 PanelCase 验证 group_sex_panel 模板编辑面板的
开关、返回清理与重置按钮。
HiddenSexModePromptTest 验证隐奸模式提示经 Tk 渲染器交互时的选项过滤、发起行为与邀请失败状态。
ExhibitionismSexModePromptTest 验证露出模式提示经 Tk 渲染器交互时的发起行为与邀请失败状态。
SexModeRendererTest 验证 choose_sex_mode 在两类模式提示标识下的登记与绘制顺序。
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from unittest import mock

from Script.Core import constant, flow_handle
from Script.Design import instuct_judege
from Script.Modules.domains import flags, h_state, modes
from Script.Modules.gameplay_resolution import (
    group_sex_editor_service as editor,
)
from Script.Modules.gameplay_resolution import modal_hooks, sex_mode_service
from Script.Modules.tk_ui import choice_prompts, instruct_callbacks
from Script.Modules.tk_ui import player_pick
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt
from Script.UI.Moudle import draw
from Script.UI.Panel import group_sex_panel
from tests import kernel_data
from tests.fast.base import FastTestCase
from tests.fast.test_bondage_and_discovered_panels import (
    PARTNER,
    WIDTH,
    PanelCase,
)
from tests.ui_free_subprocess import ChildRun, run_ui_free

PACKAGE = "Script.System.Sex_System"
""" 待测 Sex_System 目录对应的点分包名。 """
MODULES = tuple(
    sorted(
        path.stem
        for path in Path(__file__)
        .resolve()
        .parents[2]
        .joinpath(*PACKAGE.split("."))
        .glob("*.py")
    )
)
""" 直接位于 PACKAGE 对应目录的已排序 .py 模块名元组。 """
LOAD_ALL = """
import importlib
for name in MODULES:
    module = PACKAGE if name == "__init__" else PACKAGE + "." + name
    try:
        importlib.import_module(module)
    except ImportError as error:
        payload[name] = repr(error)
    else:
        payload[name] = None
"""
""" 子进程脚本，导入 MODULES 各模块（__init__ 导入 PACKAGE），在 payload 中记 None 或 ImportError 文本。 """
FILLED = constant.Behavior.GROUP_SEX_END
""" 群交模板部位槽位测试所用的已有行为编号 constant.Behavior.GROUP_SEX_END。 """
JUDGE_FAILS = [0, 0, 0.0]
""" 替换 instuct_judege.calculation_instuct_judege 时表示邀请判定失败的返回值。 """


def template_a() -> dict[str, list[object]]:
    """
    返回玩家角色 0 的群交模板 A 中各部位槽位字典。
    Return arguments:
    dict[str, list[object]] -- 部位名到 [目标角色编号, 行为编号] 列表的映射，-1 表示未选
    """
    return h_state.view(0).group_sex_body_template_dict["A"][0]


class SexSystemUiFreeTest(FastTestCase):
    """Script/System/Sex_System 各模块的无界面子进程导入测试。"""

    child: ChildRun
    """ setUpClass 运行无界面子进程后保存的 ChildRun 结果。 """

    @classmethod
    def setUpClass(cls) -> None:
        """以 boot=True 调用 run_ui_free 运行 LOAD_ALL 导入 MODULES 各模块，并将结果存入 cls.child。"""
        cls.child = run_ui_free(
            f"PACKAGE = {PACKAGE!r}\nMODULES = {MODULES!r}\n{LOAD_ALL}",
            boot=True,
        )

    def test_modules_load_without_ui(self) -> None:
        """
        断言 MODULES 包含 __init__、drunk_sex_common 与 h_mode_common。
        断言 child.payload 中各模块均为 None，且子进程未尝试导入也未加载受拦截模块。
        """
        self.assertTrue(
            {"__init__", "drunk_sex_common", "h_mode_common"} <= set(MODULES)
        )
        self.assertEqual(self.child.payload, dict.fromkeys(MODULES))
        self.assertEqual(self.child.attempted, [])
        self.assertEqual(self.child.loaded, [])


class GroupSexTemplatePanelTest(PanelCase):
    """群交模板编辑面板（Edit_Group_Sex_Temple_Panel）的开关、返回清理与重置按钮测试。"""

    def show(self, *answers: str) -> None:
        """
        以 WIDTH 构造 Edit_Group_Sex_Temple_Panel，并经 run_panel 按预设应答驱动其 draw 方法。
        Keyword arguments:
        answers -- tuple[str, ...]，按顺序传给面板的预设按钮返回值
        Return arguments:
        None -- 无返回值
        """
        self.run_panel(
            group_sex_panel.Edit_Group_Sex_Temple_Panel(WIDTH).draw, *answers
        )

    def test_toggles_change_player_settings(self) -> None:
        """
        先断言角色 0 的 group_sex_lock_flag、npc_ai_type_in_group_sex、all_group_sex_temple_run 为 (False, 0, False)。
        点选「锁定群交模板」「调整干员行动」「轮流用副模板」「返回」后，断言这三项变为 (True, 1, True)。
        同时断言第 3 页可选返回值不含「切换」，第 4 页可选返回值包含「切换」。
        """
        fields = (
            "group_sex_lock_flag",
            "npc_ai_type_in_group_sex",
            "all_group_sex_temple_run",
        )
        before = tuple(h_state.get(0, name) for name in fields)
        self.assertEqual(before, (False, 0, False))
        self.show("锁定群交模板", "调整干员行动", "轮流用副模板", "返回")
        after = tuple(h_state.get(0, name) for name in fields)
        self.assertEqual(after, (True, 1, True))
        self.assertNotIn("切换", self.clicks.offers[2])
        self.assertIn("切换", self.clicks.offers[3])

    def test_back_clears_half_filled_slots(self) -> None:
        """
        将模板 A 的 mouth 槽位仅设目标为 PARTNER（断言为 [PARTNER, -1]），将 anal 槽位设为 [PARTNER, FILLED]。
        打开面板并应答「返回」后，断言 mouth 槽位清空为 [-1, -1]，且 anal 槽位保持 [PARTNER, FILLED]。
        """
        kernel_data.put(editor.set_target_chara, "A", "mouth", PARTNER)
        kernel_data.put(editor.set_target_chara, "A", "anal", PARTNER)
        kernel_data.put(editor.set_status, "A", "anal", FILLED)
        self.assertEqual(template_a()["mouth"], [PARTNER, -1])
        self.show("返回")
        self.assertEqual(template_a()["mouth"], [-1, -1])
        self.assertEqual(template_a()["anal"], [PARTNER, FILLED])

    def test_reset_button_clears_template(self) -> None:
        """
        先将模板 A 的 anal 槽位设为 [PARTNER, FILLED] 并断言该值已写入。
        打开面板并依次应答「重置模板」「返回」后，断言 anal 槽位变为 [-1, -1]。
        """
        kernel_data.put(editor.set_target_chara, "A", "anal", PARTNER)
        kernel_data.put(editor.set_status, "A", "anal", FILLED)
        self.assertEqual(template_a()["anal"], [PARTNER, FILLED])
        self.show("重置模板", "返回")
        self.assertEqual(template_a()["anal"], [-1, -1])


HIDDEN_LABELS = (
    "[1]不隐藏：双方身体均暴露在外，仅靠视线遮挡来避免被发现，容易被察觉",
    "[2]干员隐藏：博士不隐藏，干员藏起来不让别人看见，隐蔽程度中等",
    "[3]博士隐藏：干员不隐藏，博士藏起来不让别人看见，隐蔽程度中等",
    "[4]双方隐藏：博士和干员都藏起来不让别人看见，很难被察觉",
)
""" 隐奸模式 1 至 4 的完整选项显示文本元组。 """


class ModePanelCase(PanelCase):
    """模式选择提示与 Tk 渲染器交互测试基类，收集灰显文本并封装选指令与结算调用。"""

    def setUp(self) -> None:
        """初始化面板测试环境，并打桩 NormalDraw.draw 以收集 deep_gray 样式文本。"""
        super().setUp()
        self.grays: list[str] = []
        """ 记录绘制时样式为 deep_gray 的文本列表。 """
        self.enterContext(
            mock.patch.object(
                draw.NormalDraw, "draw", autospec=True, side_effect=self.gray
            )
        )

    def gray(self, shown: draw.NormalDraw) -> None:
        """
        在 NormalDraw 绘制调用中收集样式为 deep_gray 的文本。
        Keyword arguments:
        shown -- draw.NormalDraw，被调用 draw 方法的普通文本绘制对象
        Return arguments:
        None -- 无返回值
        """
        if shown.style == "deep_gray":
            self.grays.append(shown.text)

    def picked(
        self, show: Callable[[], object], answer: str
    ) -> Mapping[str, object]:
        """
        预设单次点击应答并在写入事务中调用 show，捕获 Chosen 异常并返回动作数据字典。
        Keyword arguments:
        show -- Callable[[], object]，触发模式选择的无参可调用对象
        answer -- str，传给点击桩的按钮返回键
        Return arguments:
        Mapping[str, object] -- Chosen 异常携带的 action_data 映射
        """
        self.clicks.answers = [answer]
        with kernel_data.writing(), self.assertRaises(
            player_pick.Chosen
        ) as raised:
            show()
        self.assertEqual(self.clicks.answers, [])
        data = raised.exception.action.action_data
        assert isinstance(data, Mapping)
        return data

    def shown(self, show: Callable[[], bool], answer: str) -> bool:
        """
        预设单次点击应答并在写入事务中调用 show，断言应答耗尽后返回其布尔结果。
        Keyword arguments:
        show -- Callable[[], bool]，触发模式选择并返回布尔值的可调用对象
        answer -- str，传给点击桩的按钮返回键
        Return arguments:
        bool -- show 返回的邀请失败标志
        """
        self.clicks.answers = [answer]
        failed = kernel_data.written(show)
        self.assertEqual(self.clicks.answers, [])
        return failed


class HiddenSexModePromptTest(ModePanelCase):
    """隐奸模式提示经 Tk 渲染器交互的按钮列表、灰显过滤与邀请失败测试。"""

    def test_mode_button_picks_ask_hidden_sex(self) -> None:
        """验证调试模式下展示四个隐奸按钮与返回键，点选 4 选定 ASK_HIDDEN_SEX。"""
        kernel_data.put(modes.set_debug, True)
        data = self.picked(lambda: sex_mode_service.ask_hidden(False), "4")
        self.assertEqual(self.clicks.offers, [["1", "2", "3", "4", "返回"]])
        self.assertEqual(self.clicks.pages, [[*HIDDEN_LABELS, "[返回]"]])
        self.assertEqual(data["behavior_id"], constant.Behavior.ASK_HIDDEN_SEX)

    def test_third_person_leaves_only_open_mode(self) -> None:
        """验证有清醒第三者时仅提供模式 1 与返回键，模式 2 至 4 以灰显文本绘制。"""
        back = self.shown(lambda: sex_mode_service.ask_hidden(False), "返回")
        self.assertFalse(back)
        self.assertEqual(self.clicks.offers, [["1", "返回"]])
        self.assertEqual(self.grays, list(HIDDEN_LABELS[1:]))

    def test_failed_invite_from_discovery(self) -> None:
        """验证被发现路径邀请失败时返回 True，且双方 hidden_sex_mode 保持 0。"""
        kernel_data.put(modes.set_debug, True)
        with mock.patch.object(
            instuct_judege,
            "calculation_instuct_judege",
            return_value=JUDGE_FAILS,
        ):
            failed = self.shown(lambda: sex_mode_service.ask_hidden(True), "4")
        self.assertTrue(failed)
        self.assertEqual(
            (
                flags.get(0, "hidden_sex_mode"),
                flags.get(PARTNER, "hidden_sex_mode"),
            ),
            (0, 0),
        )


class ExhibitionismSexModePromptTest(ModePanelCase):
    """露出模式提示经 Tk 渲染器交互的发起行为与邀请失败测试。"""

    def test_mode_button_picks_ask_exhibitionism_sex(self) -> None:
        """验证调试模式下展示四个露出按钮与返回键，点选 3 选定 ASK_EXHIBITIONISM_SEX。"""
        kernel_data.put(modes.set_debug, True)
        data = self.picked(
            lambda: sex_mode_service.ask_exhibitionism(False), "3"
        )
        self.assertEqual(self.clicks.offers, [["1", "2", "3", "4", "返回"]])
        self.assertEqual(
            data["behavior_id"], constant.Behavior.ASK_EXHIBITIONISM_SEX
        )

    def test_failed_invite_from_discovery(self) -> None:
        """验证被发现路径邀请失败时返回 True，且双方 exhibitionism_sex_mode 保持 0。"""
        kernel_data.put(modes.set_debug, True)
        with mock.patch.object(
            instuct_judege,
            "calculation_instuct_judege",
            return_value=JUDGE_FAILS,
        ):
            failed = self.shown(
                lambda: sex_mode_service.ask_exhibitionism(True), "3"
            )
        self.assertTrue(failed)
        self.assertEqual(
            (
                flags.get(0, "exhibitionism_sex_mode"),
                flags.get(PARTNER, "exhibitionism_sex_mode"),
            ),
            (0, 0),
        )


class SexModeRendererTest(FastTestCase):
    """instruct_callbacks.choose_sex_mode 渲染器登记与绘制顺序测试。"""

    def test_draw_sequence(self) -> None:
        """验证两类提示均由 choose_sex_mode 渲染，核对标题、正文、按钮、灰显与换行顺序。"""
        drawn: list[tuple[object, ...]] = []
        offers: list[list[str]] = []

        def record(shown: draw.NormalDraw) -> None:
            """按按钮、标题与普通文本分类记录一次绘制调用的字段到外层列表。"""
            if isinstance(shown, draw.CenterButton):
                drawn.append(("button", shown.text, shown.return_text))
            elif isinstance(shown, draw.TitleLineDraw):
                drawn.append(("title", shown.title))
            else:
                drawn.append(("text", shown.text, shown.style))

        def answer(return_list: list[str], *args: object) -> str:
            """记录 askfor_all 收到的返回键列表副本并返回末项作为模拟选择。"""
            offers.append(list(return_list))
            return return_list[-1]

        for shown in (
            draw.NormalDraw,
            draw.TitleLineDraw,
            draw.LeftButton,
            draw.CenterButton,
        ):
            self.enterContext(
                mock.patch.object(
                    shown, "draw", autospec=True, side_effect=record
                )
            )
        self.enterContext(mock.patch.object(flow_handle, "askfor_all", answer))
        options = (
            ChoiceOption("1", "[1]甲"),
            ChoiceOption("2", "[2]乙", "blocked"),
            ChoiceOption("back", "返回"),
        )
        normal = draw.NormalDraw.style
        for prompt_id in (
            sex_mode_service.HIDDEN_PROMPT_ID,
            sex_mode_service.EXHIBITIONISM_PROMPT_ID,
        ):
            with self.subTest(prompt_id=prompt_id):
                drawn.clear()
                self.assertIs(
                    choice_prompts.RENDERERS[prompt_id],
                    instruct_callbacks.choose_sex_mode,
                )
                prompt = ChoicePrompt(prompt_id, options, "正文", "标题")
                self.assertEqual(
                    modal_hooks.ask(prompt).selected_option_id, "back"
                )
                self.assertEqual(
                    drawn,
                    [
                        ("title", "标题"),
                        ("text", "正文", normal),
                        ("button", "[1]甲", "1"),
                        ("text", "\n", normal),
                        ("text", "[2]乙", "deep_gray"),
                        ("text", "\n", normal),
                        ("text", "\n", normal),
                        ("text", "\n", normal),
                        ("button", "[返回]", "返回"),
                    ],
                )
        self.assertEqual(offers, [["1", "返回"]] * 2)
