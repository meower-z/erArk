"""不依赖 Tk 的后端事件收件箱模块，按到达顺序缓存事件并在文本区可显示且无挂起请求时逐条提交。"""

from collections import deque
from collections.abc import Callable, Iterable

from Script.Frontend.Tk.gate import InputGate
from Script.Protocol import BackendEvent

INBOX_LIMIT = 256
"""收件箱容量基准值，用于计算 `Presenter.room` 返回的剩余可拉取事件条数。"""


class Presenter:
    """按到达顺序缓存后端事件并在门控允许时逐条提交给回调的呈现协调器。"""

    def __init__(
        self, gate: InputGate, commit: Callable[[BackendEvent], None]
    ) -> None:
        """
        初始化呈现协调器，绑定输入门控与事件提交回调，并创建空的先进先出事件队列。

        参数：
        gate (InputGate) -- 提供文本区可显示状态与挂起请求状态的输入门控
        commit (Callable[[BackendEvent], None]) -- 将单条后端事件应用到前端的回调函数

        返回值类型：None
        """
        self._gate = gate
        self._commit = commit
        self._inbox: deque[BackendEvent] = deque()

    def room(self) -> int:
        """
        返回收件箱距 `INBOX_LIMIT` 的剩余空间，供事件泵决定本轮从端口最多拉取的条数。

        参数：无

        返回值类型：int -- `INBOX_LIMIT` 减去当前队列中待提交事件数得到的差值
        """
        return INBOX_LIMIT - len(self._inbox)

    def receive(self, events: Iterable[BackendEvent]) -> list[BackendEvent]:
        """
        将一批后端事件按序追加到队列尾部，并立即调用 `reconcile` 推进队头提交。

        参数：
        events (Iterable[BackendEvent]) -- 按到达顺序排列的后端事件序列

        返回值类型：list[BackendEvent] -- 本次 `reconcile` 按提交顺序已提交的后端事件列表，未提交时为空列表
        """
        self._inbox.extend(events)
        return self.reconcile()

    def reconcile(self) -> list[BackendEvent]:
        """
        在队列非空、文本区可显示且门控无挂起请求时，从队头依次取出事件并调用提交回调。
        上述任一条件不满足时循环停止，剩余事件按原序留在队列中等待下次推进。

        参数：无

        返回值类型：list[BackendEvent] -- 本次按提交顺序已提交的后端事件列表，未提交时为空列表
        """
        gate, committed = self._gate, []
        while self._inbox and gate.ready and gate.request is None:
            committed.append(self._inbox.popleft())
            self._commit(committed[-1])
        return committed
