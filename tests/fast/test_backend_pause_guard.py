"""
后端阅读停顿守卫测试
====================
通过语法树扫描检查后端调用的停顿关键字参数、Script 下的禁用停顿名称与 Script/Modules/tk_ui 下的等待原语。
同时在协议端口运行无界面短局，验证行动结算与跨日结算不发出协议层 Pause 请求。
"""

import ast
import importlib.util
import re
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path
from unittest import mock

from Script.Core import constant, io_init
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.gameplay_resolution import new_game_service, time_hooks
from Script.Protocol import (
    Pause,
    RenderChunk,
    ScriptedUiPort,
    TextOp,
    UiRequest,
    UiResponse,
    default_first_option,
)
from Script.Settle import all_effects, past_day_settle
from Script.System.Instruct_System import handle_instruct
from Script.UI.Moudle import draw, view
from tests import kernel_data
from tests.chara_activity import aim
from tests.fast.base import FastTestCase
from tests.fast.test_backend_ui_boundary_guard import ROOT, guarded_files
from tests.world import act, set_clock

EFFECTS = all_effects
""" 保留 Script.Settle.all_effects 模块引用，使导入时注册行动结算所需的效果处理函数 """
TK_UI = "Script/Modules/tk_ui"
""" Tk 回调层源码的仓库相对目录路径 """
PAUSE_KEYWORDS = frozenset({"wait", "wait_flag", "trailing_wait", "pause"})
""" 后端调用中禁止传入的阅读停顿关键字参数名集合 """
KEYWORD_NEEDLE = re.compile(rb"\b(?:wait|wait_flag|trailing_wait|pause)\s*=")
""" 解析语法树前用于预筛 PAUSE_KEYWORDS 关键字赋值片段的字节正则 """
SPARED_CALLS = frozenset({"shutdown"})
""" 关键字扫描跳过检查的属性调用方法名集合 """
RETIRED_NAMES = frozenset(
    {
        "emit_line_wait_text",
        "on_line_wait_text",
        "LineWaitText",
        "_line_wait_texts",
        "say_wait",
        "LineFeedWaitDraw",
        "LeftDrawTextListWaitPanel",
    }
)
""" Script 目录下禁止出现的阅读停顿相关符号与键名集合 """
TK_UI_WAITS = frozenset(
    {
        "WaitDraw",
        "LineFeedWaitDraw",
        "LeftDrawTextListWaitPanel",
        "askfor_wait",
        "wait_continue",
    }
)
""" TK_UI 目录下禁止引用的点击等待绘制类与等待函数名集合 """
TURNS = (
    constant.Instruct.CHAT,
    constant.Instruct.STROKE,
    constant.Instruct.WAIT,
)
""" 跨日结算前依次执行的指令常量序列 """

type Finding = tuple[int, str]
""" 单条静态扫描命中记录的 (行号, 命中说明) 元组类型 """


def needle(names: frozenset[str]) -> re.Pattern[bytes]:
    """
    将名称集合编译为按字面交替匹配的字节正则表达式，供源码预筛使用。
    Keyword arguments:
    names -- 待匹配的名称集合（frozenset[str]）
    Return arguments:
    re.Pattern -- 匹配任意一个 UTF-8 编码名称的字节正则对象
    """
    return re.compile(b"|".join(re.escape(name.encode()) for name in names))


def scanned(
    scope: str | Iterable[str], wanted: re.Pattern[bytes]
) -> Iterator[tuple[str, ast.Module]]:
    """
    读取扫描范围内的源码文件，只对字节内容命中预筛正则的文件解析语法树。
    Keyword arguments:
    scope -- 仓库相对目录路径字符串（递归扫描排序后的 .py 文件）或相对路径可迭代对象
    wanted -- 预筛源码字节内容的正则表达式（re.Pattern[bytes]）
    Return arguments:
    Iterator -- 逐个产出 (仓库相对路径, 语法树模块节点) 元组的迭代器
    """
    paths = (
        sorted(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / scope).rglob("*.py")
        )
        if isinstance(scope, str)
        else scope
    )
    for relative in paths:
        source = (ROOT / relative).read_bytes()
        if wanted.search(source):
            yield relative, ast.parse(source, relative)


