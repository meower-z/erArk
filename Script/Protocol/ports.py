"""
协议端口抽象接口模块，定义三套 typing.Protocol 契约。
UiPort 与 SessionPort 分别供游戏逻辑侧与前端界面侧使用。
Delta 定义数值变化回调的函数签名。
"""

from collections.abc import Sequence
from typing import Protocol, Unpack

from Script.Protocol.delta_events import DeltaEntry
from Script.Protocol.diagnostic_events import (
    DiagnosticLevel,
    DiagnosticNotice,
)
from Script.Protocol.messages import (
    AttachmentSnapshot,
    BackendEvent,
    ClearTarget,
    Continue,
    Exit,
    ExitReason,
    NarrativeOp,
    PanelMode,
    RenderOp,
    StorySegment,
    SubmitChoice,
    SubmitText,
    UiResponse,
)
from Script.Protocol.narrative_events import EventFacts


class UiPort(Protocol):
    """
    游戏逻辑工作线程侧使用的输出与输入请求端口协议。
    各传输实现按此契约处理指令缓冲、事件序号、暂停跳过、输入请求与会话取消。
    """

    def emit_op(self, op: RenderOp) -> None:
        """
        缓冲一条渲染指令，达到分块条数或字节阈值时刷出为 RenderChunk。
        若缓冲中已有其他输出函数写入的指令，本方法先按原类型将其刷出以保持顺序。
        若触发刷出且传输队列满，在有控制器接入时阻塞至队列空出、控制器断连或会话关闭。
        会话非开放态或在等待投递期间关闭时抛出 SessionCancelled。

        参数：
        op (RenderOp) -- 待发送的渲染指令

        返回值：None
        """

    def emit_narrative(self, op: NarrativeOp) -> None:
        """
        缓冲一条叙事渲染指令，发布时产出 NarrativeChunk。
        若缓冲中已有其他输出函数写入的指令，本方法先按原类型将其刷出以保持顺序。
        达到分块条数或字节阈值时刷出，拆分出的每个批次均保持 NarrativeChunk 类型。
        op 不属于 NarrativeOp 时本方法立即抛出 TypeError，不缓冲该指令且不刷出已有缓冲。
        若触发刷出且传输队列满，在有控制器接入时阻塞至队列空出、控制器断连或会话关闭。
        会话非开放态或在等待投递期间关闭时抛出 SessionCancelled。

        参数：
        op (NarrativeOp) -- 待发送的叙事渲染指令

        返回值：None
        """

    def emit_story(
        self,
        *,
        notice: Sequence[NarrativeOp] = (),
        story: Sequence[NarrativeOp] = (),
        segments: Sequence[StorySegment] = (),
    ) -> None:
        """
        先按序刷出已有缓冲，再整包发布一个 StoryPacket，不受条数与字节阈值拆分。
        支持 notice/story 简写或 segments 有序分段，两者不可混用；
        若当前存在未闭合的实时预览，闭合包标记 previewed=True 且分段须与已发预览合并结果一致。
        含非 NarrativeOp 或非 StorySegment 抛 TypeError，为空、混用或与预览不一致抛 ValueError，失败时不触动缓冲。
        会话关闭或在等待投递期间关闭时抛 SessionCancelled。

        参数：
        notice (Sequence[NarrativeOp]) -- 简短机械提示指令序列，默认为空
        story (Sequence[NarrativeOp]) -- 文学剧情或对话指令序列，默认为空
        segments (Sequence[StorySegment]) -- 按呈现顺序排列的剧情分段序列，默认为空

        返回值：None
        """

    def preview_story(self, segments: Sequence[StorySegment]) -> None:
        """
        先按序刷出已有缓冲，再发布一条 StoryPreview 作为下一个 StoryPacket 的实时增量预览，不受分块阈值拆分。
        segments 为空抛 ValueError，含非 StorySegment 抛 TypeError，失败时不触动缓冲。
        会话关闭或在等待投递期间关闭时抛 SessionCancelled。

        参数：
        segments (Sequence[StorySegment]) -- 本次新增的有序剧情分段序列

        返回值：None
        """

    def emit_summary(self, ops: Sequence[NarrativeOp]) -> None:
        """
        先按序刷出已有缓冲，再整包发布一个 SummaryPacket，不受条数与字节阈值拆分。
        含非 NarrativeOp 抛 TypeError，ops 为空抛 ValueError，失败时不触动缓冲。
        会话关闭或在等待投递期间关闭时抛 SessionCancelled。

        参数：
        ops (Sequence[NarrativeOp]) -- 数值与数据汇总指令序列

        返回值：None
        """

    def emit_panel(self, op: RenderOp) -> None:
        """
        缓冲一条交互面板渲染指令，发布时整帧产出单个 PanelChunk，不按条数或字节阈值自动拆分。
        带 listener 的 ScriptedUiPort 测试端口仍按逐条直出语义交付。
        若缓冲中已有其他输出函数写入的指令，本方法先按原类型将其刷出以保持顺序。
        若触发刷出且传输队列满，在有控制器接入时阻塞至队列空出、控制器断连或会话关闭。
        会话非开放态或在等待投递期间关闭时抛出 SessionCancelled。

        参数：
        op (RenderOp) -- 待发送的面板渲染指令

        返回值：None
        """

    def begin_panel_frame(self, *, discard_buffered: bool = True) -> None:
        """
        标记下一帧交互面板为整帧覆写（replace=True）。
        discard_buffered 为真且缓冲已有面板指令时仅保留样式与背景指令并丢弃过期面板操作；
        为假时保留已缓冲的面板反馈一并随下一帧覆写发出。非面板缓冲会先按原类型刷出。

        参数：
        discard_buffered (bool) -- 是否丢弃当前缓冲中未刷出的非样式面板操作，默认为 True

        返回值：None
        """

    def flush(self) -> None:
        """
        将已缓冲的渲染指令立即发布为一条批次事件，不触发暂停或输入请求，无缓冲时不发事件。
        事件类型与写入该缓冲的输出函数对应，分别为 `RenderChunk`、`NarrativeChunk` 或 `PanelChunk`。

        参数：无

        返回值类型：None -- 会话未处于打开状态时抛出 `SessionCancelled`
        """

    def clear(self, target: ClearTarget) -> None:
        """
        先刷出已缓冲的渲染指令，再发出 Clear 事件清理目标区域。
        传输队列满且有控制器接入时阻塞等待空位，会话非开放态或等待期间关闭时抛出 SessionCancelled。

        参数：
        target (ClearTarget) -- 清理目标，取值为 "screen"、"input" 或 "buttons"

        返回值：None
        """

    def sync_panel(self, panel_id: int, mode: PanelMode) -> None:
        """
        先刷出已缓冲的渲染指令并关闭暂停跳过状态，再发出 SyncPanel 事件同步面板状态。
        传输队列满且有控制器接入时阻塞等待空位，会话非开放态或等待期间关闭时抛出 SessionCancelled。

        参数：
        panel_id (int) -- 目标面板编号
        mode (PanelMode) -- 面板模式，取值为 "pre_game"、"pick" 或 "settle"

        返回值：None
        """

    def set_skip_pauses(self, enabled: bool) -> None:
        """
        先刷出已缓冲的渲染指令，再更新暂停跳过开关并发布 SkipPauses 事件。
        会话处于开放态时每次调用都会发布该事件，即使 enabled 与当前开关状态相同。
        传输队列满且有控制器接入时，本方法会阻塞等待队列空位。
        会话非开放态或在等待投递期间关闭时，本方法抛出 SessionCancelled。

        参数：
        enabled (bool) -- 为 True 时启用跳过可跳过暂停，为 False 时关闭

        返回值：None
        """

    def pause(
        self, *, skippable: bool = True, line_mode: bool = False
    ) -> Continue:
        """
        先刷出已缓冲的渲染指令，并在需要等待时发出 Pause 请求。
        当 skippable 为 True 且暂停跳过已开启时立即返回跳过态 Continue 且不发事件，
        否则发出 Pause 并等待合法 Continue（跨线程实现阻塞等待前端提交，同线程脚本实现同步调用应答器）。
        会话非开放态或在等待期间被取消、关闭时抛出 SessionCancelled。

        参数：
        skippable (bool) -- 是否允许被暂停跳过模式略过，默认为 True
        line_mode (bool) -- 是否为行级暂停模式，默认为 False

        返回值：Continue -- 前端返回的继续响应或跳过时即时构造的 Continue
        """

    def choose(
        self, valid_ids: tuple[str, ...], *, echo: bool = False
    ) -> SubmitChoice:
        """
        先刷出已缓冲指令并关闭暂停跳过状态，再发出 Choose 事件并等待合法 SubmitChoice（跨线程实现阻塞等待前端提交，
        同线程脚本实现同步调用应答器）。
        会话非开放态或在等待期间被取消、关闭时抛出 SessionCancelled。

        参数：
        valid_ids (tuple[str, ...]) -- 供前端展示与参考的候选命令编号元组
        echo (bool) -- 是否指示前端回显所选输入，默认为 False

        返回值：SubmitChoice -- 前端返回的选择响应
        """

    def input_text(
        self, max_len: int, *, allow_empty: bool = False
    ) -> SubmitText:
        """
        先刷出已缓冲指令并关闭暂停跳过状态，
        再发出 InputText 事件并等待符合长度与非空约束的 SubmitText（跨线程实现阻塞等待前端提交，
        同线程脚本实现同步调用应答器）。
        会话非开放态或在等待期间被取消、关闭时抛出 SessionCancelled。

        参数：
        max_len (int) -- 允许提交文本的最大字符长度
        allow_empty (bool) -- 是否允许提交空字符串，默认为 False

        返回值：SubmitText -- 前端返回的文本输入响应
        """

    def emit_diagnostic(
        self,
        level: DiagnosticLevel,
        summary: str,
        *,
        detail: str = "",
        source: str = "",
        count: int = 1,
    ) -> None:
        """
        向带外通道发送一条诊断通知，不刷出已缓冲指令、不写入屏幕投影且不阻塞于主事件队列容量。
        非法 level、空白 summary 或负数 count 抛 ValueError；会话非开放态时静默返回，不抛 SessionCancelled。
        """

    def finish(self, reason: ExitReason, save_slot: str | None = None) -> None:
        """
        打包已缓冲的渲染指令并生成保存 Exit 事件，随后发布末尾渲染块（若有）与 Exit 事件，
        并将仍处于开放态的会话标记为已结束。
        在末尾渲染块与 Exit 事件投递完成前，该 Exit 事件已对 SessionPort.pending_exit 可见。
        传输队列满且有控制器接入时，本方法阻塞等待队列空位。
        等待期间若有控制器重连，本方法不等待队列空位而直接正常返回，即使随后会话关闭也不抛出异常。
        会话初始非开放态，或在未发生重连的等待期间关闭时，本方法抛出 SessionCancelled。
        会话结束后，再调用除 close 以外的 UiPort 方法都会抛出 SessionCancelled。

        参数：
        reason (ExitReason) -- 退出原因，取值为 "normal"、"error" 或 "cancelled"
        save_slot (str | None) -- 可选的关联存档槽位名称，默认为 None

        返回值：None
        """

    def close(self, reason: str = "closed") -> None:
        """
        立即关闭会话，不阻塞且不抛出 SessionCancelled。
        会话处于开放态时，本方法丢弃已缓冲指令与未送达事件，并以 SessionCancelled 唤醒等待中的工作线程。
        若 finish 已生成 Exit 事件、仍在等待投递且期间尚无控制器重连，本方法向在线控制器发送该已有 Exit 事件。
        会话处于开放态且尚未生成 Exit 事件时，本方法向在线控制器发送新的取消 Exit 事件。
        会话已结束或已关闭时，本方法保留队列内事件且不发出多余 Exit 事件。

        参数：
        reason (str) -- 记录在取消异常中的关闭原因，默认为 "closed"

        返回值：None
        """


