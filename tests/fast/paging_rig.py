"""分页快速测试共享的纯内存表面 `Sheet`、夹具 `Rig` 及样本数据模块。"""

from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.paging import Pager
from Script.Protocol import (
    Choose,
    Clear,
    InputText,
    Pause,
    RenderChunk,
    RenderOp,
    TextOp,
    UiResponse,
)

CHOOSE = Choose("s", 2, 1, 1, ("1", "2"))
TEXT = InputText("s", 2, 1, 1, 8)
WAIT = Pause("s", 2, 1, 1)
LONG = "长" * 60


def doc(letters: str) -> str:
    """按给定字母序列生成每行八个重复字符并带换行符的多行测试文本。"""
    return "".join(f"{letter * 8}\n" for letter in letters)


class Sheet:
    """模拟固定 10 像素行高与按列折行的纯内存测试表面，实现 `Surface` 协议。"""

    def __init__(self) -> None:
        """初始化空文本、零页首偏移、默认 10 列宽与调用记录字段。"""
        self.text = ""
        self.page = 0
        self.cols = 10
        self.shown: tuple[str, bool, bool, bool] | None = None
        self.focus: list[bool] = []
        self.closed = False

    def px(self, text: str) -> int:
        """按 `cols` 折行并按每行 10 像素计算给定文本的总像素高度。"""
        rows = [max(1, -(-len(line) // self.cols)) for line in text.split("\n")]
        return 10 * sum(rows)

    def commit(self, ops: tuple[RenderOp, ...]) -> None:
        """将渲染操作中的文本与按钮文案追加到 `text`。"""
        self.text += _plain(ops)

    def clear(self, event: Clear) -> None:
        """在清理目标为 `"screen"` 时清空 `text` 并将 `page` 重置为 0。"""
        if event.target == "screen":
            self.text, self.page = "", 0

    def measure(self, ops: tuple[RenderOp, ...]) -> int:
        """计算当前未读内容拼接给定操作后的总像素高度。"""
        return self.px(self.text[self.page :] + _plain(ops))

    def page_px(self) -> int:
        """计算当前未读内容 `text[page:]` 的像素高度。"""
        return self.px(self.text[self.page :])

    def unread(self) -> bool:
        """返回 `page` 是否小于 `text` 总长度。"""
        return self.page < len(self.text)

    def confirm(self) -> bool:
        """将 `page` 推进到 `text` 末尾并返回位置是否发生推进。"""
        moved, self.page = self.unread(), len(self.text)
        return moved

    def advance(self, height: int) -> bool:
        """按每行 10 像素与 `cols` 折行将 `page` 向后推进一屏，并返回位置是否发生推进。"""
        rows, page = height // 10, self.page
        for line in self.text[page:].split("\n")[:-1]:
            need = max(1, -(-len(line) // self.cols))
            if need > rows:
                page += max(rows, page == self.page) * self.cols
                break
            rows -= need
            page += len(line) + 1
        moved, self.page = page > self.page, min(page, len(self.text))
        return moved

    def armed(self, focus: bool) -> None:
        """记录本次请求就绪回调的 `focus` 参数。"""
        self.focus.append(focus)

    def show(self, view: str, top: bool, cue: bool, align: bool) -> None:
        """记录本次 `show` 传入的视口模式、页首对齐、继续提示与对齐标志。"""
        self.shown = (view, top, cue, align)

    def close(self) -> None:
        """将 `closed` 标记设为 True。"""
        self.closed = True


def _plain(ops: tuple[RenderOp, ...]) -> str:
    return "".join(getattr(op, "text", getattr(op, "label", "")) for op in ops)


class Rig:
    """组装 `Sheet`、`InputGate` 与 `Pager` 的测试夹具，便于按初始状态驱动各类输入。"""

    def __init__(self, state: str = "flowing", view: str = "follow") -> None:
        """按指定初始状态与视口模式创建夹具，预置 10 列 5 行尺寸与三行未读输出。"""
        self.sheet = Sheet()
        self.sent: list[UiResponse] = []
        self.gate = InputGate(1)
        self.pager = Pager(self.gate, self.sheet, self.send)
        self.size(10, 5)
        self.out(*"abc")
        if state == "hold":
            self.out(*"de")
        elif state != "flowing":
            self.pager.receive(
                [{"choose": CHOOSE, "text": TEXT}.get(state, WAIT)]
            )
        if view == "browsing":
            self.pager.scroll(False)

    def send(self, response: UiResponse) -> bool:
        """记录收到的应答并返回 True，模拟端口接受应答。"""
        self.sent.append(response)
        return True

    def size(self, cols: int, rows: int) -> None:
        """按给定列数与行数同步更新测试表面列宽与分页器阅读区尺寸。"""
        self.sheet.cols = cols
        self.pager.resize(cols * 10, rows * 10)

    def out(self, *lines: str) -> None:
        """将多段测试文本包装为单个 `RenderChunk` 并送入 `Pager.receive`。"""
        ops = tuple(
            TextOp(doc(line) if len(line) == 1 else f"{line}\n")
            for line in lines
        )
        self.pager.receive([RenderChunk("s", 1, ops)])

    def look(self) -> tuple[str, str, int, bool]:
        """返回 `(attention, view, 队列长度, 是否有未读)` 四元组以便断言。"""
        attention = self.gate.attention.attention
        unread = self.sheet.unread()
        return attention, self.pager.view, len(self.pager.queue), unread
