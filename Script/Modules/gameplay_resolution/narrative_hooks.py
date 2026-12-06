"""
结构化叙事回调（narrative_hooks）
================================
本模块提供剧情载荷与摘要载荷两类回调的登记、派发、同事件叙事分组与里程碑延后入口，
只导入协议层的纯数据载荷与会话取消异常类型。
story_group 将同一事件的多次发出按发出顺序合并为单个 StoryPayload；
defer_milestones 与 emit_milestone 将成就等里程碑延后到主事件之后发出；
flush_open_group、flush_before_prompt 与 drain_group 供摘要、模态提问与文本AI衔接刷出。
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from Script.Protocol.messages import SessionCancelled
from Script.Protocol.narrative_payloads import Piece, Segment, StoryPayload
from Script.Protocol.narrative_payloads import SummaryPayload, Text

type Story = Callable[[StoryPayload], None]
""" 剧情载荷回调函数类型，接收一个 StoryPayload。 """
type Summary = Callable[[SummaryPayload], None]
""" 摘要载荷回调函数类型，接收一个 SummaryPayload。 """
_stories: list[Story] = []
""" 按登记顺序保存的剧情载荷回调列表。 """
_summaries: list[Summary] = []
""" 按登记顺序保存的摘要载荷回调列表。 """


@dataclass
class _Group:
    """同一叙事事件分组内暂存的有序分段列表。"""

    segments: list[Segment] = field(default_factory=list)

    def append(self, payload: StoryPayload) -> None:
        """按到达顺序并入载荷分段，仅合并相邻同种类分段。"""
        for segment in payload.segments:
            if self.segments and self.segments[-1].kind == segment.kind:
                prev = self.segments[-1]
                self.segments[-1] = Segment(
                    prev.kind, (*prev.pieces, *segment.pieces)
                )
            else:
                self.segments.append(segment)

    def take(self) -> StoryPayload | None:
        """取出并清空当前分组累积的完整剧情载荷，空分组返回 None。"""
        if not self.segments:
            return None
        payload = StoryPayload(segments=tuple(self.segments))
        self.segments.clear()
        return payload


_group: _Group | None = None
""" 当前打开的叙事分组缓冲区，未分组时为 None。 """
_group_depth: int = 0
""" 叙事分组上下文的嵌套层数。 """
_defer_depth: int = 0
""" 里程碑延后上下文的嵌套层数。 """
_deferred: list[StoryPayload] = []
""" 暂存的里程碑剧情载荷队列。 """


def _dispatch_story(payload: StoryPayload) -> None:
    """
    按登记顺序把剧情载荷直接交给已登记的剧情回调。
    Keyword arguments:
    payload -- StoryPayload，待派发的剧情载荷
    Return arguments:
    None -- 无返回值
    """
    for fn in _stories:
        fn(payload)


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
    处于 story_group 作用域内时按到达顺序并入当前分组并保持原分段种类，退出或刷出时整包派发。
    Keyword arguments:
    payload -- StoryPayload，同一事件的有序提示与剧情分段
    Return arguments:
    None -- 无返回值
    """
    if _group is None:
        _dispatch_story(payload)
        return
    _group.append(payload)


def flush_open_group() -> None:
    """
    刷出当前打开的叙事分组缓冲并保持分组继续打开；未分组或缓冲为空时不执行操作。
    若剧情订阅回调在派发期间重入追加新内容，循环刷出直至分组缓冲清空。
    Return arguments:
    None -- 无返回值
    """
    while _group is not None and _group.segments:
        payload = _group.take()
        if payload is not None:
            _dispatch_story(payload)


def flush_before_prompt() -> None:
    """
    在模态提问前刷出当前打开的叙事分组及暂存的里程碑提示队列。
    Return arguments:
    None -- 无返回值
    """
    while (_group is not None and _group.segments) or _deferred:
        flush_open_group()
        if _deferred:
            pending = list(_deferred)
            _deferred.clear()
            for payload in pending:
                _dispatch_story(payload)


def drain_group() -> tuple[Piece, ...]:
    """
    按发出顺序取出并清空当前打开的叙事分组片段；未分组或缓冲为空时返回空元组。
    Return arguments:
    tuple[Piece, ...] -- 已累积的叙事片段元组
    """
    if _group is None or not _group.segments:
        return ()
    pieces = tuple(
        piece for segment in _group.segments for piece in segment.pieces
    )
    _group.segments.clear()
    return pieces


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
    先刷出当前打开的叙事分组，再按登记顺序把摘要载荷交给已登记的回调。
    Keyword arguments:
    payload -- SummaryPayload，可整段略过的数值与数据汇总
    Return arguments:
    None -- 无返回值
    """
    flush_open_group()
    for fn in _summaries:
        fn(payload)


def emit_milestone(payload: StoryPayload) -> None:
    """
    发出成就等里程碑提示包；处于 story_group 或 defer_milestones 内时暂存待后续派发。
    Keyword arguments:
    payload -- StoryPayload，里程碑提示剧情载荷
    Return arguments:
    None -- 无返回值
    """
    if _group is not None or _defer_depth > 0:
        _deferred.append(payload)
        return
    _dispatch_story(payload)


@contextmanager
def story_group() -> Generator[None]:
    """
    开启可嵌套的叙事分组上下文，将作用域内的剧情载荷合并为单包。
    最外层退出时先复位分组状态，非会话取消时再派发非空分组包与无外层延后的里程碑。
    Return arguments:
    Generator[None] -- 上下文管理器生成器
    """
    global _group, _group_depth
    if _group_depth == 0:
        _group = _Group()
    _group_depth += 1
    cancelled = False
    try:
        yield
    except BaseException as exc:
        cancelled = isinstance(exc, SessionCancelled)
        raise
    finally:
        _group_depth -= 1
        if _group_depth == 0:
            group = _group
            _group = None
            payload = group.take() if group is not None else None
            pending: list[StoryPayload] = []
            if _defer_depth == 0 and _deferred:
                pending = list(_deferred)
                _deferred.clear()
            if not cancelled:
                if payload is not None:
                    _dispatch_story(payload)
                for item in pending:
                    _dispatch_story(item)


@contextmanager
def defer_milestones() -> Generator[None]:
    """
    开启可嵌套的里程碑延后上下文，将里程碑提示延后至最外层退出时派发。
    退出时若仍在 story_group 内部，则保留队列交由外层分组退出时统一派发。
    Return arguments:
    Generator[None] -- 上下文管理器生成器
    """
    global _defer_depth
    _defer_depth += 1
    cancelled = False
    try:
        yield
    except BaseException as exc:
        cancelled = isinstance(exc, SessionCancelled)
        raise
    finally:
        _defer_depth -= 1
        if _defer_depth == 0 and _group is None:
            pending = list(_deferred)
            _deferred.clear()
            if not cancelled:
                for payload in pending:
                    _dispatch_story(payload)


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
