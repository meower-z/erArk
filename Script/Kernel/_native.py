"""
内核 Rust 原生扩展加载器
=======================
统一加载 Script.Kernel._erark_rust 原生扩展，并在设置环境变量
ERARK_REQUIRE_RUST=1 时强制要求扩展可用；设置 ERARK_DISABLE_RUST=1
（且未设置 ERARK_REQUIRE_RUST=1）时显式禁用原生扩展，供纯 Python 验证与基准测试使用。
"""

import importlib
import os
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from Script.Kernel import _erark_rust

    Mt19937Rng: type[_erark_rust.Mt19937Rng] | None
    VmProgram: type[_erark_rust.VmProgram] | None
    VmEngine: type[_erark_rust.VmEngine] | None

REQUIRE_RUST_ENV = "ERARK_REQUIRE_RUST"
""" 强制要求加载 Rust 原生扩展的环境变量名 """
DISABLE_RUST_ENV = "ERARK_DISABLE_RUST"
""" 显式禁用 Rust 原生扩展、强制走纯 Python 内核路径的环境变量名 """
EXPECTED_ABI_VERSION: tuple[int, int, int] = (0, 27, 0)
""" 当前 Python 内核期望的 Rust 原生扩展 ABI 版本号 """
_EXTENSION_MODULE = "Script.Kernel._erark_rust"
""" 原生扩展模块的完整导入路径 """
_TRUTHY_VALUES = frozenset(("1", "true", "yes", "on"))
""" 视为启用强制模式的环境变量取值集合 """
_LAZY_NATIVE_EXPORTS = frozenset(("Mt19937Rng", "VmProgram", "VmEngine"))
""" 通过模块按需属性访问转发的原生虚拟机与随机源类集合 """


def _require_rust_enabled() -> bool:
    """
    判断环境变量 ERARK_REQUIRE_RUST 是否处于强制开启状态。
    Keyword arguments:
    无
    Return arguments:
    bool -- 强制要求原生扩展时返回 True
    """
    raw = os.environ.get(REQUIRE_RUST_ENV, "").strip().lower()
    return raw in _TRUTHY_VALUES


def _disable_rust_enabled() -> bool:
    """
    判断环境变量 ERARK_DISABLE_RUST 是否处于显式禁用原生扩展状态。
    Keyword arguments:
    无
    Return arguments:
    bool -- 显式禁用原生扩展时返回 True
    """
    raw = os.environ.get(DISABLE_RUST_ENV, "").strip().lower()
    return raw in _TRUTHY_VALUES


def load_native() -> ModuleType | None:
    """
    尝试加载 Rust 原生扩展模块；当 ERARK_DISABLE_RUST=1 且未设置 ERARK_REQUIRE_RUST=1
    时直接返回 None，缺失或 ABI 不匹配时按 ERARK_REQUIRE_RUST 决定抛错或返回 None。
    Keyword arguments:
    无
    Return arguments:
    ModuleType | None -- 加载成功返回模块对象，禁用或未强制且缺失时返回 None
    """
    if _disable_rust_enabled() and not _require_rust_enabled():
        return None
    try:
        mod = importlib.import_module(_EXTENSION_MODULE)
    except ImportError as exc:
        if _require_rust_enabled():
            raise ImportError(
                f"{_EXTENSION_MODULE} is required when {REQUIRE_RUST_ENV}=1; "
                "run `python tools/build_rust.py` to build it"
            ) from exc
        return None
    actual_abi = getattr(mod, "ABI_VERSION", None)
    if actual_abi != EXPECTED_ABI_VERSION:
        if _require_rust_enabled():
            raise ImportError(
                f"{_EXTENSION_MODULE} ABI_VERSION mismatch: expected "
                f"{EXPECTED_ABI_VERSION}, got {actual_abi!r}; "
                "run `python tools/build_rust.py` to rebuild it"
            )
        return None
    return mod


def has_native() -> bool:
    """
    检查 Rust 原生扩展是否可成功加载。
    Keyword arguments:
    无
    Return arguments:
    bool -- 可加载时为 True，否则为 False
    """
    return load_native() is not None


def require_native() -> ModuleType:
    """
    要求并返回已加载的 Rust 原生扩展模块，不可用时抛出 ImportError。
    Keyword arguments:
    无
    Return arguments:
    ModuleType -- 已加载的原生扩展模块
    """
    mod = load_native()
    if mod is None:
        raise ImportError(
            f"{_EXTENSION_MODULE} is not built; "
            "run `python tools/build_rust.py` to build it"
        )
    return mod


def __getattr__(name: str) -> Any:
    """按需导出原生虚拟机与 MT19937 随机类，原生不可用时返回 None。"""
    if name in _LAZY_NATIVE_EXPORTS:
        mod = load_native()
        if mod is None:
            return None
        return getattr(mod, name, None)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
