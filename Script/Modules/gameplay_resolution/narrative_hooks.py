"""
结构化叙事回调（narrative_hooks）
================================
本模块提供剧情载荷与摘要载荷两类回调的登记与派发入口，只导入协议层的纯数据载荷类型。
描述同一事件的机械提示与文学剧情须装入同一 StoryPayload 一次发出。
emit_notice_text 与 emit_summary_text 把单段文本装成纯提示剧情包或摘要包后同样经二者发出。
未登记回调时，emit_story 与 emit_summary 不执行操作。
"""

from collections.abc import Callable

from Script.Protocol.narrative_payloads import StoryPayload, SummaryPayload
from Script.Protocol.narrative_payloads import Text

type Story = Callable[[StoryPayload], None]
""" 剧情载荷回调函数类型，接收一个 StoryPayload。 """
type Summary = Callable[[SummaryPayload], None]
""" 摘要载荷回调函数类型，接收一个 SummaryPayload。 """
_stories: list[Story] = []
""" 按登记顺序保存的剧情载荷回调列表。 """
_summaries: list[Summary] = []
""" 按登记顺序保存的摘要载荷回调列表。 """


def on_story(fn: Story) -> Story:
    """
    登记一个剧情载荷回调，可作为装饰器使用。
    Keyword arguments:
    fn -- Story，要登记的剧情载荷回调函数
    Return arguments:
    Story -- 原样返回传入的 fn
    """
    _stories.append(fn)
    return fn


def emit_story(payload: StoryPayload) -> None:
    """
    按登记顺序把剧情载荷交给已登记的回调，未登记时不执行操作。
    Keyword arguments:
    payload -- StoryPayload，同一事件的提示段与剧情段
    Return arguments:
    None -- 无返回值
    """
    for fn in _stories:
        fn(payload)


def on_summary(fn: Summary) -> Summary:
    """
    登记一个摘要载荷回调，可作为装饰器使用。
    Keyword arguments:
    fn -- Summary，要登记的摘要载荷回调函数
    Return arguments:
    Summary -- 原样返回传入的 fn
    """
    _summaries.append(fn)
    return fn


def emit_summary(payload: SummaryPayload) -> None:
    """
    按登记顺序把摘要载荷交给已登记的回调，未登记时不执行操作。
    Keyword arguments:
    payload -- SummaryPayload，可整段略过的数值与数据汇总
    Return arguments:
    None -- 无返回值
    """
    for fn in _summaries:
        fn(payload)


def emit_notice_text(
    text: str, *, style: str | None = None, use_text_width: bool = False
) -> None:
    """
    把一条提示文本作为唯一片段装进纯提示剧情包，经 emit_story 发出。
    Keyword arguments:
    text -- str，非空提示文本
    style -- str | None，样式名，None 时用默认样式
    use_text_width -- bool，为真时按配置的文本宽度折行
    Return arguments:
    None -- 无返回值
    """
    emit_story(StoryPayload(notice=(Text(text, style, use_text_width),)))


def emit_summary_text(text: str, *, use_text_width: bool = False) -> None:
    """
    把一段数值文本作为唯一片段装进摘要包，经 emit_summary 发出。
    Keyword arguments:
    text -- str，非空数值文本
    use_text_width -- bool，为真时按配置的文本宽度折行
    Return arguments:
    None -- 无返回值
    """
    emit_summary(SummaryPayload((Text(text, use_text_width=use_text_width),)))
