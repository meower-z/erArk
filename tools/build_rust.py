"""
构建 Rust PyO3 原生扩展并将产物安装到 Script/Kernel/
==================================================
通过 cargo 编译 rust/erark_py（默认 release 模式，支持 --debug 与 --locked），
未设置 CARGO_TARGET_DIR 时自动指向系统临时目录，避免在工作树内生成 target/。
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
""" 仓库根目录路径 """
MANIFEST = ROOT / "rust" / "Cargo.toml"
""" Rust 工作区清单路径 """
DEST_DIR = ROOT / "Script" / "Kernel"
""" 编译产物安装目录 """


def resolve_target_dir() -> Path:
    """
    确定 Cargo 构建输出目录，优先使用解析后的 CARGO_TARGET_DIR，
    缺省使用当前用户私有的缓存目录。
    Keyword arguments:
    无
    Return arguments:
    Path -- Cargo 目标目录绝对路径
    """
    configured = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(
            os.environ.get("LOCALAPPDATA", "") or (Path.home() / ".cache")
        )
        target = base / "erark" / "cargo-target"
        target.mkdir(parents=True, exist_ok=True)
        return target.resolve()
    target = Path.home() / ".cache" / "erark" / "cargo-target"
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    return target.resolve()


def artifact_names(platform: str) -> tuple[str, str]:
    """
    根据目标平台返回 Cargo 输出文件名与 Python 扩展安装文件名。
    Keyword arguments:
    platform -- sys.platform 标识字符串
    Return arguments:
    tuple[str, str] -- (源动态库文件名, 目标扩展文件名)
    """
    if platform == "win32":
        return ("_erark_rust.dll", "_erark_rust.pyd")
    if platform == "darwin":
        return ("lib_erark_rust.dylib", "_erark_rust.abi3.so")
    return ("lib_erark_rust.so", "_erark_rust.abi3.so")


def build_extension(*, release: bool = True, locked: bool = False) -> Path:
    """
    调用 cargo 编译 erark_py 并将动态库原子复制到 Script/Kernel/。
    Keyword arguments:
    release -- 为真时以 --release 模式编译
    locked -- 为真时传 --locked 锁定 Cargo.lock
    Return arguments:
    Path -- 安装后的原生扩展文件路径
    """
    target_dir = resolve_target_dir()
    subcmd = "rustc" if sys.platform == "darwin" else "build"
    cmd = [
        "cargo",
        subcmd,
        "--manifest-path",
        str(MANIFEST),
        "-p",
        "erark_py",
    ]
    if release:
        cmd.append("--release")
    if locked:
        cmd.append("--locked")
    if sys.platform == "darwin":
        cmd.extend(
            [
                "--",
                "-C",
                "link-arg=-undefined",
                "-C",
                "link-arg=dynamic_lookup",
            ]
        )

    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(target_dir)
    env.setdefault("PYO3_PYTHON", sys.executable)
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)

    profile = "release" if release else "debug"
    src_name, dst_name = artifact_names(sys.platform)
    src_path = target_dir / profile / src_name
    if not src_path.is_file():
        raise FileNotFoundError(
            f"expected Rust extension artifact not found: {src_path}"
        )

    DEST_DIR.mkdir(parents=True, exist_ok=True)
    dst_path = DEST_DIR / dst_name
    tmp_path = DEST_DIR / f".{dst_name}.tmp.{os.getpid()}"
    try:
        shutil.copy2(src_path, tmp_path)
        os.replace(tmp_path, dst_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return dst_path


def main(argv: list[str] | None = None) -> int:
    """
    解析命令行参数并构建安装 erark_py 原生扩展。
    Keyword arguments:
    argv -- 可选命令行参数列表
    Return arguments:
    int -- 进程退出码
    """
    parser = argparse.ArgumentParser(
        description="Build and install erArk Rust PyO3 native extension."
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Build with cargo debug profile instead of --release.",
    )
    parser.add_argument(
        "--locked",
        action="store_true",
        help="Pass --locked to cargo build.",
    )
    args = parser.parse_args(argv)
    installed = build_extension(release=not args.debug, locked=args.locked)
    print(f"Installed Rust extension: {installed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
