"""
独立游戏后端子进程入口模块，经 `python -m Script.Core.backend_process` 启动。
负责读取标准输入启动信封、注册父进程退出信号、完成游戏数据与子系统初始化，
并通过回环 TCP IPC 端口向轻量化 Tk 前端提供会话服务。
"""

import atexit
import importlib
import logging
import os
import random
import signal
import sys

from Script.Protocol import (
    LOOPBACK_HOST,
    IpcBackendPort,
    SessionCancelled,
)
from Script.Protocol.ipc_process import (
    announce_ready,
    install_parent_death_signal,
    read_startup_envelope,
)

ACCEPT_TIMEOUT_SECONDS: float = 30.0
"""后端绑定回环端口并发出就绪通告后，等待前端完成握手的最长秒数。"""


def _parse_seed() -> int | None:
    raw = os.environ.get("ERARK_SEED", "").strip()
    return int(raw) if raw else None


def _seed_base_rng(seed: int) -> None:
    import numpy

    random.seed(seed)
    numpy.random.seed(seed)


def _enable_backend_perf_monitor() -> None:
    from Script.Core import perf_hook

    perf_hook.set_output_tag("backend")
    perf_hook.enabled = True
    try:
        from profiling import ui_perf_patch

        ui_perf_patch.apply_flow_draw_patches()
    except Exception as exc:
        print(f"警告：性能监控排版补丁加载失败: {exc}")
    real_mark = perf_hook.mark

    def _mark_and_flush(key: str) -> None:
        real_mark(key)
        if key == "flow.enqueue_done":
            perf_hook.flush_screen_report()
            perf_hook.clear_mark("flow.screen_first_msg")

    perf_hook.mark = _mark_and_flush
    atexit.register(perf_hook.flush_screen_report)
    print(
        f"后端性能监控已开启，每屏排版耗时将写入 {perf_hook.get_output_path()}"
    )


def _init_backend(seed: int | None) -> None:
    importlib.import_module("auto_build_config")
    from Script.Config import normal_config

    normal_config.init_normal_config()
    importlib.import_module("Script.Core.get_text")
    from Script.Config import character_config, game_config

    game_config.init()
    from Script.Core.mod_manager import init_mod_system

    print("正在加载Mod...")
    if init_mod_system():
        print("Mod加载完成")
    else:
        print("部分Mod加载失败，请检查mod文件夹")
    character_config.init_character_tem_data()
    from Script.Config import map_config

    map_config.init_map_data()
    for mod_name in (
        "Script.Modules.tk_ui.start_flow",
        "Script.Settle.all_effects",
        "Script.StateMachine",
        "Script.System.Medical_System",
        "Script.UI.Flow",
    ):
        importlib.import_module(mod_name)
    from Script.Modules.save_load import kernel_state

    kernel_state.reset_clock(kernel_state.first_clock())
    if getattr(normal_config.config_normal, "perf_monitor", 0):
        _enable_backend_perf_monitor()
    if seed is not None:
        from Script.Modules.tk_ui import player_pick

        player_pick.ui_random.seed(seed)


def main() -> int:
    """运行后端子进程主流程，正常结束或会话取消返回 0，父进程已退出返回 1，未捕获异常照常抛出。"""
    envelope = read_startup_envelope()
    if not install_parent_death_signal(envelope.parent_pid):
        return 1
    if os.name == "posix":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    logging.basicConfig(
        format="等级：%(levelname)s，函数名：%(funcName)s，信息为：%(message)s",
        level=logging.WARNING,
    )
    seed = _parse_seed()
    if seed is not None:
        _seed_base_rng(seed)
    _init_backend(seed)
    from Script.Core import game_init
    from Script.Core.frontend_bootstrap import build_frontend_bootstrap
    from Script.Modules.tk_ui import start_flow

    bootstrap = build_frontend_bootstrap()
    try:
        with IpcBackendPort(
            envelope.auth_token, bootstrap, host=LOOPBACK_HOST, port=0
        ) as port:
            announce_ready(envelope, port.host, port.port)
            init_config = port.accept(timeout=ACCEPT_TIMEOUT_SECONDS)
            game_init.run_blocking(start_flow.start_frame, port, init_config)
    except SessionCancelled:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
