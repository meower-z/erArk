"""
数值变化项协议的数据类型定义模块，仅导入 Python 标准库。
本模块定义不可变数据类 DeltaEntry 与数值类型别名 DeltaValue。
DeltaEntry 描述一项数值变化，在构造时校验全部字段。
"""

import math
from dataclasses import dataclass

type DeltaValue = int | float | str | None
""" 数值变化字段的取值类型，运行时接受非布尔整数、有限浮点数、字符串与 None。 """


def _require(ok: bool, message: str) -> None:
    """
    条件不成立时抛出 ValueError。
    Keyword arguments:
    ok -- bool，校验条件
    message -- str，异常信息
    Return arguments:
    None -- 无返回值
    """
    if not ok:
        raise ValueError(message)


def _value(value: object) -> bool:
    """
    判断取值是否为合法的 DeltaValue。
    Keyword arguments:
    value -- object，待判断的取值
    Return arguments:
    bool -- None、字符串、非布尔整数或有限浮点数时为 True，其余为 False
    """
    if isinstance(value, bool):
        return False
    if value is None or isinstance(value, (str, int)):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _label(value: object) -> bool:
    """
    判断取值是否为去除首尾空白后非空的字符串。
    Keyword arguments:
    value -- object，待判断的取值
    Return arguments:
    bool -- 去除首尾空白后非空的字符串返回 True，其余返回 False
    """
    return isinstance(value, str) and value.strip() != ""


@dataclass(frozen=True, slots=True)
class DeltaEntry:
    """
    不可变数值变化项，包含对象名 target_label、字段名 field 与变化量 delta。
    before 与 after 为可选的变化前后值，默认均为 None。
    unit 为数值单位，默认为空字符串。
    """

    target_label: str
    field: str
    delta: DeltaValue
    before: DeltaValue = None
    after: DeltaValue = None
    unit: str = ""

    def __post_init__(self) -> None:
        """校验 target_label、field、三项数值与 unit 的类型和取值，不满足时抛出 ValueError。"""
        _require(
            _label(self.target_label),
            f"target_label {self.target_label!r} is not a non-blank str",
        )
        _require(
            _label(self.field), f"field {self.field!r} is not a non-blank str"
        )
        for name in ("delta", "before", "after"):
            value = getattr(self, name)
            _require(_value(value), f"{name} {value!r} is not a DeltaValue")
        _require(isinstance(self.unit, str), f"unit {self.unit!r} is not a str")
