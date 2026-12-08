"""测试 tools/run_local.py 的更新自重启、增量依赖、Rust 构建、缓存失效与启动逻辑。"""

from collections.abc import Mapping
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tools import build_rust, run_local

_NATIVE_SRC = (
    "import os\nfrom pathlib import Path\n"
    "def require_native():\n"
    '    if os.environ.get("ERARK_REQUIRE_RUST") != "1":\n'
    '        raise ImportError("missing env")\n'
    "    root = Path(__file__).resolve().parents[2]\n"
    '    if (root / "fail_probe_once").is_file():\n'
    '        (root / "fail_probe_once").unlink()\n'
    '        raise ImportError("stale abi")\n'
    "    p = Path(__file__).with_name({art!r})\n"
    '    if not p.is_file() or p.read_bytes() != b"GOOD_ABI":\n'
    '        raise ImportError("bad native artifact")\n'
)
_BUILD_SRC = (
    "import json, sys\nfrom pathlib import Path\n"
    "def artifact_names(p):\n"
    '    return ("_erark_rust.dll", "_erark_rust.pyd") if p == "win32" '
    'else ("lib_erark_rust.so", "_erark_rust.abi3.so")\n'
    'if __name__ == "__main__":\n'
    "    root = Path(__file__).resolve().parent.parent\n"
    '    with (root / "build_log.jsonl").open("a", encoding="utf-8") as fh:\n'
    '        fh.write(json.dumps(sys.argv[1:]) + "\\n")\n'
    '    body = b"BAD_ABI" if (root / "emit_bad_abi").exists() '
    'else b"GOOD_ABI"\n'
    '    (root / "Script/Kernel" / {art!r}).write_bytes(body)\n'
)
_GAME_SRC = (
    "import json, os, sys\nfrom pathlib import Path\n"
    'd = {"cwd": str(Path.cwd().resolve()), '
    '"require_rust": os.environ.get("ERARK_REQUIRE_RUST")}\n'
    'Path("game_run.json").write_text(json.dumps(d), encoding="utf-8")\n'
    'sys.exit(int(os.environ.get("TEST_GAME_EXIT", "0")))\n'
)


def _git(cwd: Path, *args: str) -> str:
    """在指定目录执行 git 命令并返回去除首尾空白的标准输出。"""
    cmd = [
        "git",
        "-c",
        "user.email=noreply@github.com",
        "-c",
        "user.name=dev",
        *args,
    ]
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True)
    return p.stdout.strip()


def _make_stub_repo(root: Path) -> Path:
    """构造最小临时仓库，含真实 run_local.py 与 stub build_rust/_native/game。"""
    art = build_rust.artifact_names(sys.platform)[1]
    dirs = ("tools", "Script/Kernel", "rust/erark_py/src", "plugins/demo/src")
    for sub in dirs:
        (root / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(run_local.__file__), root / "tools/run_local.py")
    files = {
        "requirements.txt": "",
        "Cargo.toml": '[workspace]\nmembers = ["rust/erark_py", "plugins/*"]\n',
        "rust/erark_py/Cargo.toml": '[package]\nname = "erark_py"\n',
        "rust/erark_py/src/lib.rs": "pub fn v() {}\n",
        "plugins/demo/Cargo.toml": '[package]\nname = "demo"\n',
        "plugins/demo/src/lib.rs": "pub fn d() {}\n",
        "Script/__init__.py": "",
        "Script/Kernel/__init__.py": "",
        "Script/Kernel/_native.py": _NATIVE_SRC.format(art=art),
        "tools/build_rust.py": _BUILD_SRC.format(art=art),
        "game.py": _GAME_SRC,
    }
    for rel, content in files.items():
        (root / rel).write_text(content, encoding="utf-8")
    return root / "Script/Kernel" / art


def _make_fake_bin(bin_dir: Path) -> Path:
    """创建包含伪造 cargo 可执行文件的目录。"""
    bin_dir.mkdir(parents=True, exist_ok=True)
    is_win = sys.platform == "win32"
    cargo = bin_dir / ("cargo.cmd" if is_win else "cargo")
    body = "@echo off\r\nexit /b 0\r\n" if is_win else "#!/bin/sh\nexit 0\n"
    cargo.write_text(body, encoding="utf-8")
    if not is_win:
        cargo.chmod(cargo.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _make_fake_python(root: Path, log_path: Path) -> str:
    """创建记录 pip 调用参数的伪造 Python 包装脚本并返回路径。"""
    script = root / "fake_py.py"
    script.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        f'with Path({str(log_path)!r}).open("a", encoding="utf-8") as fh:\n'
        '    fh.write(json.dumps(sys.argv[1:]) + "\\n")\n',
        encoding="utf-8",
    )
    if sys.platform == "win32":
        w = root / "fake_py.cmd"
        w.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n')
        return str(w)
    w = root / "fake_py.sh"
    w.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    w.chmod(w.stat().st_mode | stat.S_IXUSR)
    return str(w)


