"""
通信协议消息与异常定义模块。
包含游戏逻辑侧发出的渲染指令、叙事包与后端事件、前端返回的响应、重连快照、
注意力投影（AttentionProjection、Attention、RequestKind）、
前端初始化配置以及取消异常 SessionCancelled。
"""

from dataclasses import dataclass
from typing import Literal, get_args

from Script.Protocol.bar_op import BarOp
from Script.Protocol.narrative_events import SegmentKind, _merged
from Script.Protocol.preload_op import PreloadImagesOp

type ClearTarget = Literal["screen", "input", "buttons"]
type PanelMode = Literal["pre_game", "pick", "settle"]
type ExitReason = Literal["normal", "error", "cancelled"]
type Attention = Literal["flowing", "hold_page", "awaiting_backend", "closed"]
type RequestKind = Literal["choose", "text", "wait"]


@dataclass(frozen=True, slots=True)
class TextOp:
    """游戏逻辑发出的文本渲染指令，向界面追加一段带样式的文本。"""

    text: str
    style: tuple[str, ...] = ("standard",)
    tooltip: str = ""


@dataclass(frozen=True, slots=True)
class ButtonOp:
    """游戏逻辑发出的文本按钮渲染指令，在界面绘制可点击的命令按钮。"""

    label: str
    command_id: str
    normal_style: tuple[str, ...] = ("standard",)
    hover_style: tuple[str, ...] = ("onbutton",)
    tooltip: str = ""


@dataclass(frozen=True, slots=True)
class ImageOp:
    """游戏逻辑发出的单图渲染指令，向界面显示一张图片。"""

    asset_id: str
    tooltip: str = ""


@dataclass(frozen=True, slots=True)
class ImageBatchOp:
    """游戏逻辑发出的批量图片渲染指令，按顺序显示一组图片。"""

    asset_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ImageButtonOp:
    """游戏逻辑发出的图片按钮渲染指令，以图片形式绘制可点击的命令按钮。"""

    asset_id: str
    command_id: str
    tooltip: str = ""


@dataclass(frozen=True, slots=True)
class StyleDefOp:
    """游戏逻辑发出的样式定义指令，注册或覆盖指定名称的文字显示样式。"""

    name: str
    fg: str
    bg: str
    font: str
    size: int
    bold: bool
    underline: bool
    italic: bool


@dataclass(frozen=True, slots=True)
class BgColorOp:
    """游戏逻辑发出的背景色指令，设置界面主区域的背景颜色。"""

    color: str


@dataclass(frozen=True, slots=True)
class ClearButtonsOp:
    """游戏逻辑发出的清按钮指令。command_ids 为 None 时清除全部按钮，否则清除其中列出的命令编号对应的按钮。"""

    command_ids: tuple[str, ...] | None = None


type RenderOp = (
    TextOp
    | ButtonOp
    | ImageOp
    | ImageBatchOp
    | ImageButtonOp
    | BarOp
    | PreloadImagesOp
    | StyleDefOp
    | BgColorOp
    | ClearButtonsOp
)


@dataclass(frozen=True, slots=True)
class RenderChunk:
    """游戏逻辑通过端口发出的渲染批次事件，携带合并后的渲染指令元组。"""

    session_id: str
    seq: int
    ops: tuple[RenderOp, ...]


type NarrativeOp = (
    TextOp | ImageOp | ImageBatchOp | BarOp | StyleDefOp | BgColorOp
)
_NARRATIVE_OPS = get_args(NarrativeOp.__value__)
_SEGMENT_KINDS = ("notice", "story")


def _check_narrative_ops(name: str, value: object) -> tuple[NarrativeOp, ...]:
    if not isinstance(value, tuple):
        raise ValueError(f"{name} {value!r} is not a tuple of NarrativeOp")
    for op in value:
        if not isinstance(op, _NARRATIVE_OPS):
            raise TypeError(f"narrative output cannot carry {op!r}")
    return value


