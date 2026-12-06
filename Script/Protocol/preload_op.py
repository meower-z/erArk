"""图片预热协议渲染指令定义模块。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PreloadImagesOp:
    """游戏逻辑发出的非可见图片预热提示指令，通知前端在后台预解码指定资源编号元组。"""

    asset_ids: tuple[str, ...]
