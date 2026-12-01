"""叙事分页器快速单元测试的公共夹具模块，提供像素替身画布、替身端口与事件构造辅助。"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.paging import QUEUE_LIMIT
from Script.Protocol import (
    BackendEvent,
    ButtonOp,
    Choose,
    Clear,
    ClearTarget,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    InputText,
    NarrativeChunk,
    NarrativeKind,
    NarrativeOp,
    PanelChunk,
    Pause,
    RenderOp,
    StyleDefOp,
    TextOp,
    UiResponse,
)

EPOCH = 1
"""测试夹具使用的固定控制器代次编号。"""
LINE_PX = 10
"""替身画布中单行普通文本与按钮的固定像素高度。"""
PAGE_PX = 100
"""替身画布默认的单页可见区域像素高度。"""
TALL_PX = 250
"""替身画布中超高图片样本 `tall` 的固定像素高度。"""
PAUSE = Pause("s", 90, EPOCH, 7)
"""测试用的可跳过暂停请求样本。"""
LOCKED = Pause("s", 91, EPOCH, 8, skippable=False)
"""测试用的不可跳过暂停请求样本。"""
CHOOSE = Choose("s", 92, EPOCH, 9, ("1", "2"))
"""测试用的选项输入请求样本。"""
TEXT = InputText("s", 93, EPOCH, 10, 8)
"""测试用的最大长度为 8 且不允许空串的文本输入请求样本。"""


@dataclass
class Row:
    """记录替身画布中一条逻辑行的标签、像素高度、可见性、是否未换行与所属语义块种类。"""

    label: str
    """该行拼接后的可读文本标签。"""
    px: int
    """该行占用的垂直像素高度。"""
    visible: bool
    """该行是否包含非空白可见内容。"""
    open: bool = True
    """该行是否尚未以换行结束。"""
    texted: bool = False
    """该行是否已计入一行文字高度。"""
    kind: str | None = None
    """绘制该行时传入的语义块种类。"""


def _px(op: RenderOp) -> int:
    match op:
        case ImageOp(asset_id=asset):
            return TALL_PX if asset == "tall" else 3 * LINE_PX
        case ImageBatchOp(asset_ids=assets):
            return sum(_px(ImageOp(asset)) for asset in assets)
    return 0


@dataclass
class FakeSurface:
    """
    不依赖 Tk 的内存画布替身，按逻辑行模拟测量、未读标记与视口状态。
    文字行高 10 像素，续接未换行行的文字不增加高度，图片按固定高度累加，未读高度不计末尾空白行。
    """

    h: int | None = PAGE_PX
    """当前模拟的可见页高像素，为 None 时表示窗口不可见。"""
    rows: list[Row] = field(default_factory=list)
    """画布上按顺序记录的逻辑行列表。"""
    p: int = 0
    """指向首个未读行下标的未读标记位置。"""
    log: list[str] = field(default_factory=list)
    """按调用顺序记录绘制、清屏与裁剪动作的日志列表。"""
    top: int | None = None
    """最近一次 `show` 传入的固定页偏移像素或 None。"""
    cue: bool = False
    """最近一次 `show` 传入的翻页提示显示状态。"""
    gens: list[int] = field(default_factory=list)
    """历次调用 `settle` 记录的重绘代次编号列表。"""
    measures: int = 0
    """累计调用 `measure` 的次数。"""
    styles: dict[str, int] = field(default_factory=dict)
    """已定义样式名到行高像素的映射。"""

    def height(self) -> int | None:
        """返回当前模拟的可见页高像素或 None。"""
        return self.h

    def span(self) -> int:
        """返回未读标记之后到最后一条可见行为止的像素高度之和。"""
        rows = self.rows[self.p :]
        while rows and not rows[-1].visible:
            rows = rows[:-1]
        return sum(row.px for row in rows)

    def visible(self) -> bool:
        """判断未读标记 `p` 之后是否存在可见行。"""
        return any(row.visible for row in self.rows[self.p :])

    def measure(self, ops: Sequence[NarrativeOp]) -> int:
        """试绘候选操作后返回未读像素高度，并恢复原有行与样式表。"""
        self.measures += 1
        saved = [replace(row) for row in self.rows]
        saved_styles = dict(self.styles)
        self._put(ops, None, sketching=True)
        try:
            return self.span()
        finally:
            self.rows = saved
            self.styles = saved_styles

    def draw(self, ops: Sequence[RenderOp], kind: str | None = None) -> None:
        """模拟渲染操作、按样式缩放行高并记录绘制日志。"""
        self._put(ops, kind)
        self.log.append(f"draw {''.join(_label(op) for op in ops)}")

    def _row(self, kind: str | None) -> Row:
        rows = self.rows
        if not (rows and rows[-1].open and len(rows) > self.p):
            rows.append(Row("", 0, False))
        row = rows[-1]
        row.kind = kind or row.kind
        return row

    def _put(
        self,
        ops: Sequence[RenderOp],
        kind: str | None,
        sketching: bool = False,
    ) -> None:
        for op in ops:
            match op:
                case StyleDefOp(name=name, size=size):
                    self.styles[name] = size
                    if not sketching and name == "standard":
                        for row in self.rows:
                            row.px = row.px * size // LINE_PX
                case TextOp(text=text, style=style):
                    px = max(
                        (
                            self.styles.get(
                                s, LINE_PX * 50 if s == "huge" else LINE_PX
                            )
                            for s in style
                        ),
                        default=LINE_PX,
                    )
                    self._text(text, px, kind)
                case ButtonOp(label=text):
                    self._text(text, LINE_PX, kind)
                case ImageOp() | ImageBatchOp() | ImageButtonOp():
                    row = self._row(kind)
                    row.px += (
                        _px(op)
                        if not isinstance(op, ImageButtonOp)
                        else LINE_PX
                    )
                    row.label += _label(op)
                    row.visible = True

    def _text(self, text: str, size: int, kind: str | None) -> None:
        *done, rest = text.split("\n")
        for part in [*(f"{line}\n" for line in done), rest]:
            if not part:
                continue
            row = self._row(kind)
            if not row.texted:
                row.px += size
                row.texted = True
            row.label += part
            row.visible = row.visible or bool(part.strip())
            row.open = not part.endswith("\n")

    def clear(self, target: ClearTarget) -> None:
        """按目标模拟清屏并记录清除日志。"""
        if target == "screen":
            self.rows, self.p = [], 0
        self.log.append(f"clear {target}")

    def confirm(self) -> None:
        """将未读标记 `p` 推进到已绘制行末尾。"""
        self.p = len(self.rows)

    def trim(self) -> None:
        """向动作日志追加一次裁剪记录。"""
        self.log.append("trim")

    def show(self, top: int | None, cue: bool) -> None:
        """保存传入的页偏移与翻页提示开关状态。"""
        self.top, self.cue = top, cue

    def settle(self, gen: int) -> None:
        """将重绘代次编号追加到 `gens` 列表。"""
        self.gens.append(gen)

    def shown(self) -> list[str]:
        """返回画布上全部逻辑行的标签列表。"""
        return [row.label for row in self.rows]

    def unread(self) -> list[str]:
        """返回未读标记之后的未读行标签列表。"""
        return [row.label for row in self.rows[self.p :]]

    def marked(self, kind: str) -> list[str]:
        """返回绘制时带有指定语义块种类的行标签列表。"""
        return [row.label for row in self.rows if row.kind == kind]


def _label(op: RenderOp) -> str:
    match op:
        case TextOp(text=text):
            return text
        case ButtonOp(label=label):
            return label
        case ImageOp(asset_id=asset):
            return f"<{asset}>"
        case ImageBatchOp(asset_ids=assets):
            return "".join(f"<{asset}>" for asset in assets)
        case StyleDefOp(name=name):
            return f"<style {name}>"
    return f"<{type(op).__name__}>"


@dataclass
class FakePort:
    """内存会话应答端口替身，记录已提交应答并可配置接受状态与控制权。"""

    accept: bool = True
    """控制 `submit` 返回接受或拒绝的布尔开关。"""
    owner: bool = True
    """控制 `controls` 返回是否仍持控制权的布尔开关。"""
    sent: list[UiResponse] = field(default_factory=list)
    """按提交顺序保存的协议应答列表。"""

    def submit(self, response: UiResponse) -> bool:
        """记录应答并返回当前配置的 `accept` 结果。"""
        self.sent.append(response)
        return self.accept

    def controls(self, controller_epoch: int) -> bool:
        """返回当前配置的 `owner` 控制权状态。"""
        return self.owner


class Rig:
    """组合真实 `InputGate`、`Pager` 与内存替身的测试夹具对象。"""

    def __init__(self, h: int | None = PAGE_PX) -> None:
        """按指定页高初始化替身画布、替身端口与真实分页器。"""
        self.surface = FakeSurface(h)
        """夹具持有的内存画布替身实例。"""
        self.port = FakePort()
        """夹具持有的内存应答端口替身实例。"""
        self.closes = 0
        """分页器关闭回调被触发的累计次数。"""
        self.pager = Pager(
            InputGate(EPOCH), self.surface, self.port, self._closed
        )
        """被测的真实 `Pager` 实例。"""

    def _closed(self) -> None:
        self.closes += 1

    @property
    def gate(self) -> InputGate:
        """只读属性，返回分页器持有的 `InputGate` 实例。"""
        return self.pager.gate

    def send(self, *events: BackendEvent) -> "Rig":
        """向分页器投递若干后端事件并返回夹具自身。"""
        self.pager.receive(events)
        return self

    def settle(self) -> bool:
        """用最近一次登记的重绘代次编号触发分页器 `settled`。"""
        return self.pager.settled(self.surface.gens[-1])

    def queued(self) -> int:
        """返回分页器输出队列中当前尚未消费的事件条数。"""
        return QUEUE_LIMIT - self.pager.room()


def story(count: int, word: str = "line", seq: int = 1) -> NarrativeChunk:
    """构造包含指定行数编号文本的 `NarrativeChunk` 样本。"""
    ops = tuple(TextOp(f"{word} {n}\n") for n in range(count))
    return NarrativeChunk("s", seq, ops)


def narrative(
    *ops: NarrativeOp,
) -> NarrativeChunk:
    """用给定的叙事操作构造单个 `NarrativeChunk` 样本。"""
    return NarrativeChunk("s", 1, ops)


def block(kind: NarrativeKind, count: int, word: str = "") -> NarrativeChunk:
    """构造包含指定行数编号文本、种类为 kind 的语义块样本，行文字默认取种类名。"""
    ops = tuple(TextOp(f"{word or kind} {n}\n") for n in range(count))
    return NarrativeChunk("s", 1, ops, kind)


def blank(count: int = 1) -> NarrativeChunk:
    """构造只含指定数量空白行的未分块叙事样本。"""
    return NarrativeChunk("s", 1, (TextOp("\n" * count),))


def panel(count: int, first: int = 0) -> PanelChunk:
    """构造包含标题行与指定数量命令按钮的 `PanelChunk` 样本。"""
    ops = (TextOp("header\n"),) + tuple(
        ButtonOp(f"[{n}]\n", str(n)) for n in range(first, first + count)
    )
    return PanelChunk("s", 1, ops)


def clear(target: ClearTarget = "screen") -> Clear:
    """构造指定清除目标的 `Clear` 事件样本。"""
    return Clear("s", 1, target)


def grow(size: int) -> StyleDefOp:
    """构造指定字号的 `standard` 样式定义操作样本。"""
    return StyleDefOp(
        "standard", "#fff", "#000", "font", size, False, False, False
    )


def held() -> Rig:
    """构造已绘制 8 行剧情、第二段 7 行剧情留在队头并处于翻页停顿等待重绘阶段的测试夹具。"""
    return Rig().send(story(8)).send(story(7, "more"))


def holding() -> Rig:
    """构造处于翻页停顿已就绪阶段的测试夹具。"""
    rig = held()
    rig.settle()
    return rig


def waiting(request: Pause | Choose | InputText = PAUSE) -> Rig:
    """构造处于指定后端请求等待重绘阶段的测试夹具。"""
    return Rig().send(story(3), request)


def armed(request: Pause | Choose | InputText = PAUSE) -> Rig:
    """构造处于指定后端请求已就绪阶段的测试夹具。"""
    rig = waiting(request)
    rig.settle()
    return rig
