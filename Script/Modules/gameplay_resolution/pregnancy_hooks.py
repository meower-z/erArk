"""
新生儿取名回调槽（pregnancy_hooks）
===================================
本模块维护单个新生儿取名回调槽，并提供 NameValidator 与 NameInput 类型别名。
on_name_input 供前端登记处理函数。has_handler 查询当前是否已登记处理函数。
取名处理函数负责询问名称并反复重问，直到 validate(name) 返回 None。
ask_name 在未登记时抛出 RuntimeError，在返回名未通过 validate 时抛出 ValueError。
本模块仅导入标准库 collections.abc.Callable，不导入界面或 Tk 模块。
"""

from collections.abc import Callable

type NameValidator = Callable[[str], str | None]
""" 新生儿名称校验函数类型，接收 str 名称，通过时返回 None，未通过时返回 str 提示文本。 """
type NameInput = Callable[[str, NameValidator], str]
""" 新生儿取名处理函数类型，接收询问文本与 NameValidator 校验函数，返回通过校验的名称。 """


_name_input: NameInput | None = None
""" 当前生效的新生儿取名回调槽位，未登记时为 None。 """


def on_name_input(fn: NameInput) -> NameInput:
    """
    登记新生儿取名处理函数并覆盖已有登记，可作为装饰器使用。
    Keyword arguments:
    fn -- NameInput，要登记的新生儿取名处理函数
    Return arguments:
    NameInput -- 原样返回传入的 fn
    """
    global _name_input
    _name_input = fn
    return fn


def ask_name(ask_text: str, validate: NameValidator) -> str:
    """
    调用已登记的新生儿取名处理函数一次，并对返回的名称执行一次校验。
    未登记处理函数时抛出 RuntimeError。
    处理函数负责向玩家询问并重问，直到 validate(name) 返回 None。
    返回的名称经 validate 校验不为 None 时，立即抛出 ValueError。
    Keyword arguments:
    ask_text -- str，传给取名处理函数的询问文本
    validate -- NameValidator，校验新生儿名称的函数，通过时返回 None
    Return arguments:
    str -- 通过 validate 校验的新生儿名称
    """
    if _name_input is None:
        raise RuntimeError(f"no name input handler for {ask_text!r}")
    name = _name_input(ask_text, validate)
    if (error := validate(name)) is not None:
        raise ValueError(f"name handler returned {name!r}: {error!r}")
    return name


def has_handler() -> bool:
    """
    返回当前是否已登记新生儿取名处理函数。
    Return arguments:
    bool -- 已登记处理函数时返回 True，否则返回 False
    """
    return _name_input is not None
