"""进度条协议渲染指令定义模块。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BarOp:
    """游戏逻辑发出的比例条渲染指令，由前端按字符列宽与前景/底轨资源主色绘制平滑进度条。"""

    fill_asset: str
    track_asset: str
    width: int
    value: int
    max_value: int