def pause_keywords(tree: ast.AST) -> list[Finding]:
    """
    遍历语法树中的调用节点，找出传入 PAUSE_KEYWORDS 关键字参数的调用，并跳过 SPARED_CALLS 中的属性调用。
    Keyword arguments:
    tree -- 待检查的抽象语法树节点（ast.AST）
    Return arguments:
    list -- 排序后的 Finding 列表，每项说明形如 "调用表达式(参数名=)"
    """
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in SPARED_CALLS
        ):
            continue
        found += [
            (node.lineno, f"{ast.unparse(node.func)}({keyword.arg}=)")
            for keyword in node.keywords
            if keyword.arg in PAUSE_KEYWORDS
        ]
    return sorted(found)


def spelled(node: ast.AST) -> tuple[str, ...]:
    """
    提取单个语法树节点直接拼写出的标识符、导入路径段、别名或字符串字面量。
    Keyword arguments:
    node -- 单个抽象语法树节点（ast.AST）
    Return arguments:
    tuple -- 节点拼写出的字符串元组，未覆盖的节点类型返回空元组
    """
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name) | ast.arg(arg=name):
            return (name,)
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
            return (name,)
        case ast.ClassDef(name=name) | ast.keyword(arg=str(name)):
            return (name,)
        case ast.alias(name=name, asname=asname):
            return (*name.split("."), asname or "")
        case ast.Constant(value=str() as text):
            return (text,)
    return ()


def references(tree: ast.AST, names: frozenset[str]) -> list[Finding]:
    """
    遍历语法树，收集所有由 spelled 提取且命中目标集合的名称及其行号。
    Keyword arguments:
    tree -- 待检查的抽象语法树节点（ast.AST）
    names -- 需要检出的目标名称集合（frozenset[str]）
    Return arguments:
    list -- 按 (行号, 名称) 排序的 Finding 列表，无行号属性时记为 0
    """
    return sorted(
        (getattr(node, "lineno", 0), name)
        for node in ast.walk(tree)
        for name in spelled(node)
        if name in names
    )


def report(
    scope: str | Iterable[str],
    wanted: re.Pattern[bytes],
    check: Callable[[ast.Module], list[Finding]],
) -> list[str]:
    """
    扫描指定范围的源码并执行检查函数，将命中结果格式化为位置报告列表。
    Keyword arguments:
    scope -- 仓库相对目录路径字符串或相对路径可迭代对象
    wanted -- 传给 scanned 的字节预筛正则（re.Pattern[bytes]）
    check -- 接收 ast.Module 并返回 Finding 列表的检查函数
    Return arguments:
    list -- 形如 "相对路径:行号: 命中说明" 的字符串列表
    """
    return [
        f"{relative}:{line}: {what}"
        for relative, tree in scanned(scope, wanted)
        for line, what in check(tree)
    ]


def backend_keywords() -> list[str]:
    """扫描 guarded_files() 列出的后端源码，报告传入 PAUSE_KEYWORDS 的调用。"""
    return report(guarded_files(), KEYWORD_NEEDLE, pause_keywords)


def retired_names() -> list[str]:
    """扫描 Script 目录下全部 .py 文件，报告命中 RETIRED_NAMES 的名称引用。"""
    return report(
        "Script",
        needle(RETIRED_NAMES),
        lambda tree: references(tree, RETIRED_NAMES),
    )


def tk_ui_waits() -> list[str]:
    """扫描 TK_UI 目录下全部 .py 文件，报告命中 TK_UI_WAITS 的等待原语引用。"""
    return report(
        TK_UI, needle(TK_UI_WAITS), lambda tree: references(tree, TK_UI_WAITS)
    )


