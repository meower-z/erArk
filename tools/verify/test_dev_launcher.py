"""
测试 erArk-dev 本地开发启动器的构建安装逻辑与 .gitignore 规则。

用法：
    python -m unittest tools.verify.test_dev_launcher
"""

import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tools import build_rust


class DevLauncherBuildAndIgnoreTest(unittest.TestCase):
    """验证 build_rust.build_dev_launcher 构建安装与根目录启动器忽略规则。"""

    def test_dev_launcher_filename_by_platform(self) -> None:
        """Windows 返回 erArk-dev.exe，其余平台返回 erArk-dev。"""
        self.assertEqual(
            build_rust.dev_launcher_filename("win32"), "erArk-dev.exe"
        )
        self.assertEqual(build_rust.dev_launcher_filename("linux"), "erArk-dev")
        self.assertEqual(
            build_rust.dev_launcher_filename("darwin"), "erArk-dev"
        )

    def test_build_dev_launcher_unix_command_and_atomic_install(self) -> None:
        """Unix 下构建命令、环境变量与原子可执行安装行为符合预期。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target_dir = base / "cargo-target"
            out_dir = base / "out"
            recorded: dict[str, object] = {}

            def fake_run(
                cmd: list[str],
                *,
                cwd: Path,
                env: dict[str, str],
                check: bool,
            ) -> subprocess.CompletedProcess[str]:
                recorded["cmd"] = list(cmd)
                recorded["cwd"] = cwd
                recorded["env"] = dict(env)
                recorded["check"] = check
                built = target_dir / "release" / "erArk-dev"
                built.parent.mkdir(parents=True, exist_ok=True)
                built.write_bytes(b"ELF-DEV-BIN")
                return subprocess.CompletedProcess(cmd, 0)

            cargo_bin = base / "cargo-home" / "bin"
            fake_cargo = str(cargo_bin / "cargo")
            clean_env = {
                "PATH": "/usr/bin",
                "HOME": str(base),
                "USERPROFILE": str(base),
                "CARGO_HOME": str(base / "cargo-home"),
            }

            def fake_which(name: str, path: str | None = None) -> str | None:
                if name == "cargo" and path == str(cargo_bin):
                    return fake_cargo
                return None

            with (
                mock.patch.dict(os.environ, clean_env, clear=True),
                mock.patch.object(
                    build_rust, "resolve_target_dir", return_value=target_dir
                ),
                mock.patch.object(
                    build_rust.shutil, "which", side_effect=fake_which
                ),
                mock.patch.object(
                    build_rust.subprocess, "run", side_effect=fake_run
                ),
            ):
                installed = build_rust.build_dev_launcher(
                    release=True,
                    locked=True,
                    output_dir=out_dir,
                    platform="linux",
                )

            self.assertEqual(installed, out_dir / "erArk-dev")
            self.assertEqual(installed.read_bytes(), b"ELF-DEV-BIN")
            if sys.platform != "win32":
                mode = stat.S_IMODE(installed.stat().st_mode)
                self.assertEqual(mode & 0o755, 0o755)
            self.assertEqual(
                recorded["cmd"],
                [
                    fake_cargo,
                    "build",
                    "--manifest-path",
                    str(build_rust.MANIFEST),
                    "-p",
                    "erark_launcher",
                    "--bin",
                    "erArk-dev",
                    "--release",
                    "--locked",
                ],
            )
            self.assertEqual(recorded["cwd"], build_rust.ROOT)
            self.assertTrue(recorded["check"])
            env_map = recorded["env"]
            assert isinstance(env_map, dict)
            self.assertEqual(env_map["CARGO_TARGET_DIR"], str(target_dir))
            self.assertNotIn("PYO3_PYTHON", env_map)
            self.assertNotIn("ERARK_LAUNCHER_ICON_ICO", env_map)
            self.assertTrue(
                env_map["PATH"].startswith(f"{cargo_bin}{os.pathsep}")
            )

    def test_resolve_cargo_executable_missing_raises(self) -> None:
        """PATH 与 CARGO_HOME 均无 cargo 时抛出清晰的 FileNotFoundError。"""
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "PATH": "",
                "CARGO_HOME": str(Path(tmp) / "missing-cargo"),
            }
            with mock.patch.object(
                build_rust.shutil, "which", return_value=None
            ):
                with self.assertRaises(FileNotFoundError):
                    build_rust.resolve_cargo_executable(env)

    def test_build_dev_launcher_windows_icon_wiring(self) -> None:
        """Windows 未预设图标环境变量时应自动生成临时 .ico 并透传给 cargo。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target_dir = base / "cargo-target"
            out_dir = base / "out"
            captured_ico: list[Path] = []

            def fake_gen_icon(png_path: Path, ico_path: Path) -> Path:
                self.assertEqual(png_path, build_rust.ROOT / "image/logo.png")
                ico_path.parent.mkdir(parents=True, exist_ok=True)
                ico_path.write_bytes(b"ICO-DATA")
                return ico_path

            def fake_run(
                cmd: list[str],
                *,
                cwd: Path,
                env: dict[str, str],
                check: bool,
            ) -> subprocess.CompletedProcess[str]:
                ico_val = env.get("ERARK_LAUNCHER_ICON_ICO", "")
                self.assertTrue(ico_val)
                ico_path = Path(ico_val)
                self.assertTrue(ico_path.is_file())
                captured_ico.append(ico_path)
                built = target_dir / "debug" / "erArk-dev.exe"
                built.parent.mkdir(parents=True, exist_ok=True)
                built.write_bytes(b"MZ-DEV-BIN")
                return subprocess.CompletedProcess(cmd, 0)

            base_env = {
                "PATH": "/usr/bin",
                "HOME": str(base),
                "USERPROFILE": str(base),
            }
            with (
                mock.patch.dict(os.environ, base_env, clear=True),
                mock.patch.object(
                    build_rust, "resolve_target_dir", return_value=target_dir
                ),
                mock.patch.object(
                    build_rust.shutil, "which", return_value="/usr/bin/cargo"
                ),
                mock.patch(
                    "tools.package_release.generate_icon_ico",
                    side_effect=fake_gen_icon,
                ),
                mock.patch.object(
                    build_rust.subprocess, "run", side_effect=fake_run
                ),
            ):
                installed = build_rust.build_dev_launcher(
                    release=False,
                    locked=False,
                    output_dir=out_dir,
                    platform="win32",
                )

            self.assertEqual(installed, out_dir / "erArk-dev.exe")
            self.assertEqual(installed.read_bytes(), b"MZ-DEV-BIN")
            self.assertEqual(len(captured_ico), 1)
            self.assertFalse(captured_ico[0].exists())

    def test_build_dev_launcher_windows_pillow_missing_fallback(self) -> None:
        """Windows 缺少 Pillow 时输出提示并继续无图标编译安装。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target_dir = base / "cargo-target"
            out_dir = base / "out"
            stderr_buf = io.StringIO()

            def fake_run(
                cmd: list[str],
                *,
                cwd: Path,
                env: dict[str, str],
                check: bool,
            ) -> subprocess.CompletedProcess[str]:
                self.assertNotIn("ERARK_LAUNCHER_ICON_ICO", env)
                built = target_dir / "release" / "erArk-dev.exe"
                built.parent.mkdir(parents=True, exist_ok=True)
                built.write_bytes(b"MZ-NO-ICON")
                return subprocess.CompletedProcess(cmd, 0)

            base_env = {
                "PATH": "/usr/bin",
                "HOME": str(base),
                "USERPROFILE": str(base),
            }
            with (
                mock.patch.dict(os.environ, base_env, clear=True),
                mock.patch.object(
                    build_rust, "resolve_target_dir", return_value=target_dir
                ),
                mock.patch.object(
                    build_rust.shutil, "which", return_value="/usr/bin/cargo"
                ),
                mock.patch(
                    "tools.package_release.generate_icon_ico",
                    side_effect=ImportError("No module named PIL"),
                ),
                mock.patch.object(
                    build_rust.subprocess, "run", side_effect=fake_run
                ),
                mock.patch.object(sys, "stderr", stderr_buf),
            ):
                installed = build_rust.build_dev_launcher(
                    release=True,
                    output_dir=out_dir,
                    platform="win32",
                )

            self.assertEqual(installed.read_bytes(), b"MZ-NO-ICON")
            self.assertIn("Pillow", stderr_buf.getvalue())

    def test_build_dev_launcher_windows_respects_preset_icon_env(self) -> None:
        """已预设 ERARK_LAUNCHER_ICON_ICO 时应直接透传且不重新生成图标。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target_dir = base / "cargo-target"
            out_dir = base / "out"
            preset = str(base / "custom.ico")

            def fake_run(
                cmd: list[str],
                *,
                cwd: Path,
                env: dict[str, str],
                check: bool,
            ) -> subprocess.CompletedProcess[str]:
                self.assertEqual(env.get("ERARK_LAUNCHER_ICON_ICO"), preset)
                built = target_dir / "release" / "erArk-dev.exe"
                built.parent.mkdir(parents=True, exist_ok=True)
                built.write_bytes(b"MZ-PRESET")
                return subprocess.CompletedProcess(cmd, 0)

            preset_env = {
                "PATH": "/usr/bin",
                "HOME": str(base),
                "USERPROFILE": str(base),
                "ERARK_LAUNCHER_ICON_ICO": preset,
            }
            with (
                mock.patch.dict(
                    os.environ,
                    preset_env,
                    clear=True,
                ),
                mock.patch.object(
                    build_rust, "resolve_target_dir", return_value=target_dir
                ),
                mock.patch.object(
                    build_rust.shutil, "which", return_value="/usr/bin/cargo"
                ),
                mock.patch(
                    "tools.package_release.generate_icon_ico"
                ) as gen_mock,
                mock.patch.object(
                    build_rust.subprocess, "run", side_effect=fake_run
                ),
            ):
                installed = build_rust.build_dev_launcher(
                    release=True,
                    output_dir=out_dir,
                    platform="win32",
                )

            gen_mock.assert_not_called()
            self.assertEqual(installed.read_bytes(), b"MZ-PRESET")

    def test_main_dispatches_dev_launcher_flag(self) -> None:
        """命令行传入 --dev-launcher 时调用 build_dev_launcher。"""
        expected = build_rust.ROOT / "erArk-dev"
        with (
            mock.patch.object(
                build_rust, "build_dev_launcher", return_value=expected
            ) as dev_mock,
            mock.patch.object(build_rust, "build_extension") as ext_mock,
        ):
            rc = build_rust.main(["--dev-launcher", "--debug", "--locked"])
        self.assertEqual(rc, 0)
        dev_mock.assert_called_once_with(release=False, locked=True)
        ext_mock.assert_not_called()

    def test_gitignore_anchors_root_launchers_only(self) -> None:
        """根级启动器产物被忽略，子目录同名路径不受根锚定规则影响。"""
        for ignored_rel in ("erArk", "erArk.exe", "erArk-dev", "erArk-dev.exe"):
            proc = subprocess.run(
                ["git", "check-ignore", "--no-index", ignored_rel],
                cwd=build_rust.ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"expected {ignored_rel} to be ignored: {proc.stderr}",
            )

        not_ignored = subprocess.run(
            ["git", "check-ignore", "--no-index", "tools/launcher/erArk-dev"],
            cwd=build_rust.ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            not_ignored.returncode,
            1,
            f"expected tools/launcher/erArk-dev not ignored: {not_ignored.stdout}",
        )


if __name__ == "__main__":
    unittest.main()