@dataclass(frozen=True, slots=True)
class NarrativeChunk(RenderChunk):
    """
    作为 RenderChunk 子类的叙事渲染批次事件，携带游戏逻辑发出的剧情、对话与结算等叙事指令元组。
    ops 类型为 tuple[NarrativeOp, ...]，不包含 ButtonOp、ImageButtonOp 与 ClearButtonsOp。
    """

    ops: tuple[NarrativeOp, ...]


@dataclass(frozen=True, slots=True)
class PanelChunk(RenderChunk):
    """
    作为 RenderChunk 子类的面板渲染批次事件，携带游戏逻辑发出的交互面板与菜单指令元组。
    ops 继承自 RenderChunk，类型为 tuple[RenderOp, ...]，可容纳任意 RenderOp 指令。
    replace 为真时指示前端先清空当前活跃面板槽位再整体绘制本帧。
    """

    replace: bool = False


@dataclass(frozen=True, slots=True)
class StorySegment:
    """剧情包中的单个有序分段：kind 标明提示或剧情，ops 为非空叙事指令元组。"""

    kind: SegmentKind
    ops: tuple[NarrativeOp, ...]

    def __post_init__(self) -> None:
        """校验 kind 合法且 ops 为非空叙事指令元组，非法类型抛 TypeError，非法值抛 ValueError。"""
        if self.kind not in _SEGMENT_KINDS:
            raise ValueError(
                f"story segment kind {self.kind!r} is not 'notice' or 'story'"
            )
        checked = _check_narrative_ops("ops", self.ops)
        if not checked:
            raise ValueError("story segment carries no ops")


@dataclass(frozen=True, slots=True, init=False)
class StoryPacket:
    """
    叙事通道上不可拆分的剧情包，由有序的提示分段与剧情分段组成，相邻同种类分段自动合并。
    支持 notice/story 简写构造或 segments 显式有序构造，两者不可混用；
    前端整包呈现，视觉样式完全来自包内指令。
    """

    session_id: str
    seq: int
    segments: tuple[StorySegment, ...]
    previewed: bool

    def __init__(
        self,
        session_id: str,
        seq: int,
        notice: tuple[NarrativeOp, ...] = (),
        story: tuple[NarrativeOp, ...] = (),
        *,
        segments: tuple[StorySegment, ...] = (),
        previewed: bool = False,
    ) -> None:
        """
        校验并规范化剧情包分段；支持 notice/story 简写或 segments 显式分段，混用或全空时抛出 ValueError。

        参数：
        session_id (str) -- 所属会话标识
        seq (int) -- 单调递增的后端事件序号
        notice (tuple[NarrativeOp, ...]) -- 简短机械提示指令元组，默认为空
        story (tuple[NarrativeOp, ...]) -- 文学剧情或对话指令元组，默认为空
        segments (tuple[StorySegment, ...]) -- 按呈现顺序排列的分段元组，默认为空
        previewed (bool) -- 为真时表示该包收束此前已发送的实时预览，前端不再重复绘制

        返回值类型：None
        """
        if not isinstance(previewed, bool):
            raise ValueError(f"previewed {previewed!r} is not a bool")
        pairs: tuple[tuple[SegmentKind, tuple[NarrativeOp, ...]], ...]
        if segments != ():
            if notice != () or story != ():
                raise ValueError(
                    "story packet cannot mix segments with notice or story"
                )
            if not isinstance(segments, tuple) or not all(
                isinstance(seg, StorySegment) for seg in segments
            ):
                raise ValueError(
                    f"segments {segments!r} is not a tuple of StorySegment"
                )
            pairs = tuple((seg.kind, seg.ops) for seg in segments)
        else:
            if not isinstance(segments, tuple):
                raise ValueError(
                    f"segments {segments!r} is not a tuple of StorySegment"
                )
            pairs = (
                ("notice", _check_narrative_ops("notice", notice)),
                ("story", _check_narrative_ops("story", story)),
            )
        merged = tuple(StorySegment(kind, ops) for kind, ops in _merged(pairs))
        if not merged:
            raise ValueError("story packet carries neither notice nor story")
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "seq", seq)
        object.__setattr__(self, "segments", merged)
        object.__setattr__(self, "previewed", previewed)

    @property
    def notice(self) -> tuple[NarrativeOp, ...]:
        """只读属性，按顺序返回包中全部提示分段的叙事指令。"""
        return tuple(
            op
            for segment in self.segments
            if segment.kind == "notice"
            for op in segment.ops
        )

    @property
    def story(self) -> tuple[NarrativeOp, ...]:
        """只读属性，按顺序返回包中全部剧情分段的叙事指令。"""
        return tuple(
            op
            for segment in self.segments
            if segment.kind == "story"
            for op in segment.ops
        )

    @property
    def ops(self) -> tuple[NarrativeOp, ...]:
        """只读属性，按分段呈现顺序返回包中的全部叙事指令。"""
        return tuple(op for segment in self.segments for op in segment.ops)


