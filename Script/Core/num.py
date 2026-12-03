"""连续数值：整数或有理数，从不为浮点；只在显示时取整"""

import functools
import math
import random
from fractions import Fraction

type Num = int | Fraction


@functools.lru_cache(maxsize=256)
def _exact_float(x: float) -> Fraction:
    """将浮点数按 6 位小数转为精确有理数并缓存重复值"""
    return Fraction(f"{x:.6f}")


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
    return _exact_float(x)


def shown(x: Num) -> int:
    """
    显示用的取整：向下取整
    Keyword arguments:
    x -- 数值
    Return arguments:
    int -- 显示的整数
    """
    if isinstance(x, int):
        return x
    if isinstance(x, Fraction):
        return x.numerator // x.denominator
    return math.floor(x)


def whole(x: Num) -> int:
    """
    作为比率、上下限、下标或次数读取时的取整：向下取整
    Keyword arguments:
    x -- 数值
    Return arguments:
    int -- 整数
    """
    if isinstance(x, int):
        return x
    if isinstance(x, Fraction):
        return x.numerator // x.denominator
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
    pct = random.randint(low, high)
    if isinstance(x, int):
        return Fraction(x * pct, 100)
    if isinstance(x, Fraction):
        return Fraction(x.numerator * pct, x.denominator * 100)
    return x * Fraction(pct, 100)


def _clamp_lo(value: Num, lo: Num | None) -> Num:
    """按可选下限夹住数值，小于下限时返回下限本身"""
    if lo is None:
        return value
    return lo if value < lo else value


def add_rational(
    old: Num,
    numer: int,
    denom: int,
    *,
    hi: Num | None = None,
    lo: Num | None = None,
) -> Num:
    """
    以整数精确计算 old + numer/denom 并按可选上下限夹住，值与类型同先 min(hi) 再 max(lo)
    Keyword arguments:
    old -- 原数值（int 或 Fraction）
    numer -- 增量分子
    denom -- 增量分母（正整数）
    hi -- 上限，None 时不夹
    lo -- 下限，None 时不夹
    Return arguments:
    Num -- 夹住后的精确数值，越界时直接返回界值不分配 Fraction
    """
    if denom <= 0:
        raise ValueError(f"denom must be positive, got {denom}")
    if type(old) is int:
        sn = old * denom + numer
        sd = denom
    else:
        od = old.denominator
        if od == denom:
            sn = old.numerator + numer
            sd = denom
        else:
            sn = old.numerator * denom + numer * od
            sd = od * denom
    if hi is not None:
        if type(hi) is int:
            if sn > hi * sd:
                return _clamp_lo(hi, lo)
        elif sn * hi.denominator > hi.numerator * sd:
            return _clamp_lo(hi, lo)
    if lo is not None:
        if type(lo) is int:
            if sn < lo * sd:
                return lo
        elif sn * lo.denominator < lo.numerator * sd:
            return lo
    if numer == 0 and type(old) is Fraction:
        return old
    return Fraction(sn, sd)