class StaticPauseGuardTest(FastTestCase):
    """通过语法树静态扫描验证后端调用、Script 目录与 TK_UI 目录不出现禁用的阅读停顿写法。"""

    def test_backend_calls_pass_no_pause_keywords(self) -> None:
        """断言后端守卫文件集中的函数调用未传入 PAUSE_KEYWORDS 关键字参数。"""
        self.assertEqual(backend_keywords(), [])

    def test_script_has_no_retired_pause_names(self) -> None:
        """断言 Script 目录下不存在命中 RETIRED_NAMES 的名称引用。"""
        self.assertEqual(retired_names(), [])

    def test_tk_ui_has_no_wait_primitives(self) -> None:
        """断言 TK_UI 目录下不存在命中 TK_UI_WAITS 的等待绘制类与等待函数引用。"""
        self.assertEqual(tk_ui_waits(), [])

    def test_scans_report_injected_sources(self) -> None:
        """验证替换 Path.read_bytes 注入违规源码后，三项静态扫描各自仅报告对应违规行。"""
        backend = guarded_files()[0]
        callbacks = f"{TK_UI}/callbacks.py"
        planted = {
            backend: b"ui_hooks.emit_notice('x', wait=True)\n",
            callbacks: b"flow_handle.askfor_wait()\nargs['say_wait'] = 1\n",
        }

        def inject(path: Path) -> bytes:
            """返回路径对应的注入源码字节，未在映射表中登记的路径返回空字节串。"""
            return planted.get(path.relative_to(ROOT).as_posix(), b"")

        with mock.patch.object(
            Path, "read_bytes", autospec=True, side_effect=inject
        ):
            found = (backend_keywords(), retired_names(), tk_ui_waits())
        self.assertEqual(
            found,
            (
                [f"{backend}:1: ui_hooks.emit_notice(wait=)"],
                [f"{callbacks}:2: say_wait"],
                [f"{callbacks}:1: askfor_wait"],
            ),
        )

    def test_keyword_check_spares_kept_waits(self) -> None:
        """验证 pause_keywords 检出停顿关键字与别名调用，并跳过放行调用、其他参数名与属性赋值。"""
        source = "\n".join(
            (
                "ui_hooks.emit_notice('a', wait=True)",
                "ui_hooks.emit_delta(entries, wait=False)",
                "ui_hooks.emit_rich_talk(t, wait_flag=True, trailing_wait=x)",
                "plan.draw(text, wait=True)",
                "NarrativeEvent(meta, pause=True)",
                "notice = ui_hooks.emit_notice; notice('b', wait=True)",
                "handle(cid, force_taget_wait=True)",
                "executor.shutdown(wait=False, cancel_futures=True)",
                "flags.wait_flag = 1",
            )
        )
        self.assertEqual(
            pause_keywords(ast.parse(source)),
            [
                (1, "ui_hooks.emit_notice(wait=)"),
                (2, "ui_hooks.emit_delta(wait=)"),
                (3, "ui_hooks.emit_rich_talk(trailing_wait=)"),
                (3, "ui_hooks.emit_rich_talk(wait_flag=)"),
                (4, "plan.draw(wait=)"),
                (5, "NarrativeEvent(pause=)"),
                (6, "notice(wait=)"),
            ],
        )

    def test_reference_check_finds_every_spelling(self) -> None:
        """验证 references 检出导入、属性、类定义、精确字符串与关键字参数，并放行其他名称与长字符串。"""
        source = "\n".join(
            (
                "from Script.UI.Moudle.draw import WaitDraw as Hold",
                "draw.WaitDraw().draw()",
                "flow_handle.askfor_wait()",
                "getattr(io_init, 'wait_continue')()",
                "class LineFeedWaitDraw: pass",
                "args['say_wait'] = True",
                "starts.begin(cid, say_wait=True)",
                "draw.NormalDraw().draw()",
                "flow_handle.askfor_all(ids)",
                "'say_wait 键会被忽略'",
            )
        )
        tree = ast.parse(source)
        self.assertEqual(
            references(tree, TK_UI_WAITS),
            [
                (1, "WaitDraw"),
                (2, "WaitDraw"),
                (3, "askfor_wait"),
                (4, "wait_continue"),
                (5, "LineFeedWaitDraw"),
            ],
        )
        self.assertEqual(
            references(tree, RETIRED_NAMES),
            [(5, "LineFeedWaitDraw"), (6, "say_wait"), (7, "say_wait")],
        )


