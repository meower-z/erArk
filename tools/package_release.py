"""
便携版发布包组装脚本
====================
将轻量级 Rust 启动器、便携 Python 3.12 运行时、预编译 Rust 扩展与游戏资源
组装为 Full / Lite / Images 发布目录及确定性 ZIP 压缩包。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent

FULL_FILES: tuple[str, ...] = (
    "game.py",
    "auto_build_config.py",
    "config.ini",
    "LICENSE",
    "README.md",
    "update.log",
    "todo list.txt",
    "package.json",
)
FULL_DIRS: tuple[str, ...] = (
    "Script",
    "plugins",
    "profiling",
    "data",
    "image",
    "static",
    "mod",
    "example",
)
EXCLUDED_TOP_LEVEL: frozenset[str] = frozenset(
    ("image_inactive", ".git", "tests", "rust", "target", "save")
)
LITE_REMOVE_IMAGE_DIRS: tuple[str, ...] = ("场景", "断面图", "立绘")
LITE_REMOVE_IMAGE_FILES: tuple[str, ...] = ("package.json",)
LITE_KEEP_IMAGE_FILES: tuple[str, ...] = ("场景/宿舍_白天.png",)
IGNORE_DIR_NAMES: frozenset[str] = frozenset(
    (
        "__pycache__",
        "target",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "data_from_game",
        "原图",
        "模型测试用",
        "美术风格参考图",
        "全场景",
        "图标素材",
    )
)
IGNORE_FILE_NAMES: frozenset[str] = frozenset(
    (
        "mod_config.json",
        "settings.json",
        "plugins.json",
        "config.local.ini",
        "error.log",
        "static_check_error.log",
        "static_check_seen.json",
        "launcher_error.log",
    )
)
IGNORE_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo")

_ZIP_TIME = (2024, 1, 1, 0, 0, 0)
_ICON_SIZES = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]


@dataclass(frozen=True, slots=True)
class BundleManifest:
    """便携发布包文件白名单与裁剪规则。"""

    full_files: tuple[str, ...] = FULL_FILES
    full_dirs: tuple[str, ...] = FULL_DIRS
    excluded_top_level: frozenset[str] = EXCLUDED_TOP_LEVEL
    lite_remove_image_dirs: tuple[str, ...] = LITE_REMOVE_IMAGE_DIRS
    lite_remove_image_files: tuple[str, ...] = LITE_REMOVE_IMAGE_FILES
    lite_keep_image_files: tuple[str, ...] = LITE_KEEP_IMAGE_FILES
    ignore_dir_names: frozenset[str] = IGNORE_DIR_NAMES
    ignore_file_names: frozenset[str] = IGNORE_FILE_NAMES
    ignore_suffixes: tuple[str, ...] = IGNORE_SUFFIXES


@dataclass(frozen=True, slots=True)
class BundleSpec:
    """便携发布包构建输入规格。"""

    repo_root: Path
    launcher_bin: Path
    runtime_root: Path
    output_dir: Path
    platform: str
    game_version: str
    image_version: str


@dataclass(frozen=True, slots=True)
class PackagedArtifacts:
    """组装产出的发布目录与可选 ZIP 路径。"""

    full_dir: Path
    lite_dir: Path
    images_dir: Path
    full_zip: Path | None
    lite_zip: Path | None
    images_zip: Path | None


def read_versions(repo_root: Path) -> tuple[str, str]:
    """读取 package.json 与 image/package.json 中的本体与图片版本号。"""
    game_v = str(
        json.loads((repo_root / "package.json").read_text("utf-8")).get(
            "version", ""
        )
    ).strip()
    img_v = str(
        json.loads(
            (repo_root / "image" / "package.json").read_text("utf-8")
        ).get("version", "")
    ).strip()
    if not game_v or not img_v:
        raise ValueError("package.json or image/package.json missing version")
    return (game_v, img_v)


def launcher_filename(platform: str) -> str:
    """按目标平台返回启动器文件名。"""
    return "erArk.exe" if platform == "win32" else "erArk"


def native_extension_filename(platform: str) -> str:
    """按目标平台返回 Rust PyO3 扩展文件名。"""
    return "_erark_rust.pyd" if platform == "win32" else "_erark_rust.abi3.so"


def validate_runtime_layout(runtime_root: Path, platform: str) -> Path:
    """校验便携 Python 运行时目录完整，并拒绝任何 ._pth 嵌入式布局。"""
    resolved = runtime_root.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"runtime directory not found: {resolved}")
    for current, _, files in os.walk(resolved):
        for name in files:
            if name.endswith("._pth"):
                raise ValueError(
                    f"embeddable ._pth forbidden: {Path(current) / name}"
                )
    if platform == "win32":
        req = ("python.exe", "pythonw.exe", "python3.dll", "python312.dll")
        miss = [n for n in req if not (resolved / n).is_file()]
        if not (resolved / "Lib").is_dir():
            miss.append("Lib/")
        if miss:
            raise FileNotFoundError(
                f"incomplete Windows runtime {resolved}, missing: {miss}"
            )
    elif not any(
        (resolved / rel).is_file() for rel in ("bin/python3", "python3")
    ):
        raise FileNotFoundError(f"incomplete Unix runtime: {resolved}")
    return resolved


def validate_native_extension(repo_root: Path, platform: str) -> Path:
    """校验 Script/Kernel/ 下预编译 Rust 扩展存在。"""
    ext = repo_root / "Script" / "Kernel" / native_extension_filename(platform)
    if not ext.is_file():
        raise FileNotFoundError(f"Rust native extension not found: {ext}")
    return ext


def _game_tree_ignore(dirpath: str, names: list[str]) -> set[str]:
    base = Path(dirpath)
    return {
        n
        for n in names
        if n in IGNORE_FILE_NAMES
        or n.endswith(IGNORE_SUFFIXES)
        or (n in IGNORE_DIR_NAMES and (base / n).is_dir())
    }


def _clean_dir(path: Path) -> None:
    if path.exists() or path.is_symlink():
        shutil.rmtree(path)


def stage_full_bundle(spec: BundleSpec, stage_dir: Path) -> Path:
    """按严格白名单组装 Full 发布目录。"""
    if not spec.launcher_bin.is_file():
        raise FileNotFoundError(f"launcher missing: {spec.launcher_bin}")
    runtime_src = validate_runtime_layout(spec.runtime_root, spec.platform)
    validate_native_extension(spec.repo_root, spec.platform)

    _clean_dir(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)
    launcher_dst = stage_dir / launcher_filename(spec.platform)
    shutil.copy2(spec.launcher_bin, launcher_dst)
    if spec.platform != "win32":
        launcher_dst.chmod(0o755)

    runtime_dst = stage_dir / "runtime" / "python"
    runtime_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(runtime_src, runtime_dst, symlinks=spec.platform != "win32")

    for rel_file in FULL_FILES:
        src = spec.repo_root / rel_file
        if not src.is_file():
            raise FileNotFoundError(f"required release file missing: {src}")
        shutil.copy2(src, stage_dir / rel_file)

    for rel_dir in FULL_DIRS:
        if rel_dir in EXCLUDED_TOP_LEVEL:
            raise ValueError(f"excluded top-level dir in FULL_DIRS: {rel_dir}")
        src = spec.repo_root / rel_dir
        if not src.is_dir():
            raise FileNotFoundError(f"required release dir missing: {src}")
        shutil.copytree(src, stage_dir / rel_dir, ignore=_game_tree_ignore)

    for forbidden in EXCLUDED_TOP_LEVEL:
        if (stage_dir / forbidden).exists():
            raise RuntimeError(f"forbidden path staged: {forbidden}")
    return stage_dir


def stage_lite_bundle(full_dir: Path, lite_dir: Path) -> Path:
    """克隆 Full 目录并裁剪大图片，保留基础场景图片生成 Lite 目录。"""
    _clean_dir(lite_dir)
    shutil.copytree(full_dir, lite_dir, symlinks=True)
    lite_img = lite_dir / "image"
    full_img = full_dir / "image"
    for rel_dir in LITE_REMOVE_IMAGE_DIRS:
        _clean_dir(lite_img / rel_dir)
    for rel_file in LITE_REMOVE_IMAGE_FILES:
        target = lite_img / rel_file
        if target.is_file():
            target.unlink()
    for rel_keep in LITE_KEEP_IMAGE_FILES:
        src = full_img / rel_keep
        if not src.is_file():
            raise FileNotFoundError(f"Lite required keep image missing: {src}")
        dst = lite_img / rel_keep
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return lite_dir


def stage_images_bundle(full_dir: Path, images_dir: Path) -> Path:
    """提取 Full 目录下的完整 image/ 目录作为独立图片资源包。"""
    _clean_dir(images_dir)
    src_img = full_dir / "image"
    if not src_img.is_dir():
        raise FileNotFoundError(f"Full image directory missing: {src_img}")
    images_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_img, images_dir / "image", symlinks=True)
    return images_dir


def write_zip_archive(source_dir: Path, archive_path: Path) -> Path:
    """将源目录以确定性路径顺序和 Unix 权限位写入 ZIP 压缩包。"""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = archive_path.with_suffix(f"{archive_path.suffix}.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for current, dirs, files in os.walk(source_dir, followlinks=False):
                dirs.sort()
                files.sort()
                cur = Path(current)
                sym_dirs = [d for d in dirs if (cur / d).is_symlink()]
                for sym_dir in sym_dirs:
                    dirs.remove(sym_dir)
                for name in sorted((*files, *sym_dirs)):
                    full = cur / name
                    arc = full.relative_to(source_dir).as_posix()
                    info = zipfile.ZipInfo(arc, date_time=_ZIP_TIME)
                    info.create_system = 3
                    if full.is_symlink():
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                        zf.writestr(info, os.readlink(full), zipfile.ZIP_STORED)
                    else:
                        mode = stat.S_IMODE(full.lstat().st_mode)
                        info.external_attr = (stat.S_IFREG | mode) << 16
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with full.open("rb") as src, zf.open(info, "w") as dst:
                            shutil.copyfileobj(src, dst)
        os.replace(tmp, archive_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return archive_path


def generate_icon_ico(png_path: Path, ico_path: Path) -> Path:
    """按需导入 Pillow 将源 PNG 转换为多分辨率 Windows .ico 文件。"""
    from PIL import Image

    if not png_path.is_file():
        raise FileNotFoundError(f"icon source PNG not found: {png_path}")
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(png_path) as img:
        img.convert("RGBA").save(ico_path, format="ICO", sizes=_ICON_SIZES)
    return ico_path


def package_release(
    spec: BundleSpec,
    *,
    stage_root: Path | None = None,
    write_zips: bool = True,
    verify: bool = False,
) -> PackagedArtifacts:
    """组装 Full / Lite / Images 目录，按需运行校验并生成 ZIP 归档。"""
    base = stage_root if stage_root is not None else spec.output_dir / "_stage"
    full_dir = stage_full_bundle(spec, base / "erArk")
    lite_dir = stage_lite_bundle(full_dir, base / "erArk_Lite")
    images_dir = stage_images_bundle(full_dir, base / "erArk_Images")
    if verify:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.verify_portable_bundle import verify_bundle, verify_layout

        verify_bundle(full_dir)
        verify_layout(lite_dir, platform=spec.platform)
    full_zip = lite_zip = images_zip = None
    if write_zips:
        spec.output_dir.mkdir(parents=True, exist_ok=True)
        full_zip = write_zip_archive(
            full_dir, spec.output_dir / f"erArk_{spec.game_version}.zip"
        )
        lite_zip = write_zip_archive(
            lite_dir, spec.output_dir / f"erArk_Lite_{spec.game_version}.zip"
        )
        images_zip = write_zip_archive(
            images_dir,
            spec.output_dir / f"erArk_Images_{spec.image_version}.zip",
        )
    return PackagedArtifacts(
        full_dir, lite_dir, images_dir, full_zip, lite_zip, images_zip
    )


def main(argv: list[str] | None = None) -> int:
    """解析命令行参数，生成图标或组装便携发布包。"""
    p = argparse.ArgumentParser(description="Assemble erArk portable bundles.")
    p.add_argument("--runtime-dir", type=Path)
    p.add_argument("--launcher-bin", type=Path)
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--stage-dir", type=Path, default=None)
    p.add_argument("--platform", default=sys.platform)
    p.add_argument("--skip-zips", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--make-icon", type=Path, default=None)
    args = p.parse_args(argv)
    if args.make_icon is not None:
        ico = generate_icon_ico(ROOT / "image" / "logo.png", args.make_icon)
        print(f"Generated icon: {ico}")
        if args.runtime_dir is None and args.launcher_bin is None:
            return 0
    if not args.runtime_dir or not args.launcher_bin or not args.output_dir:
        p.error("--runtime-dir, --launcher-bin, --output-dir are required")
    game_v, img_v = read_versions(ROOT)
    spec = BundleSpec(
        ROOT,
        args.launcher_bin,
        args.runtime_dir,
        args.output_dir,
        args.platform,
        game_v,
        img_v,
    )
    out = package_release(
        spec,
        stage_root=args.stage_dir,
        write_zips=not args.skip_zips,
        verify=args.verify,
    )
    print(f"Full: {out.full_zip or out.full_dir}")
    print(f"Lite: {out.lite_zip or out.lite_dir}")
    print(f"Images: {out.images_zip or out.images_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
