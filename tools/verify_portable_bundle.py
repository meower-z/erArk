"""
便携发布包端到端校验工具
========================
调用真实 erArk(.exe) 启动器，从外部工作目录与污染环境下验证：
布局完整性、运行时隔离、原生 Rust ABI、标准库与 Tkinter、纯 Python 插件与独立 PyO3 插件。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

_RUNTIME_PROBE = """
import asyncio, ctypes, os, sqlite3, sys, tomllib, urllib.request, venv
expected = os.path.realpath(sys.argv[1])
assert os.path.realpath(os.getcwd()) == expected, (os.getcwd(), expected)
assert not getattr(sys, "frozen", False), "sys.frozen must be False"
assert os.environ.get("ERARK_REQUIRE_RUST") == "1"
assert "PYTHONHOME" not in os.environ and "PYTHONPATH" not in os.environ
from Script.Core import game_path_config
assert os.path.realpath(game_path_config.game_path) == expected
from Script.Kernel import _native
assert _native.require_native().ABI_VERSION == _native.EXPECTED_ABI_VERSION
if sys.argv[2] != "1":
    import tkinter
    assert tkinter.Tcl().eval("info patchlevel")
print("RUNTIME_PROBE_OK")
"""

_PLUGIN_PROBE = """
import json, sys
from Script.Kernel import _native, core
from Script.Modules.plugins import manifest, registry
from Script.Modules.plugins.catalog import register_discovered_plugins
pid, mod_name, attr, loaded_j, unloaded_j = sys.argv[1:6]
assert _native.require_native().ABI_VERSION == _native.EXPECTED_ABI_VERSION
assert pid in {m.id for m in manifest.discover_plugins()}
register_discovered_plugins(strict=True)
mods = registry.REGISTRY.resolve_modules(
    (), registry.PluginSelection(enabled={pid: True})
)
core.load(mods)
assert mod_name in core.loaded_plugins()
probe_mod = next(m for m in mods if m.__name__ == mod_name)
assert vars(probe_mod)[attr] == json.loads(loaded_j)
core.unload()
assert vars(probe_mod)[attr] == json.loads(unloaded_j)
print("PLUGIN_PROBE_OK")
"""

_TOML_TMPL = (
    'id = "{pid}"\nversion = "0.1.0"\ndisplay_name = "{name}"\n'
    'description = "Temporary verification plugin"\n\n'
    '[python]\npackage = "plugins.{pkg}"\n\n'
    '[python.optional]\nmodules = ["plugins.{pkg}.plugin"]\n'
    'default_enabled = false\nslot = "outermost"\n'
)
_PY_BODY = (
    "from Script.Kernel import core\nEVENTS: list[str] = []\n"
    '@core.on_load\ndef _on_load() -> None:\n    EVENTS.append("loaded")\n'
    "@core.on_unload\ndef _on_unload() -> None:\n"
    '    EVENTS.append("unloaded")\n'
)
_NATIVE_BODY = (
    "from Script.Kernel import core\n"
    "from plugins._erark_ext_native_probe import _ext_native_probe\n"
    "RESULT = 0\n"
    "@core.on_load\ndef _on_load() -> None:\n"
    "    global RESULT\n    RESULT = _ext_native_probe.probe_add(19, 23)\n"
    "@core.on_unload\ndef _on_unload() -> None:\n    pass\n"
)
_CARGO_TOML = (
    '[workspace]\n\n[package]\nname = "ext_native_probe"\nversion = "0.1.0"\n'
    'edition = "2021"\n\n[lib]\nname = "_ext_native_probe"\n'
    'crate-type = ["cdylib"]\n\n[dependencies]\n'
    'pyo3 = { version = "0.23", '
    'features = ["extension-module", "abi3-py312"] }\n'
)
_LIB_RS = (
    "use pyo3::prelude::*;\n"
    "#[pyfunction]\nfn probe_add(a: i64, b: i64) -> i64 { a + b }\n"
    "#[pymodule]\n"
    "fn _ext_native_probe(m: &Bound<'_, PyModule>) -> PyResult<()> {\n"
    "    m.add_function(wrap_pyfunction!(probe_add, m)?)?;\n    Ok(())\n}\n"
)
_DARWIN_LINK = (
    "--",
    "-C",
    "link-arg=-undefined",
    "-C",
    "link-arg=dynamic_lookup",
)


def _ext_name(platform: str, stem: str) -> str:
    return f"{stem}.pyd" if platform == "win32" else f"{stem}.abi3.so"


def _cdylib_name(platform: str, stem: str) -> str:
    if platform == "win32":
        return f"{stem}.dll"
    return f"lib{stem}.dylib" if platform == "darwin" else f"lib{stem}.so"


def _bundled_python(bundle_dir: Path, platform: str) -> Path:
    rt = bundle_dir / "runtime" / "python"
    rels = (
        ("python.exe",) if platform == "win32" else ("bin/python3", "python3")
    )
    for rel in rels:
        if (rt / rel).is_file():
            return rt / rel
    raise FileNotFoundError(f"bundled python executable not found under {rt}")


def _run_probe(launcher: Path, code: str, extra: list[str]) -> str:
    with tempfile.TemporaryDirectory(prefix="erark-probe-cwd-") as outside:
        env = dict(
            os.environ,
            PYTHONHOME="/nonexistent/erark_pythonhome",
            PYTHONPATH="/nonexistent/erark_pythonpath",
            PYTHONDONTWRITEBYTECODE="1",
            ERARK_LAUNCHER_NO_DIALOG="1",
        )
        env.pop("ERARK_REQUIRE_RUST", None)
        proc = subprocess.run(
            [str(launcher), "--python", "-B", "-c", code, *extra],
            cwd=outside,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"launcher probe failed ({proc.returncode}):\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        return proc.stdout


def _install_probe(plugin_dir: Path, pid: str, pkg: str, body: str) -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        _TOML_TMPL.format(pid=pid, name=pid, pkg=pkg), encoding="utf-8"
    )
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "plugin.py").write_text(body, encoding="utf-8")


def verify_layout(bundle_dir: Path, *, platform: str | None = None) -> Path:
    """校验发布包目录布局完整且不包含禁用顶层路径。"""
    plat = sys.platform if platform is None else platform
    root = bundle_dir.resolve()
    launcher = root / ("erArk.exe" if plat == "win32" else "erArk")
    req_files = (
        launcher,
        root / "game.py",
        root / "Script" / "Kernel" / _ext_name(plat, "_erark_rust"),
        root / "plugins" / "__init__.py",
        root / "config.ini",
    )
    for path in req_files:
        if not path.is_file():
            raise FileNotFoundError(f"missing required bundle file: {path}")
    for path in (root / "runtime" / "python", root / "data"):
        if not path.is_dir():
            raise FileNotFoundError(f"missing required bundle dir: {path}")
    for forbidden in ("image_inactive", "erArk-dev", "erArk-dev.exe"):
        if (root / forbidden).exists():
            raise RuntimeError(f"forbidden {forbidden} found in {root}")
    return launcher


def verify_runtime_probe(
    bundle_dir: Path, launcher: Path, *, skip_tkinter: bool = False
) -> None:
    """验证启动器工作目录、环境隔离、Rust ABI、完整标准库与 Tkinter。"""
    args = [str(bundle_dir.resolve()), "1" if skip_tkinter else "0"]
    if "RUNTIME_PROBE_OK" not in _run_probe(launcher, _RUNTIME_PROBE, args):
        raise RuntimeError("runtime probe did not print RUNTIME_PROBE_OK")


def verify_external_python_plugin(bundle_dir: Path, launcher: Path) -> None:
    """验证外部纯 Python 插件热投递发现、注册、加载与卸载。"""
    pid, pkg = "erark_ext_py_probe", "_erark_ext_py_probe"
    plugin_dir = bundle_dir / "plugins" / pkg
    shutil.rmtree(plugin_dir, ignore_errors=True)
    try:
        _install_probe(plugin_dir, pid, pkg, _PY_BODY)
        args = [
            pid,
            f"plugins.{pkg}.plugin",
            "EVENTS",
            '["loaded"]',
            '["loaded", "unloaded"]',
        ]
        if "PLUGIN_PROBE_OK" not in _run_probe(launcher, _PLUGIN_PROBE, args):
            raise RuntimeError("external Python plugin probe failed")
    finally:
        shutil.rmtree(plugin_dir, ignore_errors=True)


def verify_independent_pyo3_plugin(
    bundle_dir: Path, launcher: Path, *, offline: bool = False
) -> None:
    """在独立目录编译 PyO3 abi3 插件并验证与内核原生扩展共存加载。"""
    plat = sys.platform
    py_exe = _bundled_python(bundle_dir, plat)
    pid, pkg = "erark_ext_native_probe", "_erark_ext_native_probe"
    plugin_dir = bundle_dir / "plugins" / pkg
    shutil.rmtree(plugin_dir, ignore_errors=True)
    try:
        with tempfile.TemporaryDirectory(prefix="erark-ext-pyo3-") as tmp:
            crate = Path(tmp) / "ext_native_probe"
            (crate / "src").mkdir(parents=True, exist_ok=True)
            (crate / "Cargo.toml").write_text(_CARGO_TOML, encoding="utf-8")
            (crate / "src" / "lib.rs").write_text(_LIB_RS, encoding="utf-8")
            target = Path(
                os.environ.get("CARGO_TARGET_DIR", "") or (Path(tmp) / "target")
            ).resolve()
            sub = "rustc" if plat == "darwin" else "build"
            cmd = ["cargo", sub, "--release"]
            if offline:
                cmd.append("--offline")
            if plat == "darwin":
                cmd.extend(_DARWIN_LINK)
            env = dict(
                os.environ,
                CARGO_TARGET_DIR=str(target),
                PYO3_PYTHON=str(py_exe),
            )
            subprocess.run(cmd, cwd=crate, env=env, check=True)
            built = target / "release" / _cdylib_name(plat, "_ext_native_probe")
            if not built.is_file():
                raise FileNotFoundError(f"PyO3 artifact missing: {built}")
            _install_probe(plugin_dir, pid, pkg, _NATIVE_BODY)
            dst = plugin_dir / _ext_name(plat, "_ext_native_probe")
            shutil.copy2(built, dst)
            args = [pid, f"plugins.{pkg}.plugin", "RESULT", "42", "42"]
            out = _run_probe(launcher, _PLUGIN_PROBE, args)
            if "PLUGIN_PROBE_OK" not in out:
                raise RuntimeError("independent PyO3 plugin probe failed")
    finally:
        shutil.rmtree(plugin_dir, ignore_errors=True)


def verify_bundle(
    bundle_dir: Path,
    *,
    skip_tkinter: bool = False,
    test_native_plugin: bool = False,
    offline: bool = False,
) -> None:
    """对便携发布包执行完整端到端校验。"""
    launcher = verify_layout(bundle_dir)
    verify_runtime_probe(bundle_dir, launcher, skip_tkinter=skip_tkinter)
    verify_external_python_plugin(bundle_dir, launcher)
    if test_native_plugin:
        verify_independent_pyo3_plugin(bundle_dir, launcher, offline=offline)


def main(argv: list[str] | None = None) -> int:
    """解析命令行参数并校验指定便携发布包。"""
    p = argparse.ArgumentParser(description="Verify erArk portable bundle.")
    p.add_argument("bundle_dir", type=Path)
    p.add_argument("--skip-tkinter", action="store_true")
    p.add_argument("--test-native-plugin", action="store_true")
    p.add_argument("--offline", action="store_true")
    args = p.parse_args(argv)
    verify_bundle(
        args.bundle_dir,
        skip_tkinter=args.skip_tkinter,
        test_native_plugin=args.test_native_plugin,
        offline=args.offline,
    )
    print(f"Verified portable bundle: {args.bundle_dir.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
