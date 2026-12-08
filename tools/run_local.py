#!/usr/bin/env python3
"""本地开发者一键更新、增量构建与启动入口。"""

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
import hashlib
from importlib import import_module, metadata
import json
import os
from pathlib import Path
import re
import shutil
from subprocess import run
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parent.parent
STATE_VERSION = 1
_REQ_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*>=\s*([0-9]+(?:\.[0-9]+)*))?$"
)


@dataclass(frozen=True)
class RunOptions:
    """本地一键更新、增量构建与启动的命令行运行选项。"""

    pull: bool = True
    launch: bool = True
    debug: bool = False
    locked: bool = False
    force_rust: bool = False
    force_deps: bool = False
    force_data: bool = False


@dataclass(frozen=True)
class DataCacheGroup:
    """一组由源目录派生的数据缓存文件及其遍历排除规则。"""

    name: str
    source_dir: str
    exclude_top_dirs: tuple[str, ...]
    output_files: tuple[str, ...]


_MAP_OUT = ("data/SceneData", "data/MapData", "data/PlaceData")
DATA_CACHE_GROUPS: tuple[DataCacheGroup, ...] = (
    DataCacheGroup("talk", "data/talk", ("ai",), ("data/Character_Talk.json",)),
    DataCacheGroup(
        "talk_common", "data/talk_common", (), ("data/Talk_Common.json",)
    ),
    DataCacheGroup("map", "data/map", (), _MAP_OUT),
)


@dataclass(frozen=True)
class LocalState:
    """单个仓库副本的增量构建与缓存指纹状态快照。"""

    version: int = STATE_VERSION
    pip_fingerprints: dict[str, str] = field(default_factory=dict)
    rust_fingerprint: str | None = None
    rust_artifact_sha256: str | None = None
    data_fingerprints: dict[str, str] = field(default_factory=dict)


class LocalRunnerError(RuntimeError):
    """本地启动器在环境、拉取、构建或校验边界失败时抛出的错误。"""


def resolve_cache_dir(
    env: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """解析并创建仓库外的本地状态缓存目录。"""
    e = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    custom = e.get("ERARK_LOCAL_CACHE_DIR", "").strip()
    lad = e.get("LOCALAPPDATA", "").strip() if plat == "win32" else ""
    base = Path(lad) if lad else Path.home() / ".cache"
    raw = Path(custom).expanduser() if custom else base / "erark/local-state"
    dst = raw.resolve()
    dst.mkdir(parents=True, exist_ok=True, mode=0o700)
    return dst


def state_file_path(root: Path, cache_dir: Path) -> Path:
    """按仓库绝对路径哈希生成隔离的状态 JSON 文件路径。"""
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return cache_dir / f"state-{key}.json"


def load_state(path: Path) -> LocalState:
    """读取状态文件；缺失、损坏或版本不匹配时返回默认状态。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return LocalState()
    if not isinstance(d, dict) or type(d.get("version")) is not int:
        return LocalState()
    p, dt = d.get("pip_fingerprints"), d.get("data_fingerprints")
    rf, rs = d.get("rust_fingerprint"), d.get("rust_artifact_sha256")
    if d["version"] != STATE_VERSION or not (
        isinstance(p, dict)
        and isinstance(dt, dict)
        and isinstance(rf, str | None)
        and isinstance(rs, str | None)
        and all(
            isinstance(k, str) and isinstance(v, str)
            for k, v in (*p.items(), *dt.items())
        )
    ):
        return LocalState()
    return LocalState(STATE_VERSION, dict(p), rf, rs, dict(dt))


def save_state(path: Path, state: LocalState) -> None:
    """通过同目录临时文件与原子替换持久化本地状态。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(state), indent=2, sort_keys=True) + "\n")
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def fingerprint_file(path: Path) -> str:
    """计算单个文件内容的 SHA-256 十六进制摘要。"""
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def pull_latest(root: Path) -> bool:
    """校验上游跟踪分支并执行 git pull --ff-only，返回 HEAD 是否前进。"""

    def git(args: list[str], err: str, *, cap: bool = True) -> str:
        """在仓库根目录执行 git 子命令，失败时抛出 LocalRunnerError。"""
        try:
            p = run(["git", *args], cwd=root, capture_output=cap, text=cap)
        except FileNotFoundError as exc:
            raise LocalRunnerError("未找到 git，请安装或 --no-pull。") from exc
        if p.returncode != 0:
            msg = (p.stderr.strip() or p.stdout.strip()) if cap else ""
            raise LocalRunnerError(f"{err}：{msg}" if msg else err)
        return p.stdout.strip() if cap else ""

    err = "缺少上游分支，请设置 upstream 或传入 --no-pull"
    up_args = ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]
    if not git(up_args, err):
        raise LocalRunnerError(err)
    before = git(["rev-parse", "HEAD"], "读取 HEAD 失败")
    print("[run_local] 更新代码 (git pull --ff-only)...")
    git(["pull", "--ff-only"], "git pull --ff-only 失败或冲突", cap=False)
    return before != git(["rev-parse", "HEAD"], "读取 HEAD 失败")


