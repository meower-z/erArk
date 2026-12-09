"""
便携发布包组装与外部插件投递的快速单元测试
==========================================
在临时合成仓库夹具上验证运行时布局校验、Full / Lite / Images 组装裁剪、
Lite + Images == Full 文件集守恒、敏感与临时文件过滤以及外部纯 Python 插件发现与生命周期加载。
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import stat
import sys
import tempfile
import zipfile

import plugins
from Script.Kernel import core
from Script.Modules.plugins import manifest
from Script.Modules.plugins.catalog import register_discovered_plugins
from Script.Modules.plugins.registry import PluginRegistry, PluginSelection
from tests.fast.base import FastTestCase
from tools import package_release, verify_portable_bundle


def _write_file(path: Path, content: str | bytes = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _rel_files(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }


def _make_runtime(root: Path, platform: str) -> Path:
    if platform == "win32":
        for name in (
            "python.exe",
            "pythonw.exe",
            "python3.dll",
            "python312.dll",
        ):
            _write_file(root / name, b"bin")
        _write_file(root / "Lib" / "site-packages" / "demo.pth", "extra\n")
        _write_file(root / "tcl" / "tcl8.6" / "init.tcl", "")
    else:
        py = _write_file(root / "bin" / "python3", "#!/bin/sh\n")
        py.chmod(0o755)
        _write_file(root / "lib" / "python3.12" / "os.py", "")
    return root


def _make_synthetic_repo(root: Path, platform: str) -> Path:
    for rel_file in package_release.FULL_FILES:
        if rel_file == "package.json":
            _write_file(root / rel_file, json.dumps({"version": "2026.9.28"}))
        else:
            _write_file(root / rel_file, f"content:{rel_file}\n")

    for rel_dir in package_release.FULL_DIRS:
        (root / rel_dir).mkdir(parents=True, exist_ok=True)

    ext_name = package_release.native_extension_filename(platform)
    _write_file(root / "Script" / "Kernel" / ext_name, b"native")
    _write_file(root / "Script" / "Kernel" / "__init__.py", "")
    _write_file(root / "Script" / "__pycache__" / "mod.cpython-312.pyc", b"p")
    _write_file(root / "Script" / "stale.pyc", b"p")
    _write_file(root / "Script" / "error.log", "err")
    _write_file(root / "Script" / "launcher_error.log", "err")
    _write_file(root / "plugins" / "__init__.py", "")
    _write_file(root / "plugins" / "demo" / "target" / "build.out", b"t")
    _write_file(root / "profiling" / "p.py", "")
    _write_file(root / "data" / "base.json", "{}")
    _write_file(root / "data" / "target" / "default" / "target.csv", "id\n")
    _write_file(root / "data" / "settings.json", "{}")
    _write_file(root / "data" / "plugins.json", "{}")
    _write_file(root / "static" / "app.css", "")
    _write_file(root / "mod" / "sample.py", "")
    _write_file(root / "mod" / "mod_config.json", "{}")
    _write_file(root / "example" / "demo.txt", "ok")

    _write_file(
        root / "image" / "package.json",
        json.dumps({"version": "2026.7.31"}),
    )
    _write_file(root / "image" / "logo.png", b"png")
    _write_file(root / "image" / "状态条" / "hp.png", b"png")
    _write_file(root / "image" / "场景" / "宿舍_白天.png", b"keep")
    _write_file(root / "image" / "场景" / "大厅.png", b"trim")
    _write_file(root / "image" / "断面图" / "sec.png", b"trim")
    _write_file(root / "image" / "立绘" / "char.png", b"trim")
    _write_file(root / "image" / "原图" / "source.psd", b"ignored")

    _write_file(root / "image_inactive" / "unused.png", b"no")
    _write_file(root / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write_file(root / "tests" / "test_x.py", "")
    _write_file(root / "rust" / "lib.rs", "")
    _write_file(root / "target" / "release" / "bin", b"no")
    _write_file(root / "save" / "0", b"save")
    _write_file(root / "erArk-dev", b"ELF-dev")
    _write_file(root / "erArk-dev.exe", b"MZ-dev")
    return root


class PortableReleaseTest(FastTestCase):
    """验证便携发布包运行时校验、目录组装、ZIP 归档与外部插件发现加载"""

    def test_validate_runtime_layout_accepts_valid_and_rejects_broken(
        self,
    ) -> None:
        """合法 Windows/Unix 运行时通过校验，缺 DLL/目录或含 ._pth 时报错"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            win_rt = _make_runtime(base / "win_ok", "win32")
            self.assertEqual(
                package_release.validate_runtime_layout(win_rt, "win32"),
                win_rt.resolve(),
            )

            win_pth = _make_runtime(base / "win_pth", "win32")
            _write_file(win_pth / "python312._pth", "python312.zip\n.\n")
            with self.assertRaises(ValueError):
                package_release.validate_runtime_layout(win_pth, "win32")

            win_missing = _make_runtime(base / "win_missing", "win32")
            (win_missing / "python312.dll").unlink()
            with self.assertRaises(FileNotFoundError):
                package_release.validate_runtime_layout(win_missing, "win32")

            unix_rt = _make_runtime(base / "unix_ok", "linux")
            self.assertEqual(
                package_release.validate_runtime_layout(unix_rt, "linux"),
                unix_rt.resolve(),
            )

            unix_pth = _make_runtime(base / "unix_pth", "linux")
            _write_file(unix_pth / "lib" / "python312._pth", ".\n")
            with self.assertRaises(ValueError):
                package_release.validate_runtime_layout(unix_pth, "linux")

            empty_unix = base / "unix_empty"
            empty_unix.mkdir()
            with self.assertRaises(FileNotFoundError):
                package_release.validate_runtime_layout(empty_unix, "linux")

    def test_stage_bundles_and_zip_union_and_exclusions(self) -> None:
        """Full/Lite/Images 组装遵守过滤规则且 Lite + Images 文件集精确等于 Full"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_synthetic_repo(base / "repo", "win32")
            runtime = _make_runtime(base / "runtime", "win32")
            launcher = _write_file(base / "bin" / "erArk.exe", b"MZ-launcher")
            output = base / "dist"
            stage = base / "stage"

            game_ver, img_ver = package_release.read_versions(repo)
            self.assertEqual((game_ver, img_ver), ("2026.9.28", "2026.7.31"))

            spec = package_release.BundleSpec(
                repo_root=repo,
                launcher_bin=launcher,
                runtime_root=runtime,
                output_dir=output,
                platform="win32",
                game_version=game_ver,
                image_version=img_ver,
            )
            artifacts = package_release.package_release(
                spec, stage_root=stage, write_zips=True, verify=False
            )

            full_files = _rel_files(artifacts.full_dir)
            lite_files = _rel_files(artifacts.lite_dir)
            images_files = _rel_files(artifacts.images_dir)

            self.assertIn("erArk.exe", full_files)
            self.assertIn("runtime/python/pythonw.exe", full_files)
            self.assertIn("Script/Kernel/_erark_rust.pyd", full_files)
            self.assertIn("data/target/default/target.csv", full_files)
            self.assertIn("image/场景/宿舍_白天.png", full_files)
            self.assertIn("image/场景/大厅.png", full_files)
            self.assertIn("image/断面图/sec.png", full_files)
            self.assertIn("image/立绘/char.png", full_files)

            for forbidden in (
                "image_inactive/unused.png",
                ".git/HEAD",
                "tests/test_x.py",
                "rust/lib.rs",
                "target/release/bin",
                "save/0",
                "Script/__pycache__/mod.cpython-312.pyc",
                "Script/stale.pyc",
                "Script/error.log",
                "Script/launcher_error.log",
                "plugins/demo/target/build.out",
                "data/settings.json",
                "data/plugins.json",
                "mod/mod_config.json",
                "image/原图/source.psd",
                "erArk-dev",
                "erArk-dev.exe",
            ):
                self.assertNotIn(forbidden, full_files)

            for dev_bin in ("erArk-dev", "erArk-dev.exe"):
                self.assertNotIn(dev_bin, lite_files)
                self.assertNotIn(dev_bin, images_files)

            self.assertIn("image/场景/宿舍_白天.png", lite_files)
            self.assertIn("image/logo.png", lite_files)
            self.assertIn("image/状态条/hp.png", lite_files)
            self.assertNotIn("image/场景/大厅.png", lite_files)
            self.assertNotIn("image/断面图/sec.png", lite_files)
            self.assertNotIn("image/立绘/char.png", lite_files)
            self.assertNotIn("image/package.json", lite_files)

            self.assertEqual(lite_files | images_files, full_files)

            self.assertIsNotNone(artifacts.full_zip)
            self.assertIsNotNone(artifacts.lite_zip)
            self.assertIsNotNone(artifacts.images_zip)
            assert artifacts.full_zip is not None
            assert artifacts.lite_zip is not None
            assert artifacts.images_zip is not None
            self.assertEqual(artifacts.full_zip.name, "erArk_2026.9.28.zip")
            self.assertEqual(
                artifacts.lite_zip.name, "erArk_Lite_2026.9.28.zip"
            )
            self.assertEqual(
                artifacts.images_zip.name, "erArk_Images_2026.7.31.zip"
            )

            with zipfile.ZipFile(artifacts.full_zip) as zf_full:
                full_zip_names = set(zf_full.namelist())
            with zipfile.ZipFile(artifacts.lite_zip) as zf_lite:
                lite_zip_names = set(zf_lite.namelist())
            with zipfile.ZipFile(artifacts.images_zip) as zf_img:
                img_zip_names = set(zf_img.namelist())

            self.assertEqual(full_zip_names, full_files)
            self.assertEqual(lite_zip_names, lite_files)
            self.assertEqual(img_zip_names, images_files)
            self.assertEqual(lite_zip_names | img_zip_names, full_zip_names)

            unix_repo = _make_synthetic_repo(base / "u_repo", "linux")
            unix_rt = _make_runtime(base / "u_rt", "linux")
            unix_bin = _write_file(base / "u_bin" / "erArk", b"ELF")
            unix_spec = package_release.BundleSpec(
                repo_root=unix_repo,
                launcher_bin=unix_bin,
                runtime_root=unix_rt,
                output_dir=base / "u_dist",
                platform="linux",
                game_version="2026.9.28",
                image_version="2026.7.31",
            )
            unix_full = package_release.stage_full_bundle(
                unix_spec, base / "u_stage" / "erArk"
            )
            mode = stat.S_IMODE((unix_full / "erArk").stat().st_mode)
            self.assertTrue(bool(mode & stat.S_IXUSR))

            sym_stage = base / "sym_stage"
            sym_stage.symlink_to(unix_full)
            package_release.stage_full_bundle(unix_spec, sym_stage)
            self.assertFalse(sym_stage.is_symlink())
            self.assertTrue((sym_stage / "erArk").is_file())

    def test_verify_layout_rejects_dev_launcher_binaries(self) -> None:
        """发布包布局校验应拒绝包含 erArk-dev 或 erArk-dev.exe 的目录"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_synthetic_repo(base / "repo", "win32")
            runtime = _make_runtime(base / "runtime", "win32")
            launcher = _write_file(base / "bin" / "erArk.exe", b"MZ-launcher")
            spec = package_release.BundleSpec(
                repo_root=repo,
                launcher_bin=launcher,
                runtime_root=runtime,
                output_dir=base / "dist",
                platform="win32",
                game_version="2026.9.28",
                image_version="2026.7.31",
            )
            full_dir = package_release.stage_full_bundle(
                spec, base / "stage" / "erArk"
            )
            self.assertEqual(
                verify_portable_bundle.verify_layout(
                    full_dir, platform="win32"
                ),
                full_dir.resolve() / "erArk.exe",
            )

            for dev_bin in ("erArk-dev", "erArk-dev.exe"):
                planted = _write_file(full_dir / dev_bin, b"dev")
                try:
                    with self.assertRaisesRegex(RuntimeError, dev_bin):
                        verify_portable_bundle.verify_layout(
                            full_dir, platform="win32"
                        )
                finally:
                    planted.unlink()

    def test_drop_in_external_python_plugin_discovery_and_lifecycle(
        self,
    ) -> None:
        """向组装后的 plugins/ 目录放入外部纯 Python 插件可被发现、解析并触发加载卸载钩子"""
        pkg_name = "_erark_staged_fast_probe"
        mod_full = f"plugins.{pkg_name}.plugin"
        pkg_full = f"plugins.{pkg_name}"
        prev_loaded = tuple(
            sys.modules[name]
            for name in core.loaded_plugins()
            if name in sys.modules
        )
        orig_plugin_path = list(plugins.__path__)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_synthetic_repo(base / "repo", "linux")
            runtime = _make_runtime(base / "runtime", "linux")
            launcher = _write_file(base / "bin" / "erArk", b"ELF")
            spec = package_release.BundleSpec(
                repo_root=repo,
                launcher_bin=launcher,
                runtime_root=runtime,
                output_dir=base / "dist",
                platform="linux",
                game_version="2026.9.28",
                image_version="2026.7.31",
            )
            full_dir = package_release.stage_full_bundle(
                spec, base / "stage" / "erArk"
            )
            staged_plugins = full_dir / "plugins"
            drop_dir = staged_plugins / pkg_name
            _write_file(
                drop_dir / "plugin.toml",
                (
                    'id = "erark_staged_fast_probe"\n'
                    'version = "0.1.0"\n'
                    'display_name = "Staged Fast Probe"\n'
                    'description = "Fast test drop-in plugin"\n\n'
                    "[python]\n"
                    f'package = "{pkg_full}"\n\n'
                    "[python.optional]\n"
                    f'modules = ["{mod_full}"]\n'
                    "default_enabled = false\n"
                    'slot = "outermost"\n'
                ),
            )
            _write_file(drop_dir / "__init__.py", "")
            _write_file(
                drop_dir / "plugin.py",
                (
                    "from Script.Kernel import core\n"
                    "EVENTS: list[str] = []\n"
                    "@core.on_load\n"
                    "def _on_load() -> None:\n"
                    '    EVENTS.append("loaded")\n'
                    "@core.on_unload\n"
                    "def _on_unload() -> None:\n"
                    '    EVENTS.append("unloaded")\n'
                ),
            )

            try:
                discovered = manifest.discover_plugins(staged_plugins)
                self.assertEqual(
                    [item.id for item in discovered],
                    ["erark_staged_fast_probe"],
                )
                reg = PluginRegistry()
                registered = register_discovered_plugins(
                    staged_plugins, registry=reg, strict=True
                )
                self.assertEqual(len(registered), 1)
                self.assertEqual(
                    registered[0].plugin_id, "erark_staged_fast_probe"
                )

                plugins.__path__.append(str(staged_plugins))
                importlib.invalidate_caches()
                selection = PluginSelection(
                    enabled={"erark_staged_fast_probe": True}
                )
                modules = reg.resolve_modules((), selection)
                self.assertEqual([m.__name__ for m in modules], [mod_full])

                core.load(modules)
                self.assertIn(mod_full, core.loaded_plugins())
                self.assertEqual(vars(modules[0])["EVENTS"], ["loaded"])

                core.unload()
                self.assertEqual(
                    vars(modules[0])["EVENTS"], ["loaded", "unloaded"]
                )
            finally:
                core.load(prev_loaded)
                plugins.__path__[:] = orig_plugin_path
                sys.modules.pop(mod_full, None)
                sys.modules.pop(pkg_full, None)
                importlib.invalidate_caches()
