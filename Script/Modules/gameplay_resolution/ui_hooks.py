"""
玩法结算界面回调（ui_hooks）
============================
本模块提供八类回调的登记与调用入口，另提供经 modal_hooks 派发的确认提问入口 emit_confirm。
八类回调用于输出数值变化、图片与带外诊断通知，
以及清理按钮、切换面板、查询隐奸中显示非H指令开关、调用文本AI处理与主角寻路首段选定。
本模块不直接导入界面、Tk 或输入输出模块。
未登记回调时，emit_delta、emit_image、emit_diagnostic、clear_buttons、switch_panel 与 choose_route_leg 不执行操作。
未登记回调时，hidden_sex_show_non_h 返回 False，apply_text_ai 返回 (original,)。
未在 modal_hooks 登记选择处理函数时，emit_confirm 抛出 RuntimeError。
"""

from collections.abc import Callable
from typing import Protocol, Unpack

from Script.Core import get_text
from Script.Modules.gameplay_resolution import modal_hooks, narrative_hooks
from Script.Protocol.delta_events import DeltaEntry
from Script.Protocol.diagnostic_events import DiagnosticLevel
from Script.Protocol.modal_prompts import ChoiceOption, ChoicePrompt
from Script.Protocol.narrative_events import EventFacts
from Script.Protocol.narrative_payloads import Piece, RichText
from Script.Protocol.ports import Delta

_ = get_text._
""" 文本翻译函数，指向 get_text._。 """
CONFIRM_PROMPT_ID = "instruct_confirm"
""" 指令确认提问使用的 ChoicePrompt 标识（"instruct_confirm"）。 """


class TextAi(Protocol):
    """文本AI处理回调的函数签名协议。"""

    def __call__(
        self,
        character_id: int,
        behavior_id: str,
        original: RichText,
        *,
        translator: bool,
    ) -> tuple[Piece, ...]:
        """
        改写传入的富文本片段，返回在回调流式输出之后仍需追加到当前剧情的片段元组。
        Keyword arguments:
        character_id -- int，角色编号
        behavior_id -- str，行为编号
        original -- RichText，待处理的原始富文本片段（自带基础样式）
        translator -- bool，为真时以翻译模式处理，为假时以生成模式处理
        Return arguments:
        tuple[Piece, ...] -- 仍需并入当前剧情的叙事片段元组
        """


class DiagnosticEmitter(Protocol):
    """带外诊断通知回调的函数签名协议。"""

    def __call__(
        self,
        level: DiagnosticLevel,
        summary: str,
        *,
        detail: str = "",
        source: str = "",
        count: int = 1,
    ) -> None:
        """
        向带外诊断通道发送一条诊断通知。
        Keyword arguments:
        level -- DiagnosticLevel，诊断级别
        summary -- str，非空诊断摘要
        detail -- str，可选附加详情，默认为空
        source -- str，可选来源标识，默认为空
        count -- int，非负诊断计数，默认为 1
        Return arguments:
        None -- 无返回值
        """


type PanelSwitch = Callable[[int], None]
""" 面板切换回调函数类型，接收目标面板编号。 """
_deltas: list[Delta] = []
""" 按登记顺序保存的数值变化回调列表。 """
type Image = Callable[[str], None]
""" 图片绘制回调函数类型，接收图片名。 """
_images: list[Image] = []
""" 按登记顺序保存的图片绘制回调列表。 """
_diagnostics: list[DiagnosticEmitter] = []
""" 按登记顺序保存的带外诊断通知回调列表。 """
type ButtonClear = Callable[[], None]
""" 按钮清理回调函数类型，不接收参数且无返回值。 """
_button_clears: list[ButtonClear] = []
""" 按登记顺序保存的按钮清理回调列表。 """
_panel_switches: list[PanelSwitch] = []
""" 按登记顺序保存的面板切换回调列表。 """
type ToggleQuery = Callable[[], bool]
""" 只读开关查询回调函数类型，不接收参数并返回布尔值。 """
_show_non_h_queries: list[ToggleQuery] = []
""" 按登记顺序保存的回调列表，用于只读查询隐奸中显示非H指令的开关。 """
_text_ais: list[TextAi] = []
""" 按登记顺序保存的文本AI处理回调列表。 """
type RouteLeg = Callable[
    [str, int, int, dict[str, object], dict[str, object] | None], None
]
""" 主角寻路首段选定回调函数类型，按位置接收行为编号、分钟数、角色状态编号、写入字段与附加参数。 """
_route_legs: list[RouteLeg] = []
""" 按登记顺序保存的主角寻路首段选定回调列表。 """