def _run_cli(
    root: Path,
    args: list[str],
    cache_dir: Path,
    bin_dir: Path,
    extra_env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """以真实子进程运行目标仓库的 tools/run_local.py。"""
    env = dict(os.environ, ERARK_LOCAL_CACHE_DIR=str(cache_dir))
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.pop("ERARK_RUN_LOCAL_REEXEC", None)
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, str(root / "tools/run_local.py"), *args]
    return subprocess.run(
        cmd, cwd=root, env=env, capture_output=True, text=True
    )


class TestGitUpdateAndReexec(unittest.TestCase):
    """验证真实本地 bare 远端下的 git pull --ff-only、自重启与异常处理。"""

    def setUp(self) -> None:
        """创建临时 bare 远端与克隆工作区并推送初始提交。"""
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.remote, self.client = self.tmp / "remote.git", self.tmp / "client"
        self.pusher, self.cache = self.tmp / "pusher", self.tmp / "cache"
        self.bin_dir = _make_fake_bin(self.tmp / "bin")
        self.remote.mkdir()
        _git(self.remote, "init", "--bare")
        _git(self.tmp, "clone", str(self.remote), str(self.client))
        _make_stub_repo(self.client)
        _git(self.client, "add", ".")
        _git(self.client, "commit", "-m", "init")
        _git(self.client, "push", "-u", "origin", "HEAD")

    def test_pull_fast_forwards_and_reexecs_updated_script(self) -> None:
        """远端更新 tools/run_local.py 后，同一次运行拉取并自重启执行新脚本。"""
        _git(self.tmp, "clone", str(self.remote), str(self.pusher))
        (self.pusher / "tools/run_local.py").write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            'out = {"reexec": os.environ.get("ERARK_RUN_LOCAL_REEXEC"), '
            '"argv": sys.argv[1:]}\n'
            'Path("reexec_seen.json").write_text(json.dumps(out), "utf-8")\n',
            encoding="utf-8",
        )
        _git(self.pusher, "add", "tools/run_local.py")
        _git(self.pusher, "commit", "-m", "update launcher")
        _git(self.pusher, "push")
        p = _run_cli(
            self.client, ["--no-launch", "--debug"], self.cache, self.bin_dir
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        seen = json.loads((self.client / "reexec_seen.json").read_text("utf-8"))
        self.assertEqual(seen["reexec"], "1")
        self.assertEqual(seen["argv"], ["--no-pull", "--no-launch", "--debug"])

    def test_diverged_and_missing_upstream_and_no_pull(self) -> None:
        """分叉与无上游分支时报错，传入 --no-pull 时跳过 git 拉取。"""
        _git(self.tmp, "clone", str(self.remote), str(self.pusher))
        (self.pusher / "r.txt").write_text("r", encoding="utf-8")
        _git(self.pusher, "add", "r.txt")
        _git(self.pusher, "commit", "-m", "remote")
        _git(self.pusher, "push")
        (self.client / "l.txt").write_text("l", encoding="utf-8")
        _git(self.client, "add", "l.txt")
        _git(self.client, "commit", "-m", "local")
        with self.assertRaises(run_local.LocalRunnerError):
            run_local.pull_latest(self.client)
        _git(self.client, "checkout", "-b", "no-upstream")
        with self.assertRaises(run_local.LocalRunnerError):
            run_local.pull_latest(self.client)
        p = _run_cli(
            self.client, ["--no-pull", "--no-launch"], self.cache, self.bin_dir
        )
        self.assertEqual(p.returncode, 0, p.stderr)


class TestDepsRustCachesAndLaunch(unittest.TestCase):
    """验证 Python 依赖、Rust 构建、数据缓存失效、启动强制与状态容错。"""

    def setUp(self) -> None:
        """准备独立临时仓库、缓存目录与伪造 cargo 目录。"""
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "repo"
        self.cache = self.tmp / "cache"
        self.bin_dir = _make_fake_bin(self.tmp / "bin")
        self.art = _make_stub_repo(self.root)

    def _build_calls(self) -> list[list[str]]:
        """读取 stub tools/build_rust.py 记录的调用参数列表。"""
        log = self.root / "build_log.jsonl"
        if not log.is_file():
            return []
        return [json.loads(ln) for ln in log.read_text("utf-8").splitlines()]

    def test_incremental_python_deps_and_fallback(self) -> None:
        """验证依赖安装、指纹跳过、已满足跳过、强制重装与无 packaging 降级。"""
        pip_log = self.tmp / "pip.jsonl"
        fake_py = _make_fake_python(self.tmp, pip_log)
        req = self.root / "requirements.txt"
        req.write_text("erark-nonexistent-pkg>=1.0.0\n", encoding="utf-8")
        st, ran = run_local.sync_python_deps(
            self.root, run_local.LocalState(), python_exe=fake_py, force=False
        )
        self.assertTrue(ran)
        st, ran = run_local.sync_python_deps(
            self.root, st, python_exe=fake_py, force=False
        )
        self.assertFalse(ran)
        st, ran = run_local.sync_python_deps(
            self.root, st, python_exe=fake_py, force=True
        )
        self.assertTrue(ran)
        req.write_text("# comment only\n\n", encoding="utf-8")
        st_sat, ran = run_local.sync_python_deps(
            self.root, run_local.LocalState(), python_exe=fake_py, force=False
        )
        self.assertFalse(ran)
        self.assertTrue(st_sat.pip_fingerprints)
        self.assertEqual(len(pip_log.read_text("utf-8").splitlines()), 2)
        no_pkg = {
            "packaging": None,
            "packaging.requirements": None,
            "packaging.version": None,
        }
        req.write_text("demo-pkg>=1.2.0\n", encoding="utf-8")
        with mock.patch.dict(sys.modules, no_pkg):
            for ver, expected in (("1.2.0.post1", True), ("1.2.0a1", False)):
                with mock.patch("importlib.metadata.version", return_value=ver):
                    self.assertIs(
                        run_local.requirements_satisfied(req), expected
                    )
            req.write_text("demo-pkg==1.2.0\n", encoding="utf-8")
            with mock.patch("importlib.metadata.version", return_value="1.2.0"):
                self.assertFalse(run_local.requirements_satisfied(req))

    def test_incremental_rust_rebuild_triggers_and_probe_guard(self) -> None:
        """验证 Rust 缺失/源码/清单/模式/探针/强制触发重建、缺 cargo 与失败拦截。"""

        def sync(
            st: run_local.LocalState,
            *,
            debug: bool = False,
            locked: bool = False,
            force: bool = False,
        ) -> tuple[run_local.LocalState, bool]:
            """以当前仓库与解释器调用 sync_rust_extension。"""
            return run_local.sync_rust_extension(
                self.root,
                st,
                python_exe=sys.executable,
                platform=sys.platform,
                debug=debug,
                locked=locked,
                force=force,
            )

        empty_cargo = self.tmp / "empty_cargo"
        with mock.patch.dict(
            os.environ, {"PATH": "", "CARGO_HOME": str(empty_cargo)}
        ):
            with self.assertRaises(run_local.LocalRunnerError):
                sync(run_local.LocalState())
        cargo_home = self.tmp / "cargo_home"
        _make_fake_bin(cargo_home / "bin")
        with mock.patch.dict(
            os.environ, {"PATH": "", "CARGO_HOME": str(cargo_home)}
        ):
            st, built = sync(run_local.LocalState())
            self.assertTrue(built)
        path_val = f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        with mock.patch.dict(os.environ, {"PATH": path_val}):
            st, built = sync(st)
            self.assertFalse(built)
            (self.root / "Cargo.toml").write_text(
                '[workspace]\nresolver = "2"\n'
                'members = ["rust/erark_py", "plugins/*"]\n',
                encoding="utf-8",
            )
            st, built = sync(st)
            self.assertTrue(built)
            (self.root / "plugins/demo/src/lib.rs").write_text(
                "pub fn d() -> i32 { 1 }\n", encoding="utf-8"
            )
            st, built = sync(st)
            self.assertTrue(built)
            st, built = sync(st, debug=True, locked=True)
            self.assertTrue(built)
            self.assertEqual(self._build_calls()[-1], ["--debug", "--locked"])
            st, built = sync(st, debug=True, locked=True, force=True)
            self.assertTrue(built)
            (self.root / "fail_probe_once").write_text("1", encoding="utf-8")
            st, built = sync(st, debug=True, locked=True)
            self.assertTrue(built)
            self.assertEqual(len(self._build_calls()), 6)
        (self.root / "emit_bad_abi").write_text("1", encoding="utf-8")
        p = _run_cli(
            self.root, ["--no-pull", "--force-rust"], self.cache, self.bin_dir
        )
        self.assertEqual(p.returncode, 1)
        self.assertFalse((self.root / "game_run.json").exists())

    def test_incremental_data_cache_invalidation(self) -> None:
        """验证数据缓存首次失效、未变保留、忽略 talk/ai、精准失效与强制失效。"""
        srcs = {
            "data/talk/a.txt": "v1",
            "data/talk/ai/prompt.txt": "ai1",
            "data/talk_common/c.txt": "c1",
            "data/map/m.txt": "m1",
        }
        for rel, body in srcs.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body, encoding="utf-8")
        outs = (
            "data/Character_Talk.json",
            "data/Talk_Common.json",
            "data/SceneData",
            "data/MapData",
            "data/PlaceData",
        )

        def seed() -> None:
            """写入全部预置生成缓存文件。"""
            for rel in outs:
                (self.root / rel).write_text("cached", encoding="utf-8")

        inv_fn = run_local.invalidate_stale_data_caches
        seed()
        st, inv = inv_fn(self.root, run_local.LocalState(), force=False)
        self.assertEqual(inv, ("talk", "talk_common", "map"))
        self.assertTrue(all(not (self.root / o).exists() for o in outs))
        seed()
        st, inv = inv_fn(self.root, st, force=False)
        self.assertEqual(inv, ())
        (self.root / "data/talk/ai/prompt.txt").write_text("ai2-more", "utf-8")
        st, inv = inv_fn(self.root, st, force=False)
        self.assertEqual(inv, ())
        (self.root / "data/talk/a.txt").write_text("v2-more", "utf-8")
        st, inv = inv_fn(self.root, st, force=False)
        self.assertEqual(inv, ("talk",))
        self.assertFalse((self.root / "data/Character_Talk.json").exists())
        self.assertTrue((self.root / "data/Talk_Common.json").exists())
        self.assertTrue((self.root / "data/SceneData").exists())
        seed()
        (self.root / "data/map/m.txt").write_text("m2-more", "utf-8")
        st, inv = inv_fn(self.root, st, force=False)
        self.assertEqual(inv, ("map",))
        self.assertTrue((self.root / "data/Character_Talk.json").exists())
        self.assertFalse((self.root / "data/MapData").exists())
        seed()
        _, inv = inv_fn(self.root, st, force=True)
        self.assertEqual(inv, ("talk", "talk_common", "map"))

    def test_launch_enforcement_no_launch_and_corrupt_state(self) -> None:
        """验证启动透传退出码与 ERARK_REQUIRE_RUST=1、--no-launch 及状态容错。"""
        cdir = run_local.resolve_cache_dir(
            {"ERARK_LOCAL_CACHE_DIR": str(self.cache)}
        )
        sp = run_local.state_file_path(self.root, cdir)
        bad_states = (
            "{corrupt json",
            json.dumps({"version": 999}),
            json.dumps({"version": True}),
        )
        for bad in bad_states:
            sp.write_text(bad, encoding="utf-8")
            self.assertEqual(run_local.load_state(sp), run_local.LocalState())
        lad = self.tmp / "lad"
        win_dir = run_local.resolve_cache_dir(
            {"LOCALAPPDATA": str(lad)}, platform="win32"
        )
        self.assertEqual(win_dir, (lad / "erark/local-state").resolve())
        p_skip = _run_cli(
            self.root, ["--no-pull", "--no-launch"], self.cache, self.bin_dir
        )
        self.assertEqual(p_skip.returncode, 0, p_skip.stderr)
        self.assertFalse((self.root / "game_run.json").exists())
        p_run = _run_cli(
            self.root,
            ["--no-pull"],
            self.cache,
            self.bin_dir,
            extra_env={"TEST_GAME_EXIT": "42"},
        )
        self.assertEqual(p_run.returncode, 42, p_run.stderr)
        launched = json.loads((self.root / "game_run.json").read_text("utf-8"))
        self.assertEqual(launched["cwd"], str(self.root.resolve()))
        self.assertEqual(launched["require_rust"], "1")


if __name__ == "__main__":
    unittest.main()
