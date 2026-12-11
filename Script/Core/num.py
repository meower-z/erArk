"""连续数值：整数或有理数，从不为浮点；只在显示时取整"""

import math
import random
from fractions import Fraction
from typing import Final

SCALE: Final[int] = 10_000

type Num = int | Fraction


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


def from_int(n: int) -> int:
    """将未缩放整数转换为四位定点整数"""
    return n * SCALE


def from_ratio(n: int, d: int) -> int:
    """将精确有理数 n/d 按四舍六入五成双转换为四位定点整数"""
    return div_round(n * SCALE, d)


def mul_ratio(x: int, n: int, d: int) -> int:
    """按整数比例 n/d 向下取整缩放定点整数"""
    return (x * n) // d


def mul_fp(a: int, b: int) -> int:
    """两个四位定点整数相乘并向下取整还原尺度"""
    return (a * b) // SCALE


def to_float(x: int) -> float:
    """将四位定点整数显式反缩放为浮点数"""
    return x / SCALE


def exact(x: int | float | str | Fraction) -> Num:
    """
    转为精确值：int 与 Fraction 原样返回，str 经 Fraction(str)，float 取 6 位小数
    Keyword arguments:
    x -- 要转换的值
    Return arguments:
    Num -- 精确值
    """
    if isinstance(x, int | Fraction):
        return x
    if isinstance(x, str):
        return Fraction(x)
    return Fraction(f"{x:.6f}")


def shown(x: Num) -> int:
    """
    显示用的取整：向下取整
    Keyword arguments:
    x -- 数值
    Return arguments:
    int -- 显示的整数
    """
    return math.floor(x)


def whole(x: Num) -> int:
    """
    作为比率、上下限、下标或次数读取时的取整：向下取整
    Keyword arguments:
    x -- 数值
    Return arguments:
    int -- 整数
    """
    return math.floor(x)


def jitter(x: Num, low: int, high: int) -> Num:
    """
    以整百分比随机浮动，只抽一次
    Keyword arguments:
    x -- 基础值
    low -- 最低百分比
    high -- 最高百分比
    Return arguments:
    Num -- x * randint(low, high) / 100
    """
    return x * Fraction(random.randint(low, high), 100)