class SettlementPauseContractTest(FastTestCase):
    """在协议端口运行无界面短局，验证行动与跨日结算不发出 Pause 请求且测试能捕获停顿。"""

    def setUp(self) -> None:
        """
        以 draw 模块真实实现的 draw 方法替换测试世界桩方法，并安装记录请求与事件的 ScriptedUiPort。
        随后固定当前面板为 constant.Panel.IN_SCENE，创建 0 号玩家角色与 1 号干员并初始化新局状态，
        再将交互目标指向 1 号角色。
        """
        super().setUp()
        spec = importlib.util.find_spec(draw.__name__)
        assert spec is not None and spec.loader is not None
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        for name, cls in vars(draw).items():
            real = getattr(getattr(live, name, None), "draw", None)
            if isinstance(cls, type) and real is not None:
                self.enterContext(mock.patch.object(cls, "draw", real))
        self.requests: list[UiRequest] = []
        self.events: list[object] = []
        answer = default_first_option()

        def respond(request: UiRequest) -> UiResponse:
            """记录协议端口收到的请求对象，并交给默认首选项应答器返回响应。"""
            self.requests.append(request)
            return answer(request)

        io_init.configure(ScriptedUiPort(respond, listener=self.events.append))
        self.enterContext(
            mock.patch.object(view, "now_panel_id", constant.Panel.IN_SCENE)
        )
        self.world.chara(0, "博士")
        self.world.chara(1, "干员")
        with kernel_data.writing():
            new_game_service.first_bonus_and_setting_updata()
            new_game_service.game_start()
        aim(0, 1)

    def play(self) -> int:
        """
        依次执行 TURNS 中的指令，将时钟调至当日 23:30 后执行 constant.Instruct.WAIT_1_HOUR 触发跨日结算，
        再在新一天执行一次 constant.Instruct.CHAT。
        Return arguments:
        int -- 跨日结算前的游戏日序号
        """
        for instruct_id in TURNS:
            act(partial(handle_instruct.handle_instruct, instruct_id))
        today = game_time.day(core.state().clock)
        set_clock(game_time.at((today + 1) * game_time.MINUTES_PER_DAY - 30))
        act(
            partial(
                handle_instruct.handle_instruct, constant.Instruct.WAIT_1_HOUR
            )
        )
        act(partial(handle_instruct.handle_instruct, constant.Instruct.CHAT))
        return today

    def pauses(self) -> list[UiRequest]:
        """从已记录的协议请求中筛出全部 Pause 实例。"""
        return [
            request for request in self.requests if isinstance(request, Pause)
        ]

    def texts(self) -> list[str]:
        """从已记录的 RenderChunk 事件中提取全部非空白 TextOp 文本。"""
        return [
            op.text
            for event in self.events
            if isinstance(event, RenderChunk)
            for op in event.ops
            if isinstance(op, TextOp) and op.text.strip()
        ]

    def test_settlement_asks_for_no_pause(self) -> None:
        """断言五回合含跨日结算的短局结束后，已结算日加一、面板仍在场景页、输出非空且无 Pause 请求。"""
        today = self.play()
        self.assertEqual(core.state().data[time_hooks.SETTLED_DAY], today + 1)
        self.assertEqual(view.now_panel_id, constant.Panel.IN_SCENE)
        self.assertTrue(self.texts())
        self.assertEqual(self.pauses(), [])

    def test_contract_sees_a_settlement_pause(self) -> None:
        """验证跨日结算中注入一次 draw.WaitDraw 后，协议端口恰好记录到一条 Pause 请求与对应文本。"""
        real = past_day_settle.update_new_day

        def pausing() -> None:
            """先执行真实的每日结算，再绘制一条文本为 "new day" 的 draw.WaitDraw。"""
            real()
            hold = draw.WaitDraw()
            hold.text = "new day"
            hold.draw()

        with mock.patch.object(past_day_settle, "update_new_day", pausing):
            self.play()
        self.assertEqual(len(self.pauses()), 1)
        self.assertIn("new day", self.texts())