@dataclass(frozen=True, slots=True)
class SummaryPacket:
    """叙事通道上不可拆分的数值摘要包，ops 为非空的数据汇总指令，改写成小说时可整段略过。"""

    session_id: str
    seq: int
    ops: tuple[NarrativeOp, ...]


type NarrativePacket = StoryPacket | SummaryPacket


@dataclass(frozen=True, slots=True)
class StoryPreview:
    """
    实时流式剧情包的增量预览事件，作为后续闭合 StoryPacket 的一部分先行发送。
    不属于 NarrativePacket；segments 校验非空并自动合并相邻同种类分段。
    """

    session_id: str
    seq: int
    segments: tuple[StorySegment, ...]

    def __post_init__(self) -> None:
        """校验 segments 为非空 StorySegment 元组并规范化合并，否则抛出 ValueError。"""
        if not isinstance(self.segments, tuple) or not all(
            isinstance(seg, StorySegment) for seg in self.segments
        ):
            raise ValueError(
                f"segments {self.segments!r} is not a tuple of StorySegment"
            )
        merged = tuple(
            StorySegment(kind, ops)
            for kind, ops in _merged(
                (seg.kind, seg.ops) for seg in self.segments
            )
        )
        if not merged:
            raise ValueError("story preview carries no segments")
        object.__setattr__(self, "segments", merged)

    @property
    def ops(self) -> tuple[NarrativeOp, ...]:
        """只读属性，按分段呈现顺序返回本次预览中的全部叙事指令。"""
        return tuple(op for segment in self.segments for op in segment.ops)


@dataclass(frozen=True, slots=True)
class Clear:
    """游戏逻辑发出的区域清理事件，按 target 指定清空屏幕、输入框或按钮区。"""

    session_id: str
    seq: int
    target: ClearTarget


@dataclass(frozen=True, slots=True)
class SyncPanel:
    """游戏逻辑发出的面板同步事件，通知前端将指定面板切换到对应模式。"""

    session_id: str
    seq: int
    panel_id: int
    mode: PanelMode


@dataclass(frozen=True, slots=True)
class Pause:
    """游戏逻辑发出的暂停等待请求。skippable 为 True 时允许跳过模式略过本次等待，line_mode 标记行级暂停。"""

    session_id: str
    seq: int
    controller_epoch: int
    request_id: int
    skippable: bool = True
    line_mode: bool = False


@dataclass(frozen=True, slots=True)
class Choose:
    """游戏逻辑发出的选项选择请求。echo 为 True 时指示前端回显所选输入。"""

    session_id: str
    seq: int
    controller_epoch: int
    request_id: int
    valid_ids: tuple[str, ...]
    echo: bool = False


@dataclass(frozen=True, slots=True)
class InputText:
    """游戏逻辑发出的文本输入请求。allow_empty 控制是否接受空字符串。"""

    session_id: str
    seq: int
    controller_epoch: int
    request_id: int
    max_len: int
    allow_empty: bool = False


type UiRequest = Pause | Choose | InputText


