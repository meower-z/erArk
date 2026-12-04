"""取出口上文本里的 {img:图片名} 标签，转成剧情段的行内图片片段"""

import re

from Script.Protocol.narrative_payloads import Image

TAG = re.compile(r"\{img:([^\}]+)\}")
""" 口上图片标签的正则，分组为图片名 """


def split_images(talk_text: str) -> tuple[str, tuple[Image, ...]]:
    """
    按出现顺序取出口上文本里的图片标签，并从文本中去掉这些标签
    Keyword arguments:
    talk_text -- str，口上文本
    Return arguments:
    tuple[str, tuple[Image, ...]] -- 去掉标签后的文本与按序排列的图片片段
    """
    images = tuple(Image(name) for name in TAG.findall(talk_text))
    return TAG.sub("", talk_text), images
