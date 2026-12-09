"""
构建 Rust PyO3 原生扩展或本地开发启动器
======================================
通过 cargo 编译根目录工作区中的 rust/erark_py（默认安装到 Script/Kernel/）
或 erark_launcher 的 erArk-dev 启动器（--dev-launcher，安装到仓库根目录），
未设置 CARGO_TARGET_DIR 时自动指向用户缓存目录，避免在工作树内生成 target/。
"""

import argparse
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
""" 仓库根目录路径 """
MANIFEST = ROOT / "Cargo.toml"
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


def dev_launcher_filename(platform: str) -> str:
    """根据目标平台返回本地开发启动器文件名。"""
    return "erArk-dev.exe" if platform == "win32" else "erArk-dev"


def resolve_cargo_executable(env: dict[str, str]) -> str:
    """解析 cargo 可执行文件绝对路径，并将补充目录前置到 env PATH。"""
    found = shutil.which("cargo", path=env.get("PATH", ""))
    if found:
        return found
    cargo_home = env.get("CARGO_HOME", "").strip()
    cargo_bin = (
        Path(cargo_home).expanduser() if cargo_home else Path.home() / ".cargo"
    ) / "bin"
    found = shutil.which("cargo", path=str(cargo_bin))
    if not found:
        raise FileNotFoundError(f"cargo not found in PATH or {cargo_bin}")
    prev = env.get("PATH", "")
    env["PATH"] = f"{cargo_bin}{os.pathsep}{prev}" if prev else str(cargo_bin)
    return found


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


def build_dev_launcher(
    *,
    release: bool = True,
    locked: bool = False,
    output_dir: Path | None = None,
    platform: str | None = None,
) -> Path:
    """编译 erArk-dev 本地开发启动器并原子安装到目标目录。"""
    plat = sys.platform if platform is None else platform
    target_dir = resolve_target_dir()
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(target_dir)
    cargo_exe = resolve_cargo_executable(env)
    cmd = [
        cargo_exe,
        "build",
        "--manifest-path",
        str(MANIFEST),
        "-p",
        "erark_launcher",
        "--bin",
        "erArk-dev",
    ]
    if release:
        cmd.append("--release")
    if locked:
        cmd.append("--locked")

    with contextlib.ExitStack() as stack:
        logo_png = ROOT / "image" / "logo.png"
        if (
            plat == "win32"
            and not env.get("ERARK_LAUNCHER_ICON_ICO", "").strip()
            and logo_png.is_file()
        ):
            try:
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                from tools.package_release import generate_icon_ico

                ico_dir = Path(
                    stack.enter_context(
                        tempfile.TemporaryDirectory(prefix="erark-dev-icon-")
                    )
                )
                ico_path = generate_icon_ico(
                    logo_png, ico_dir / "erArk-dev.ico"
                )
                env["ERARK_LAUNCHER_ICON_ICO"] = str(ico_path)
            except ImportError:
                print(
                    "[build_rust] Pillow 未安装，跳过 Windows 启动器图标嵌入。",
                    file=sys.stderr,
                )
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)

    profile = "release" if release else "debug"
    bin_name = dev_launcher_filename(plat)
    src_path = target_dir / profile / bin_name
    if not src_path.is_file():
        raise FileNotFoundError(
            f"expected dev launcher artifact not found: {src_path}"
        )

    dest_dir = ROOT if output_dir is None else output_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst_path = dest_dir / bin_name
    tmp_path = dest_dir / f".{bin_name}.tmp.{os.getpid()}"
    try:
        shutil.copy2(src_path, tmp_path)
        if plat != "win32":
            tmp_path.chmod(0o755)
        os.replace(tmp_path, dst_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return dst_path


def main(argv: list[str] | None = None) -> int:
    """解析命令行参数并构建安装原生扩展或本地开发启动器。"""
    parser = argparse.ArgumentParser(
        description="Build and install erArk Rust extension or dev launcher."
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
    parser.add_argument(
        "--dev-launcher",
        action="store_true",
        help="Build and install erArk-dev local developer launcher.",
    )
    args = parser.parse_args(argv)
    if args.dev_launcher:
        installed = build_dev_launcher(
            release=not args.debug, locked=args.locked
        )
        print(f"Installed dev launcher: {installed}")
        return 0
    installed = build_extension(release=not args.debug, locked=args.locked)
    print(f"Installed Rust extension: {installed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
