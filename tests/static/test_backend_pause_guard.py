# -*- coding: UTF-8 -*-
"""
后端阅读停顿的静态守卫
======================
通过语法树扫描检查后端调用的停顿关键字参数、Script 下的禁用停顿名称与 Script/Modules/tk_ui 下的等待原语。
"""

import ast
import re
from collections.abc import Callable, Iterable, Iterator

from tests.static import sources
from tests.static.base import StaticTestCase
from tests.static.test_backend_ui_boundary_guard import guarded_files
from tests.ui_boundary import ROOT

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
        if wanted.search(sources.source(relative)):
            yield relative, sources.tree(relative)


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


class StaticPauseGuardTest(StaticTestCase):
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
        """验证用 sources.planted 注入违规源码后，三项静态扫描各自仅报告对应违规行。"""
        backend = guarded_files()[0]
        callbacks = f"{TK_UI}/callbacks.py"
        planted = {
            backend: b"narrative_hooks.emit_notice_text('x', wait=True)\n",
            callbacks: b"flow_handle.askfor_wait()\nargs['say_wait'] = 1\n",
        }
        with sources.planted(planted):
            found = (backend_keywords(), retired_names(), tk_ui_waits())
        self.assertEqual(
            found,
            (
                [f"{backend}:1: narrative_hooks.emit_notice_text(wait=)"],
                [f"{callbacks}:2: say_wait"],
                [f"{callbacks}:1: askfor_wait"],
            ),
        )

    def test_keyword_check_spares_kept_waits(self) -> None:
        """验证 pause_keywords 检出停顿关键字与别名调用，并跳过放行调用、其他参数名与属性赋值。"""
        source = "\n".join(
            (
                "narrative_hooks.emit_notice_text('a', wait=True)",
                "ui_hooks.emit_delta(entries, wait=False)",
                "narrative_hooks.emit_story(t, wait_flag=True, trailing_wait=x)",
                "plan.draw(text, wait=True)",
                "StoryPayload(notice=n, pause=True)",
                "notice = narrative_hooks.emit_notice_text; notice('b', wait=True)",
                "handle(cid, force_taget_wait=True)",
                "executor.shutdown(wait=False, cancel_futures=True)",
                "flags.wait_flag = 1",
            )
        )
        self.assertEqual(
            pause_keywords(ast.parse(source)),
            [
                (1, "narrative_hooks.emit_notice_text(wait=)"),
                (2, "ui_hooks.emit_delta(wait=)"),
                (3, "narrative_hooks.emit_story(trailing_wait=)"),
                (3, "narrative_hooks.emit_story(wait_flag=)"),
                (4, "plan.draw(wait=)"),
                (5, "StoryPayload(pause=)"),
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
