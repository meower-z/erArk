"""
`Pager` 单元测试使用的无 Tk 夹具模块。
提供固定像素尺寸的替身画布 `Sheet`、替身端口 `Port`、常用事件常量与测试基类 `PagerCase`。
"""

from collections.abc import Collection, Sequence

from Script.Frontend.Tk.page_model import Narrative, Shown, View
from Script.Frontend.Tk.pager import Pager
from Script.Protocol import (
    AttachmentSnapshot,
    BackendEvent,
    ButtonOp,
    Choose,
    Clear,
    ClearButtonsOp,
    ClearTarget,
    ImageBatchOp,
    ImageButtonOp,
    ImageOp,
    InputText,
    Pause,
    RenderChunk,
    RenderOp,
    StyleDefOp,
    TextOp,
    UiRequest,
    UiResponse,
)
from tests.fast.base import FastTestCase

EPOCH = 1
"""测试夹具使用的默认控制器代次编号。"""
LINE = 10
"""替身画布中单行普通文本与默认控件的像素高度。"""
PAGE = 100
"""替身画布的默认单屏可用像素高度。"""
PAUSE = Pause("s", 1, EPOCH, 7)
"""可跳过的后端暂停请求测试样本。"""
LOCKED = Pause("s", 1, EPOCH, 8, skippable=False)
"""不可跳过的后端暂停请求测试样本。"""
CHOOSE = Choose("s", 1, EPOCH, 9, ("1", "2"))
"""包含两个有效选项的后端选择请求测试样本。"""
TEXT = InputText("s", 1, EPOCH, 10, 8)
"""最大长度为 8 的后端文本输入请求测试样本。"""
SCREEN = Clear("s", 1, "screen")
"""清空屏幕的清屏事件测试样本。"""
MISSING = "missing"
"""替身画布中用于模拟缺失图片资源的资源标识常量。"""


def chunk(*ops: RenderOp) -> RenderChunk:
    """将若干渲染操作打包为单个 `RenderChunk` 事件。"""
    return RenderChunk("s", 1, ops)


def lines(count: int, word: str = "line") -> RenderChunk:
    """生成包含指定数量带序号文本行的 `RenderChunk` 事件。"""
    return chunk(*(TextOp(f"{word} {n}\n") for n in range(count)))


def tall(pixels: int) -> RenderChunk:
    """生成包含指定像素高度图片与换行文本的 `RenderChunk` 事件。"""
    return chunk(ImageOp(str(pixels)), TextOp("\n"))


class Sheet:
    """无 Tk 依赖的 `Surface` 替身实现，按固定行高与图片编号模拟像素量测、渲染记录与视口状态。"""

    def __init__(self) -> None:
        """初始化空文档、未读位置、默认页高以及样式、按钮、视口和调用记录状态。"""
        self.doc: list[RenderOp] = []
        self.mark = 0
        self.size: int | None = PAGE
        self.styles: dict[str, int] = {}
        self.live: set[str] = set()
        self.view: View | None = None
        self.top: int | None = None
        self.cue = False
        self.gens: list[int] = []
        self.trims: list[int] = []
        self.focused = 0
        self.cleared: list[ClearTarget] = []

    def height(self) -> int | None:
        """返回替身画布当前的单屏可用像素高度或 `None`。"""
        return self.size

    def span(self) -> int:
        """计算当前未读标记之后所有已绘操作的像素总高度。"""
        return sum(self._px(op) for op in self.doc[self.mark :])

    def measure(self, items: Sequence[Shown]) -> int:
        """估算追加绘出给定展示项序列后的未读区域像素总高度。"""
        ops = [op for item in items for op in _ops(item)]
        return self.span() + sum(self._px(op) for op in ops)

    def render(self, ops: Sequence[RenderOp]) -> None:
        """将渲染操作序列记录到替身文档并更新样式与活跃按钮集合，跳过缺失资源的图片按钮。"""
        for op in ops:
            match op:
                case ImageButtonOp(asset_id=asset) if asset == MISSING:
                    continue
                case ButtonOp() | ImageButtonOp():
                    self.live.add(op.command_id)
                case ClearButtonsOp(command_ids=None):
                    self.live.clear()
                case ClearButtonsOp(command_ids=ids):
                    self.live -= set(ids or ())
                case StyleDefOp():
                    self.styles[op.name] = op.size
            self.doc.append(op)

    def clear(self, target: ClearTarget) -> None:
        """记录清屏目标，按目标清空按钮集合或重置文档与未读标记。"""
        self.cleared.append(target)
        if target != "input":
            self.live.clear()
        if target == "screen":
            self.doc, self.mark = [], 0

    def confirm(self) -> None:
        """将未读标记推进到当前文档末尾。"""
        self.mark = len(self.doc)

    def unread(self) -> bool:
        """判断未读标记之后是否存在非空白文本或其他有高度的渲染操作。"""
        return any(
            not isinstance(op, TextOp) or op.text.strip()
            for op in self.doc[self.mark :]
            if self._px(op)
        )

    def buttons(self) -> Collection[str]:
        """返回替身画布上当前可点击的活跃按钮命令标识集合。"""
        return self.live

    def show(self, view: View, top: int | None, cue: bool) -> None:
        """记录本次呈现传入的视口模式、未读偏移与续页提示开关。"""
        self.view, self.top, self.cue = view, top, cue

    def settle(self, gen: int) -> None:
        """记录分页器请求的绘制就绪代次编号。"""
        self.gens.append(gen)

    def trim(self) -> None:
        """记录触发旧行裁剪时替身画布当前的未读标记位置。"""
        self.trims.append(self.mark)

    def focus(self) -> None:
        """递增输入框聚焦调用计数。"""
        self.focused += 1

    def shown(self) -> list[str]:
        """返回文档中所有已绘 `TextOp` 的文本字符串列表。"""
        return [op.text for op in self.doc if isinstance(op, TextOp)]

    def _px(self, op: RenderOp) -> int:
        match op:
            case TextOp(text=text, style=style) if text:
                rows = max(1, text.count("\n"))
                return rows * self.styles.get(style[0] if style else "", LINE)
            case ImageButtonOp(asset_id=asset) if asset == MISSING:
                return 0
            case ImageOp(asset_id=asset) | ImageButtonOp(asset_id=asset):
                return int(asset) if asset.isdigit() else LINE
            case ImageBatchOp():
                return LINE
            case ButtonOp():
                return LINE
        return 0