@dataclass(frozen=True, slots=True)
class SkipPauses:
    """游戏逻辑发出的暂停跳过状态事件，以 enabled 通知前端当前可跳过暂停的自动跳过开关状态。"""

    session_id: str
    seq: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class Exit:
    """游戏逻辑正常结束或端口取消关闭时发出的会话退出事件。save_slot 可选记录关联存档槽位。"""

    session_id: str
    seq: int
    reason: ExitReason
    save_slot: str | None = None


type BackendEvent = (
    RenderChunk
    | NarrativePacket
    | StoryPreview
    | Clear
    | SyncPanel
    | UiRequest
    | SkipPauses
    | Exit
)


@dataclass(frozen=True, slots=True)
class Continue:
    """前端对 Pause 请求返回的继续响应。skip_pauses 为 True 时同时开启后续可跳过暂停的自动跳过模式。"""

    controller_epoch: int
    request_id: int
    skip_pauses: bool = False


@dataclass(frozen=True, slots=True)
class SubmitChoice:
    """前端对 Choose 请求返回的选择响应。origin 标明输入来源是键盘（"keyboard"）还是按钮点击（"button"）。"""

    controller_epoch: int
    request_id: int
    raw_value: str
    origin: Literal["keyboard", "button"] = "keyboard"


@dataclass(frozen=True, slots=True)
class SubmitText:
    """前端对 InputText 请求返回的文本提交响应。"""

    controller_epoch: int
    request_id: int
    text: str


@dataclass(frozen=True, slots=True)
class Cancel:
    """前端发出的会话取消请求，仅在 controller_epoch 与当前接入代次一致时生效。"""

    controller_epoch: int
    reason: str


type UiResponse = Continue | SubmitChoice | SubmitText | Cancel


@dataclass(frozen=True, slots=True)
class AttachmentSnapshot:
    """
    端口在前端调用 SessionPort.attach 时返回的接入快照。
    watermark_seq 是接入时会话已用过的最后事件序号。
    接入后新投递的事件仅在 seq 严格大于 watermark_seq 时入队。
    skip_pauses 记录接入时会话当前的暂停跳过开关状态。
    """

    session_id: str
    controller_epoch: int
    watermark_seq: int
    projection: tuple[
        RenderChunk | NarrativePacket | StoryPreview | Clear | SyncPanel, ...
    ]
    pending_request: UiRequest | None
    skip_pauses: bool = False


@dataclass(frozen=True, slots=True)
class AttentionProjection:
    """
    前端对外公开的注意力投影，描述玩家下一步在等待什么，供观察者直接读取。
    version 在其他任一字段变化时加 1。
    attention 为 "flowing"（无就绪请求与停留页）、"hold_page"（前端停留页供阅读并等待继续，非后端请求）、
    "awaiting_backend"（后端请求就绪）或终态 "closed"（会话结束）。
    request_kind 仅在 "awaiting_backend" 时为 "choose"、"text" 或 "wait"，
    其余（含 "hold_page"）为 None。
    seq 累计已接受确认次数，含应答、释放停留页的继续确认与右键预排跳过。
    actions 在 "awaiting_backend" 时为 Choose 全部有效编号（含纯键盘与滚出屏外按钮）、
    InputText 的 ("text",) 或 Pause 的 ("continue",)。
    "hold_page" 时 actions 为 ("continue",)，其余为 ()。
    可见按钮坐标见 probe.json 的 buttons 键。
    """

    version: int
    attention: Attention
    request_kind: RequestKind | None
    seq: int
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FrontendInitConfig:
    """描述前端初始化窗口尺寸、排版参数、背景色与能力集合 capabilities 的不可变配置。"""

    window_width: int
    window_height: int
    text_width: int
    font_size: int
    background: str
    capabilities: frozenset[str] = frozenset()


class SessionCancelled(BaseException):
    """
    会话非开放态或等待期间被取消、关闭时由游戏逻辑侧端口抛出的异常。直接继承自 BaseException 而非 Exception，
    以避免被常规 except Exception 分支捕获。
    """