def requirements_satisfied(req_path: Path) -> bool:
    """检查当前环境已安装包是否满足 requirements.txt 声明。"""
    if not req_path.is_file():
        return False
    try:
        req_cls = import_module("packaging.requirements").Requirement
        ver_cls = import_module("packaging.version").Version
    except ImportError:
        req_cls = ver_cls = None
    ver_pat = r"^([0-9]+(?:\.[0-9]+)*)(?:\.post[0-9]+)?$"
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        if not (line := raw.split("#", 1)[0].strip()):
            continue
        if line.startswith("-"):
            return False
        try:
            if req_cls and ver_cls:
                req = req_cls(line)
                if req.marker and not req.marker.evaluate():
                    continue
                ver = ver_cls(metadata.version(req.name))
                if not req.specifier.contains(ver):
                    return False
            elif not (m := _REQ_RE.match(line)):
                return False
            elif min_v := m.group(2):
                vm = re.match(ver_pat, metadata.version(m.group(1)).strip())
                if not vm:
                    return False
                a, b = (
                    [int(x) for x in s.split(".")] for s in (vm.group(1), min_v)
                )
                n = max(len(a), len(b))
                if a + [0] * (n - len(a)) < b + [0] * (n - len(b)):
                    return False
            else:
                metadata.version(m.group(1))
        except (metadata.PackageNotFoundError, ValueError):
            return False
    return True


def sync_python_deps(
    root: Path, state: LocalState, *, python_exe: str, force: bool
) -> tuple[LocalState, bool]:
    """按 requirements.txt 指纹与已装包状态增量同步 Python 依赖。"""
    req = root / "requirements.txt"
    if not req.is_file():
        raise LocalRunnerError(f"未找到依赖清单：{req}")
    h, key = fingerprint_file(req), str(Path(python_exe).resolve())
    if not force and state.pip_fingerprints.get(key) == h:
        return state, False
    fps = {**state.pip_fingerprints, key: h}
    if not force and requirements_satisfied(req):
        return replace(state, pip_fingerprints=fps), False
    print("[run_local] 同步 Python 依赖 (requirements.txt)...")
    cmd = [python_exe, "-m", "pip", "install", "-r", str(req)]
    if (rc := run(cmd, cwd=root).returncode) != 0:
        raise LocalRunnerError(f"pip 安装失败（退出码 {rc}）。")
    return replace(state, pip_fingerprints=fps), True


def fingerprint_rust_inputs(
    root: Path, *, platform: str, debug: bool, locked: bool
) -> str:
    """对 Cargo 工作区清单、锁文件、成员源码与构建参数计算内容指纹。"""
    manifest = root / "Cargo.toml"
    if not manifest.is_file():
        raise LocalRunnerError(f"未找到 Rust 清单：{manifest}")
    cfg = tomllib.loads(manifest.read_text(encoding="utf-8"))
    paths = [manifest, root / "Cargo.lock", root / ".cargo/config.toml"]
    for pat in cfg.get("workspace", {}).get("members", []):
        for md in root.glob(pat) if isinstance(pat, str) else ():
            if md.is_dir():
                paths += [md / "Cargo.toml", md / "build.rs"]
                paths.extend((md / "src").rglob("*.rs"))
    files = {p.relative_to(root).as_posix(): p for p in paths if p.is_file()}
    prof = "debug" if debug else "release"
    h = hashlib.sha256(f"{platform}\0{prof}\0{int(locked)}\n".encode())
    for rel in sorted(files):
        raw = files[rel].read_bytes()
        h.update(f"{rel}\0{len(raw)}\0".encode() + raw)
    return h.hexdigest()


