"""游戏日历的纯整数换算：季月归并、绝对游戏日与分钟数、星期推算"""

import datetime

SEASON_MONTH_LIST = (3, 6, 9, 12)
""" 游戏日历的季月：一年只有春夏秋冬 3/6/9/12 四个月，其余月份被时钟跳过 """
SEASON_DAY = 30
""" 游戏日历每个季月固定 30 天，30 日的下一刻就是下一个季月的 1 日，不存在 31 日 """
YEAR_DAY = SEASON_DAY * len(SEASON_MONTH_LIST)
""" 游戏一年的天数（120 天） """
MINUTES_PER_DAY = 24 * 60
""" 一天的分钟数 """
CALENDAR_ANCHOR = datetime.datetime(2019, 3, 1)
""" 游戏日与公历日的对齐基准（默认开局日）：星期、月相从这一天起按游戏日连续推进，开局这一天与公历一致 """

_SEASON_MONTH = (0, 3, 3, 3, 6, 6, 6, 9, 9, 9, 12, 12, 12)
""" 月份 1..12 到归并后季月的查找表 """
_SEASON_DAY_OFFSET = (0, 0, 0, 0, 30, 30, 30, 60, 60, 60, 90, 90, 90)
""" 月份 1..12 对应季月在游戏年内的起始日偏移 """


def season_month(month: int) -> int:
    """
    将任意月份归并为四季月（3/6/9/12），非季月归到其后的季月
    Keyword arguments:
    month -- 月份（1~12）
    Return arguments:
    int -- 归并后的四季月份
    """
    return _SEASON_MONTH[month] if 1 <= month <= 12 else month


def play_day(date: datetime.datetime) -> int:
    """
    把时间换算成游戏日历上的绝对游戏日序号，规则同 get_play_time
    Keyword arguments:
    date -- 时间（GameTime 或普通 datetime 均可）
    Return arguments:
    int -- 游戏日序号
    """
    month = date.month
    day_index = date.year * YEAR_DAY + _SEASON_DAY_OFFSET[month]
    if _SEASON_MONTH[month] != month:
        return day_index
    if date.day > SEASON_DAY:
        return day_index + SEASON_DAY
    return day_index + date.day - 1


ANCHOR_DAY = play_day(CALENDAR_ANCHOR)
""" CALENDAR_ANCHOR 的绝对游戏日序号 """
ANCHOR_WEEKDAY = CALENDAR_ANCHOR.weekday()
""" CALENDAR_ANCHOR 对应的星期（0~6） """


def play_minutes(dt: datetime.datetime) -> int:
    """
    把时间换算成游戏日历上的整数分钟数
    Keyword arguments:
    dt -- 游戏时间或普通 datetime
    Return arguments:
    int -- 游戏日历上的分钟数
    """
    month = dt.month
    day_index = dt.year * YEAR_DAY + _SEASON_DAY_OFFSET[month]
    if _SEASON_MONTH[month] != month:
        return day_index * MINUTES_PER_DAY
    d = dt.day
    if d > SEASON_DAY:
        return (day_index + SEASON_DAY) * MINUTES_PER_DAY
    return (day_index + d - 1) * MINUTES_PER_DAY + dt.hour * 60 + dt.minute


def exact_minute(dt: datetime.datetime) -> int | None:
    """
    整分钟时间返回游戏日历分钟数，含秒或微秒返回 None
    Keyword arguments:
    dt -- 时间
    Return arguments:
    int | None -- 分钟数或 None
    """
    return play_minutes(dt) if dt.second == 0 and dt.microsecond == 0 else None


def exact_delta_minutes(td: datetime.timedelta) -> int | None:
    """
    整分钟时长返回分钟数，含秒或微秒返回 None
    Keyword arguments:
    td -- 时长
    Return arguments:
    int | None -- 分钟数或 None
    """
    if td.microseconds == 0 and td.seconds % 60 == 0:
        return td.days * MINUTES_PER_DAY + td.seconds // 60
    return None


def decode_minutes(m: int) -> tuple[int, int, int, int, int]:
    """
    把游戏日历分钟数拆成 (年, 季月, 日, 时, 分)
    Keyword arguments:
    m -- 游戏日历分钟数
    Return arguments:
    tuple[int, int, int, int, int] -- (year, month, day, hour, minute)
    """
    days, rem = divmod(m, MINUTES_PER_DAY)
    year, day_index = divmod(days, YEAR_DAY)
    season_index, day_index = divmod(day_index, SEASON_DAY)
    hour, minute = divmod(rem, 60)
    return year, SEASON_MONTH_LIST[season_index], day_index + 1, hour, minute


def get_play_time(date: datetime.datetime) -> datetime.timedelta:
    """
    把时间换算成游戏日历上的绝对时长（游戏日序号 + 当日时刻），游戏时间的加减都按它计算
    Keyword arguments:
    date -- 时间（GameTime 或普通 datetime 均可）
    Return arguments:
    datetime.timedelta -- 游戏日历上的绝对时长；
        不在游戏日历上的时间（被时钟跳过的非季月、季月的31日）按下一个季月的1日0时算
    """
    day_index = play_day(date)
    if season_month(date.month) != date.month or date.day > SEASON_DAY:
        return datetime.timedelta(days=day_index)
    return datetime.timedelta(
        days=day_index,
        hours=date.hour,
        minutes=date.minute,
        seconds=date.second,
        microseconds=date.microsecond,
    )


def get_anchor_date(date: datetime.datetime) -> datetime.datetime:
    """
    把游戏日换算成以 CALENDAR_ANCHOR 为基准、按天连续的公历日期，供星期、月相这类按天循环的推算使用
    Keyword arguments:
    date -- 时间
    Return arguments:
    datetime.datetime -- 连续的公历日期（0点）
    """
    return CALENDAR_ANCHOR + datetime.timedelta(
        days=play_day(date) - ANCHOR_DAY
    )


def next_midnight(m: int) -> int:
    """
    下一个 0 点的分钟数
    Keyword arguments:
    m -- 游戏日历上的分钟数
    Return arguments:
    int -- m 之后（不含 m）最近的 0 点
    """
    return (m // MINUTES_PER_DAY + 1) * MINUTES_PER_DAY


def day(m: int) -> int:
    """
    分钟数所在的游戏日序号
    Keyword arguments:
    m -- 游戏日历上的分钟数
    Return arguments:
    int -- 游戏日序号
    """
    return m // MINUTES_PER_DAY


def count_day_for_datetime(
    start_date: datetime.datetime,
    end_date: datetime.datetime,
) -> int:
    """
    计算两个时间之间在游戏日历上经过的天数
    Keyword arguments:
    start_date -- 开始时间
    end_date -- 结束时间
    Return arguments:
    int -- 经过天数，结束早于开始时为负
    """
    m1, m2 = exact_minute(start_date), exact_minute(end_date)
    if m1 is not None and m2 is not None:
        return (m2 - m1) // MINUTES_PER_DAY
    return (get_play_time(end_date) - get_play_time(start_date)).days


def weekday_from_day(day_index: int) -> int:
    """
    由绝对游戏日序号推算连续星期（0~6，0为周一）
    Keyword arguments:
    day_index -- 绝对游戏日序号
    Return arguments:
    int -- 星期 0~6
    """
    return (day_index - ANCHOR_DAY + ANCHOR_WEEKDAY) % 7