def on_delta(fn: Delta) -> Delta:
    """
    登记一个数值变化回调，可作为装饰器使用。
    Keyword arguments:
    fn -- Delta，要登记的数值变化回调函数
    Return arguments:
    Delta -- 原样返回传入的 fn
    """
    _deltas.append(fn)
    return fn


def emit_delta(
    entries: tuple[DeltaEntry, ...],
    *,
    source: str,
    summary_text: str | None = None,
    use_text_width: bool = False,
    **facts: Unpack[EventFacts],
) -> None:
    """
    按登记顺序调用已登记的数值变化回调，未登记时不执行操作。
    Keyword arguments:
    entries -- tuple[DeltaEntry, ...]，数值变化项元组
    source -- str，事件来源标识
    summary_text -- str | None，整段显示文本，默认为 None
    use_text_width -- bool，为真时按配置的文本宽度排版，默认为 False
    facts -- EventFacts，可选事件事实关键字参数，将调用方传入的键值原样转发给已登记回调
    Return arguments:
    None -- 无返回值
    """
    for fn in _deltas:
        fn(
            entries,
            source=source,
            summary_text=summary_text,
            use_text_width=use_text_width,
            **facts,
        )


def on_image(fn: Image) -> Image:
    """
    登记一个图片绘制回调，可作为装饰器使用。
    Keyword arguments:
    fn -- Image，要登记的图片绘制回调函数
    Return arguments:
    Image -- 原样返回传入的 fn
    """
    _images.append(fn)
    return fn


def emit_image(img_name: str) -> None:
    """
    按登记顺序调用已登记的图片绘制回调，未登记时不执行操作。
    Keyword arguments:
    img_name -- str，要绘制的图片名
    Return arguments:
    None -- 无返回值
    """
    for fn in _images:
        fn(img_name)


def on_panel_switch(fn: PanelSwitch) -> PanelSwitch:
    """
    登记一个面板切换回调，可作为装饰器使用。
    Keyword arguments:
    fn -- PanelSwitch，要登记的面板切换回调函数
    Return arguments:
    PanelSwitch -- 原样返回传入的 fn
    """
    _panel_switches.append(fn)
    return fn


def switch_panel(panel_id: int) -> None:
    """
    按登记顺序调用已登记的面板切换回调，未登记时不执行操作。
    Keyword arguments:
    panel_id -- int，目标面板编号
    Return arguments:
    None -- 无返回值
    """
    for fn in _panel_switches:
        fn(panel_id)


def on_hidden_sex_show_non_h(fn: ToggleQuery) -> ToggleQuery:
    """
    登记一个只读查询回调（用于读取隐奸中显示非H指令的开关），可作为装饰器使用。
    Keyword arguments:
    fn -- ToggleQuery，要登记的开关查询回调函数
    Return arguments:
    ToggleQuery -- 原样返回传入的 fn
    """
    _show_non_h_queries.append(fn)
    return fn


def hidden_sex_show_non_h() -> bool:
    """
    按登记顺序查询隐奸中显示非H指令的开关，未登记回调时返回 False。
    Return arguments:
    bool -- 任一已登记回调返回真值时返回 True，未登记或全部返回假值时返回 False
    """
    return any(fn() for fn in _show_non_h_queries)


def emit_confirm(text: str) -> bool:
    """
    构造标识为 CONFIRM_PROMPT_ID、包含 confirm（确定）与 back（返回）两项的 ChoicePrompt，
    并经 modal_hooks.ask 发起确认提问。
    未在 modal_hooks 登记选择处理函数时抛出 RuntimeError。
    Keyword arguments:
    text -- str，要向玩家展示的提问文本
    Return arguments:
    bool -- 所选选项标识为 "confirm" 时返回 True，否则返回 False
    """
    prompt = ChoicePrompt(
        CONFIRM_PROMPT_ID,
        (ChoiceOption("confirm", _("确定")), ChoiceOption("back", _("返回"))),
        text,
    )
    return modal_hooks.ask(prompt).selected_option_id == "confirm"


