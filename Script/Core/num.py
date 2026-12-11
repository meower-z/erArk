"""连续数值：以 SCALE = 10_000 缩放的四位定点整数 Num，从不为浮点或分数；显示与取整向下取整"""

import math
import random
from fractions import Fraction
from typing import Final, NewType

SCALE: Final[int] = 10_000

Num = NewType("Num", int)


def div_round(a: int, b: int) -> int:
    """
    纯整数四舍六入五成双除法，对任意符号与 round(Fraction(a, b)) 一致
    Keyword arguments:
    a -- 分子
    b -- 分母（为 0 时抛 ZeroDivisionError）
    Return arguments:
    int -- 舍入后的整数
    """
    if b == 0:
        raise ZeroDivisionError("division by zero")
    if b < 0:
        a = -a
        b = -b
    q, r = divmod(a, b)
    twice = r + r
    if twice > b or (twice == b and (q & 1)):
        return q + 1
    return q


def from_int(n: int) -> Num:
    """将未缩放整数转换为四位定点整数"""
    return Num(n * SCALE)


def from_ratio(n: int, d: int) -> Num:
    """将精确有理数 n/d 按四舍六入五成双转换为四位定点整数"""
    return Num(div_round(n * SCALE, d))


def mul_ratio(x: Num, n: int, d: int) -> Num:
    """按整数比例 n/d 向下取整缩放定点整数"""
    return Num((x * n) // d)


def mul_fp(a: Num, b: Num) -> Num:
    """两个四位定点整数相乘并向下取整还原尺度"""
    return Num((a * b) // SCALE)


def to_float(x: Num) -> float:
    """将四位定点整数显式反缩放为浮点数"""
    return x / SCALE


def exact(x: int | float | str | Fraction) -> Num:
    """
    将外部或旧存档的未缩放数值按四舍六入五成双转为四位定点整数；拒绝 bool 与非有限浮点
    Keyword arguments:
    x -- 要转换的未缩放数值（int、Fraction、有限 float 或 str）
    Return arguments:
    Num -- 四位定点整数（值 × SCALE）
    """
    if isinstance(x, bool):
        raise TypeError(f"bool is not a valid Num input: {x!r}")
    if isinstance(x, int):
        return Num(x * SCALE)
    if isinstance(x, Fraction):
        return Num(div_round(x.numerator * SCALE, x.denominator))
    if isinstance(x, str):
        frac = Fraction(x)
        return Num(div_round(frac.numerator * SCALE, frac.denominator))
    if not isinstance(x, float):
        raise TypeError(f"unsupported Num input: {x!r}")
    if not math.isfinite(x):
        raise ValueError(f"non-finite float is not a valid Num: {x!r}")
    numerator, denominator = x.as_integer_ratio()
    return Num(div_round(numerator * SCALE, denominator))


def shown(x: Num) -> int:
    """
    显示用的取整：向下取整
    Keyword arguments:
    x -- 四位定点整数
    Return arguments:
    int -- 显示的整数
    """
    return x // SCALE


def whole(x: Num) -> int:
    """
    作为比率、上下限、下标或次数读取时的取整：向下取整
    Keyword arguments:
    x -- 四位定点整数
    Return arguments:
    int -- 整数
    """
    return x // SCALE


def jitter(x: Num, low: int, high: int) -> Num:
    """
    以整百分比随机浮动并向下取整，只抽一次
    Keyword arguments:
    x -- 基础定点值
    low -- 最低百分比
    high -- 最高百分比
    Return arguments:
    Num -- (x * randint(low, high)) // 100
    """
    return Num((x * random.randint(low, high)) // 100)