class SessionPort(Protocol):
    """
    前端界面侧使用的会话接入、事件读取与响应提交端口协议。
    各前端传输实现按此契约校验令牌与控制器代次，并处理事件消费、响应校验与通过 Cancel 结束会话。
    """

    def attach(self, auth_token: str) -> AttachmentSnapshot:
        """
        校验令牌并接管当前会话控制权，不阻塞。
        令牌不匹配时，本方法抛出 PermissionError。
        校验通过后，本方法递增 controller_epoch 并使旧控制器失效，同时唤醒旧控制器的阻塞读取使其返回 None。
        本方法随后清空待读队列、重标挂起请求代次，并在会话已有退出事件时将其重新入队。
        若 finish 仍在等待投递，本方法同时将当前会话标记为已结束，使该 finish 不等待队列空位而直接返回。
        前端收到快照后先清空自身屏幕，按序重放 projection 后再处理后续实时事件。

        参数：
        auth_token (str) -- 前端提供的会话认证令牌

        返回值：AttachmentSnapshot -- 包含新代次、水位序号、屏幕投影、挂起请求与当前暂停跳过状态的接入快照
        """

    def detach(self, controller_epoch: int) -> None:
        """
        断开当前控制器的接入状态，不阻塞。
        当前已接入且 controller_epoch 匹配时移除控制器并清空待读队列，
        同时唤醒等待队列空位的工作线程以及该控制器阻塞中的 receive 调用（使其返回 None）。
        过期代次不做任何处理。

        参数：
        controller_epoch (int) -- 调用方持有的控制器代次编号

        返回值：None
        """

    def drain(
        self, controller_epoch: int, max_events: int = 64
    ) -> list[BackendEvent]:
        """
        非阻塞地从待读队列头部批量取出后端事件，不抛出 SessionCancelled。
        未接入或 controller_epoch 不是当前代次时立即返回空列表，不消费队列中的事件。
        取出非空批次后会唤醒因队列满而等待的工作线程。

        参数：
        controller_epoch (int) -- 调用方持有的控制器代次编号
        max_events (int) -- 本次最多取出的事件条数，默认为 64

        返回值：list[BackendEvent] -- 先进先出取出的事件列表，无权读取或队空时返回空列表
        """

    def drain_diagnostics(
        self, controller_epoch: int, max_events: int = 64
    ) -> list[DiagnosticNotice]:
        """
        非阻塞地从带外诊断队列头部取出最多 max_events 条诊断通知，不消费主事件队列且不抛 SessionCancelled。
        未接入、代次不匹配或 max_events <= 0 时返回空列表。
        """

    def receive(
        self, controller_epoch: int, timeout: float | None = None
    ) -> BackendEvent | None:
        """
        按控制器代次等待并取出下一条后端事件，不抛出 SessionCancelled。
        未接入或 controller_epoch 不是当前代次时立即返回 None，不消费队列事件。
        等待期间若新控制器接入或当前控制器断连，立刻返回 None 而不取走事件。
        否则阻塞至收到事件、等待超时或会话关闭，取出事件后唤醒等待队列空位的工作线程。

        参数：
        controller_epoch (int) -- 调用方持有的控制器代次编号
        timeout (float | None) -- 最长等待秒数，为 None 时不设时限，默认为 None

        返回值：BackendEvent | None -- 取出的下一条事件，失去控制权、超时或已关闭且队空时为 None
        """

    def controls(self, controller_epoch: int) -> bool:
        """
        非阻塞地查询调用方是否仍是当前在线的会话控制器。
        本方法不消费待读事件队列，不应答或唤醒等待中的游戏工作线程，也不抛出 SessionCancelled。
        仅在会话当前有控制器在线且 controller_epoch 等于当前代次时返回 True，未接入或代次不匹配时返回 False。
        会话经由 finish、Cancel 或 close 结束不改变本方法的判定结果。
        在当前控制器调用 detach 或新控制器调用 attach 接管前，本方法对当前代次仍返回 True。

        参数：
        controller_epoch (int) -- 调用方持有的控制器代次编号

        返回值：bool -- 调用方为当前在线控制器时返回 True，否则返回 False
        """

    def pending_exit(self, controller_epoch: int) -> Exit | None:
        """
        非阻塞地查询当前会话是否已产生退出事件，不消费待读队列中的事件且不抛出 SessionCancelled。
        仅在控制器在线且 controller_epoch 为当前代次时返回已记录的 Exit 事件，
        包括 finish 仍在等待队列空位时已生成的 Exit。
        会话尚未产生退出事件、当前未接入或 controller_epoch 不是当前代次时返回 None。

        参数：
        controller_epoch (int) -- 调用方持有的控制器代次编号

        返回值：Exit | None -- 已记录的会话退出事件，无退出事件或调用方无控制权时为 None
        """

    def submit(self, response: UiResponse) -> bool:
        """
        非阻塞地向会话提交前端响应，在锁内校验会话开放态、控制器在线、代次一致以及与当前挂起请求的编号、
        类型和文本约束是否匹配。
        提交合法的 Cancel 会触发会话关闭并使工作侧抛出 SessionCancelled，被拒绝的响应不改变挂起状态。

        参数：
        response (UiResponse) -- 待提交的 Continue、SubmitChoice、SubmitText 或 Cancel 响应

        返回值：bool -- 响应被接受时返回 True，被拒绝时返回 False
        """


class Delta(Protocol):
    """数值变化回调的函数签名协议。"""

    def __call__(
        self,
        entries: tuple[DeltaEntry, ...],
        *,
        source: str,
        summary_text: str | None,
        use_text_width: bool,
        **facts: Unpack[EventFacts],
    ) -> None:
        """
        接收一组数值变化项及其显示选项并完成输出。
        Keyword arguments:
        entries -- tuple[DeltaEntry, ...]，数值变化项元组
        source -- str，事件来源标识
        summary_text -- str | None，整段显示文本，无摘要文本时为 None
        use_text_width -- bool，为真时按配置的文本宽度排版
        facts -- EventFacts，可选的事件事实关键字参数（actors、location、involves_player、category）
        Return arguments:
        None -- 无返回值
        """