def probe_native_rust(root: Path, python_exe: str) -> tuple[bool, str]:
    """在独立子进程中强制加载 Rust 原生扩展，避免 Windows 锁住 DLL。"""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from Script.Kernel._native import require_native; require_native()"
    )
    env = dict(os.environ, ERARK_REQUIRE_RUST="1")
    cmd = [python_exe, "-c", code, str(root)]
    p = run(cmd, cwd=root, env=env, capture_output=True, text=True)
    return p.returncode == 0, (p.stderr.strip() or p.stdout.strip())


def _cargo_build_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """定位 cargo 并返回包含其目录的构建环境变量，缺失时抛出错误。"""
    base = dict(os.environ if env is None else env)
    if shutil.which("cargo", path=base.get("PATH", "")):
        return base
    home = base.get("CARGO_HOME", "").strip()
    cargo_bin = (
        Path(home).expanduser() if home else Path.home() / ".cargo"
    ) / "bin"
    if shutil.which("cargo", path=str(cargo_bin)):
        prev = base.get("PATH", "")
        base["PATH"] = (
            f"{cargo_bin}{os.pathsep}{prev}" if prev else str(cargo_bin)
        )
        return base
    raise LocalRunnerError("未找到 cargo，请先安装 Rust 工具链。")


def sync_rust_extension(
    root: Path,
    state: LocalState,
    *,
    python_exe: str,
    platform: str,
    debug: bool,
    locked: bool,
    force: bool,
) -> tuple[LocalState, bool]:
    """按输入指纹、产物哈希与 ABI 探针增量构建并校验 Rust 原生扩展。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    _, dst = import_module("tools.build_rust").artifact_names(platform)
    art = root / "Script/Kernel" / str(dst)
    fp = fingerprint_rust_inputs(
        root, platform=platform, debug=debug, locked=locked
    )
    up_to_date = (
        not force
        and art.is_file()
        and state.rust_fingerprint == fp
        and state.rust_artifact_sha256 == fingerprint_file(art)
        and probe_native_rust(root, python_exe)[0]
    )
    if up_to_date:
        return state, False
    build_env = _cargo_build_env()
    print("[run_local] 增量构建 Rust 原生扩展...")
    cmd = [python_exe, str(root / "tools/build_rust.py")]
    cmd += ["--debug"] * debug + ["--locked"] * locked
    if (rc := run(cmd, cwd=root, env=build_env).returncode) != 0:
        raise LocalRunnerError(f"Rust 扩展构建失败（退出码 {rc}）。")
    if not art.is_file():
        raise LocalRunnerError(f"Rust 构建后缺少产物：{art}")
    ok, msg = probe_native_rust(root, python_exe)
    if not ok:
        raise LocalRunnerError(f"Rust 扩展加载校验失败：{msg or '未知错误'}")
    sha = fingerprint_file(art)
    return replace(state, rust_fingerprint=fp, rust_artifact_sha256=sha), True


def fingerprint_tree(
    base_dir: Path, *, exclude_top_dirs: tuple[str, ...] = ()
) -> str:
    """基于 os.scandir 收集目录文件元数据并计算 SHA-256 指纹。"""
    h = hashlib.sha256()
    if not base_dir.is_dir():
        return h.hexdigest()
    excl, recs, stack = set(exclude_top_dirs), [], [(base_dir, "", True)]
    while stack:
        cur, pref, top = stack.pop()
        with os.scandir(cur) as it:
            for e in it:
                rel = f"{pref}/{e.name}" if pref else e.name
                if e.is_dir(follow_symlinks=False):
                    if not (top and e.name in excl):
                        stack.append((Path(e.path), rel, False))
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    recs.append((rel, st.st_size, st.st_mtime_ns))
    for rel, sz, mt in sorted(recs):
        h.update(f"{rel}\0{sz}\0{mt}\n".encode())
    return h.hexdigest()


def invalidate_stale_data_caches(
    root: Path, state: LocalState, *, force: bool
) -> tuple[LocalState, tuple[str, ...]]:
    """按源目录指纹删除过期数据缓存文件，触发游戏启动时重建。"""
    fps, removed = dict(state.data_fingerprints), []
    for g in DATA_CACHE_GROUPS:
        src = root / g.source_dir
        cur = fingerprint_tree(src, exclude_top_dirs=g.exclude_top_dirs)
        if force or fps.get(g.name) != cur:
            outs = [p for o in g.output_files if (p := root / o).is_file()]
            for p in outs:
                p.unlink(missing_ok=True)
            if outs:
                removed.append(g.name)
            fps[g.name] = cur
    return replace(state, data_fingerprints=fps), tuple(removed)


def launch_game(
    root: Path, *, python_exe: str, env: Mapping[str, str] | None = None
) -> int:
    """设置 ERARK_REQUIRE_RUST=1 并在仓库根目录启动 game.py。"""
    child = dict(os.environ if env is None else env, ERARK_REQUIRE_RUST="1")
    cmd = [python_exe, str(root / "game.py")]
    return run(cmd, cwd=root, env=child).returncode


def run_local(
    options: RunOptions,
    root: Path = ROOT,
    raw_argv: Sequence[str] = (),
    python_exe: str = sys.executable,
) -> int:
    """按序执行拉取自重启、依赖同步、Rust 构建、缓存失效与游戏启动。"""
    o, py, env = options, python_exe, os.environ
    if (
        o.pull
        and pull_latest(root)
        and env.get("ERARK_RUN_LOCAL_REEXEC") != "1"
    ):
        print("[run_local] 代码已更新，重启启动器以加载最新脚本...")
        child = {**env, "ERARK_RUN_LOCAL_REEXEC": "1"}
        cmd = [py, str(root / "tools/run_local.py"), "--no-pull", *raw_argv]
        return run(cmd, cwd=root, env=child).returncode
    sp = state_file_path(root, resolve_cache_dir())
    st, _ = sync_python_deps(
        root, load_state(sp), python_exe=py, force=o.force_deps
    )
    save_state(sp, st)
    st, built = sync_rust_extension(
        root,
        st,
        python_exe=py,
        platform=sys.platform,
        debug=o.debug,
        locked=o.locked,
        force=o.force_rust,
    )
    save_state(sp, st)
    if not built:
        print("[run_local] Rust 原生扩展已是最新，跳过构建。")
    st, inv = invalidate_stale_data_caches(root, st, force=o.force_data)
    save_state(sp, st)
    if inv:
        print(f"[run_local] 已清理过期数据缓存：{', '.join(inv)}")
    if not o.launch:
        return 0
    print("[run_local] 启动游戏 (ERARK_REQUIRE_RUST=1)...")
    return launch_game(root, python_exe=py)


def build_parser() -> argparse.ArgumentParser:
    """构造本地启动器的命令行参数解析器。"""
    p = argparse.ArgumentParser(description="Update, build, and launch erArk.")
    p.add_argument(
        "--no-pull", dest="pull", action="store_false", help="不拉取"
    )
    p.add_argument(
        "--no-launch", dest="launch", action="store_false", help="构建后不启动"
    )
    for flag, h in (
        ("debug", "使用 cargo debug 模式构建 Rust"),
        ("locked", "传 --locked 给 cargo"),
        ("force-rust", "强制重编 Rust 扩展"),
        ("force-deps", "强制重装 Python 依赖"),
        ("force-data", "强制清理生成数据缓存"),
    ):
        p.add_argument(f"--{flag}", action="store_true", help=h)
    return p


def main(argv: list[str] | None = None) -> int:
    """解析命令行参数并执行本地更新、构建与启动流程。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    opts = RunOptions(**vars(build_parser().parse_args(raw)))
    try:
        if tuple(sys.version_info[:2]) < (3, 12):
            raise LocalRunnerError("需要 Python 3.12 及以上版本。")
        return run_local(opts, raw_argv=raw)
    except LocalRunnerError as exc:
        print(f"[run_local] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
