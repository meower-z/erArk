"""前端启动阶段使用的纯数据引导配置协议，仅依赖 Python 标准库。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InputBoxStyle:
    """指令输入框颜色与字体覆盖样式；字体为空或字号为 None 时由前端按默认值回退。"""

    foreground: str = "#c8c8c8"
    background: str = "#000"
    selectbackground: str = "grey"
    font: str = ""
    font_size: int | None = None


@dataclass(frozen=True, slots=True)
class FrontendBootstrap:
    """后端在启动前一次性准备并传递给前端的不可变纯数据引导载荷。"""

    input_style: InputBoxStyle = InputBoxStyle()
    scroll_bottom_label: str = "↓最新"
    continue_label: str = "▼继续"
    warmup_lines: tuple[str, ...] = ()