def _ops(item: Shown) -> tuple[RenderOp, ...]:
    return item.ops if isinstance(item, Narrative) else (item,)


class Port:
    """供分页器单元测试使用的 `Responder` 替身，记录已提交应答并允许切换接收与控制权状态。"""

    def __init__(self) -> None:
        """初始化应答记录列表并将默认接收与控制权状态设为 True。"""
        self.sent: list[UiResponse] = []
        self.accepts = True
        self.controlling = True

    def submit(self, response: UiResponse) -> bool:
        """记录提交的应答对象并返回当前预设的接收结果。"""
        self.sent.append(response)
        return self.accepts

    def controls(self, controller_epoch: int) -> bool:
        """返回当前预设的控制器控制权状态。"""
        return self.controlling


class PagerCase(FastTestCase):
    """封装替身画布、替身端口与 `Pager` 实例的快速测试基类。"""

    def setUp(self) -> None:
        """为每项用例新建替身画布、替身端口与分页器实例。"""
        super().setUp()
        self.sheet = Sheet()
        self.port = Port()
        self.pager = Pager(self.sheet, self.port, EPOCH)

    def feed(self, *events: BackendEvent) -> None:
        """将一组后端事件送入分页器接收接口。"""
        self.pager.receive(events)

    def queued(self) -> int:
        """统计分页器当前尚未处理的剧情单元与待拆端口事件总项数。"""
        return sum(1 for _ in self.pager._ahead())

    def settle(self) -> None:
        """以最近一次记录的代次编号通知分页器绘制已就绪。"""
        self.pager.settled(self.sheet.gens[-1])

    def hold(self) -> None:
        """送入恰好填满一屏再多出一行的剧情文本，使分页器进入翻页等待绘制阶段。"""
        self.feed(lines(10), lines(1, "next"))

    def ask(self, request: Pause | Choose | InputText) -> None:
        """送入两行剧情文本及指定后端请求，使分页器进入请求等待绘制阶段。"""
        self.feed(lines(2), request)

    def assertPhase(self, attention: str, kind: str | None = None) -> None:
        """断言分页器当前注意力投影的状态名与请求类型符合预期。"""
        now = self.pager.attention
        self.assertEqual((now.attention, now.request_kind), (attention, kind))

    def snapshot(
        self, *events: RenderChunk | Clear, pending: UiRequest | None = None
    ) -> AttachmentSnapshot:
        """构造包含给定历史投影事件与可选挂起请求的附着快照样本。"""
        return AttachmentSnapshot("s", EPOCH, 0, events, pending, True)