def on_clear_buttons(fn: ButtonClear) -> ButtonClear:
    """
    登记一个按钮清理回调，可作为装饰器使用。
    Keyword arguments:
    fn -- ButtonClear，要登记的按钮清理回调函数
    Return arguments:
    ButtonClear -- 原样返回传入的 fn
    """
    _button_clears.append(fn)
    return fn


def clear_buttons() -> None:
    """
    按登记顺序调用已登记的按钮清理回调，未登记时不执行操作。
    Return arguments:
    None -- 无返回值
    """
    for fn in _button_clears:
        fn()


def on_text_ai(fn: TextAi) -> TextAi:
    """
    登记一个文本AI处理回调，可作为装饰器使用。
    Keyword arguments:
    fn -- TextAi，要登记的文本AI处理回调函数
    Return arguments:
    TextAi -- 原样返回传入的 fn
    """
    _text_ais.append(fn)
    return fn


def apply_text_ai(
    character_id: int,
    behavior_id: str,
    original: RichText,
    *,
    translator: bool = False,
) -> tuple[Piece, ...]:
    """
    在 narrative_hooks.story_group 作用域内调用最后登记的文本AI处理回调，
    返回流式输出后仍需追加的叙事片段；未登记回调时返回 (original,)。
    Keyword arguments:
    character_id -- int，角色编号
    behavior_id -- str，行为编号
    original -- RichText，待处理的原始富文本片段
    translator -- bool，为真时以翻译模式处理，默认为 False
    Return arguments:
    tuple[Piece, ...] -- 最后登记回调返回的片段元组，未登记回调时为 (original,)
    """
    if not _text_ais:
        return (original,)
    with narrative_hooks.story_group():
        return _text_ais[-1](
            character_id,
            behavior_id,
            original,
            translator=translator,
        )


def on_route_leg(fn: RouteLeg) -> RouteLeg:
    """
    登记一个主角寻路首段选定回调，可作为装饰器使用。
    Keyword arguments:
    fn -- RouteLeg，要登记的主角寻路首段选定回调函数
    Return arguments:
    RouteLeg -- 原样返回传入的 fn
    """
    _route_legs.append(fn)
    return fn


def choose_route_leg(
    behavior_id: str,
    minutes: int,
    *,
    state: int,
    fields: dict[str, object],
    args: dict[str, object] | None,
) -> None:
    """
    按登记顺序调用已登记的主角寻路首段选定回调，未登记时不执行操作。
    Keyword arguments:
    behavior_id -- str，本段移动使用的行为编号
    minutes -- int，本段移动所需的分钟数
    state -- int，本段移动开始时写入的角色状态编号
    fields -- dict[str, object]，本段移动开始时写入主角数据的字段映射
    args -- dict[str, object] | None，行动附加参数字典，无附加参数时为 None
    Return arguments:
    None -- 无返回值
    """
    for fn in _route_legs:
        fn(behavior_id, minutes, state, fields, args)


def on_diagnostic(fn: DiagnosticEmitter) -> DiagnosticEmitter:
    """
    登记一个带外诊断通知回调，可作为装饰器使用。
    Keyword arguments:
    fn -- DiagnosticEmitter，要登记的诊断通知回调函数
    Return arguments:
    DiagnosticEmitter -- 原样返回传入的 fn
    """
    _diagnostics.append(fn)
    return fn


def emit_diagnostic(
    level: DiagnosticLevel,
    summary: str,
    *,
    detail: str = "",
    source: str = "",
    count: int = 1,
) -> None:
    """
    按当前快照顺序调用已登记的带外诊断通知回调，未登记时不执行操作。
    Keyword arguments:
    level -- DiagnosticLevel，诊断级别
    summary -- str，非空诊断摘要
    detail -- str，可选附加详情，默认为空
    source -- str，可选来源标识，默认为空
    count -- int，非负诊断计数，默认为 1
    Return arguments:
    None -- 无返回值
    """
    for fn in tuple(_diagnostics):
        fn(level, summary, detail=detail, source=source, count=count)
