use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::RwLock;
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;

static TEMP_SEQ: AtomicUsize = AtomicUsize::new(0);
static EXEC_IO_LOCK: RwLock<()> = RwLock::new(());

fn run_with_lock(cmd: &mut Command) -> Output {
    let _guard = EXEC_IO_LOCK.read().expect("exec lock read");
    cmd.output().expect("spawn erArk-dev")
}

fn make_temp_dir(label: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("clock")
        .as_nanos();
    let seq = TEMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let dir = env::temp_dir().join(format!(
        "erark-dev-it-{label}-{}-{nanos}-{seq}",
        std::process::id()
    ));
    fs::create_dir_all(&dir).expect("create temp dir");
    dir
}

fn cleanup_dirs(dirs: &[&Path]) {
    for dir in dirs {
        let _ = fs::remove_dir_all(dir);
    }
}

fn dev_launcher_bin_name() -> &'static str {
    if cfg!(windows) {
        "erArk-dev.exe"
    } else {
        "erArk-dev"
    }
}

fn copy_dev_launcher(dest_dir: &Path) -> PathBuf {
    let _guard = EXEC_IO_LOCK.write().expect("exec lock write");
    let src = PathBuf::from(env!("CARGO_BIN_EXE_erArk-dev"));
    let dst = dest_dir.join(dev_launcher_bin_name());
    if fs::hard_link(&src, &dst).is_err() {
        fs::copy(&src, &dst).expect("copy erArk-dev binary");
    }
    dst
}

fn create_mock_repo(root: &Path, git_is_file: bool) {
    let tools_dir = root.join("tools");
    fs::create_dir_all(&tools_dir).expect("create tools dir");
    fs::write(tools_dir.join("run_local.py"), b"print('mock run_local')\n")
        .expect("write run_local.py");
    if git_is_file {
        fs::write(root.join(".git"), b"gitdir: /tmp/mock-worktree\n").expect("write .git file");
    } else {
        fs::create_dir_all(root.join(".git")).expect("create .git dir");
    }
}

#[cfg(windows)]
fn install_mock_python(exe_path: &Path, tag: &str) {
    let _guard = EXEC_IO_LOCK.write().expect("exec lock write");
    if let Some(parent) = exe_path.parent() {
        fs::create_dir_all(parent).expect("create parent");
    }
    let src_path = exe_path.with_extension("rs");
    let src = format!(
        r#"
use std::env;
use std::process;

fn main() {{
    let args: Vec<String> = env::args().skip(1).collect();
    if args.len() == 1 && args[0] == "--version" {{
        println!("Python 3.12.0");
        return;
    }}
    let cwd = env::current_dir().unwrap();
    let argv0 = env::args().next().unwrap_or_default();
    println!("TAG={tag}");
    println!("ARGV0={{argv0}}");
    println!("CWD={{}}", cwd.display());
    println!("ARGS={{}}", args.join(" "));
    if args.iter().any(|a| a == "--fail") {{
        process::exit(42);
    }}
}}
"#
    );
    fs::write(&src_path, src).expect("write mock python rs");
    let rustc = env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
    let status = Command::new(rustc)
        .arg("--edition=2021")
        .arg("--crate-name")
        .arg("mock_python")
        .arg(&src_path)
        .arg("-o")
        .arg(exe_path)
        .status()
        .expect("invoke rustc");
    assert!(status.success(), "rustc failed to build mock python");
    let _ = fs::remove_file(&src_path);
}

#[cfg(not(windows))]
fn install_mock_python(exe_path: &Path, tag: &str) {
    let _guard = EXEC_IO_LOCK.write().expect("exec lock write");
    if let Some(parent) = exe_path.parent() {
        fs::create_dir_all(parent).expect("create parent");
    }
    let script = format!(
        r#"#!/bin/sh
if [ "$#" -eq 1 ] && [ "$1" = "--version" ]; then
    echo "Python 3.12.0"
    exit 0
fi
echo "TAG={tag}"
echo "ARGV0=$0"
echo "CWD=$(pwd)"
echo "ARGS=$*"
for arg in "$@"; do
    if [ "$arg" = "--fail" ]; then
        exit 42
    fi
done
"#
    );
    fs::write(exe_path, script).expect("write mock python");
    let mut perms = fs::metadata(exe_path).expect("meta").permissions();
    perms.set_mode(0o755);
    fs::set_permissions(exe_path, perms).expect("chmod");
}

fn venv_python_path(repo: &Path) -> PathBuf {
    if cfg!(windows) {
        repo.join(".venv").join("Scripts").join("python.exe")
    } else {
        repo.join(".venv").join("bin").join("python")
    }
}

fn path_python_name() -> &'static str {
    if cfg!(windows) {
        "python3.12.exe"
    } else {
        "python3.12"
    }
}

#[test]
fn dev_launcher_prefers_venv_sets_repo_cwd_and_forwards_args_verbatim() {
    let repo = make_temp_dir("venv-repo");
    let outside = make_temp_dir("venv-outside");
    let path_bin = make_temp_dir("venv-path");

    create_mock_repo(&repo, false);
    let launcher = copy_dev_launcher(&repo);
    install_mock_python(&venv_python_path(&repo), "VENV");
    install_mock_python(&path_bin.join(path_python_name()), "PATH");

    let output = run_with_lock(
        Command::new(&launcher)
            .current_dir(&outside)
            .env("PATH", &path_bin)
            .env_remove("ERARK_DEV_PYTHON")
            .env_remove("VIRTUAL_ENV")
            .args(["--no-pull", "--no-launch", "--debug"]),
    );

    assert!(
        output.status.success(),
        "erArk-dev failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );

    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(stdout.contains("TAG=VENV"), "stdout={stdout}");
    let cwd_line = stdout
        .lines()
        .find_map(|line| line.strip_prefix("CWD="))
        .expect("CWD line");
    assert_eq!(
        fs::canonicalize(cwd_line).expect("canon cwd"),
        fs::canonicalize(&repo).expect("canon repo")
    );
    let args_line = stdout
        .lines()
        .find_map(|line| line.strip_prefix("ARGS="))
        .expect("ARGS line");
    assert!(args_line.contains("run_local.py"), "args_line={args_line}");
    assert!(
        args_line.ends_with("--no-pull --no-launch --debug"),
        "args_line={args_line}"
    );

    cleanup_dirs(&[&repo, &outside, &path_bin]);
}

#[test]
fn dev_launcher_outside_repo_finds_git_worktree_via_cwd_and_falls_back_to_path() {
    let worktree = make_temp_dir("wt-repo");
    let wt_sub = worktree.join("Script").join("Core");
    fs::create_dir_all(&wt_sub).expect("wt_sub");
    let launcher_dir = make_temp_dir("wt-launcher");
    let path_bin = make_temp_dir("wt-path");

    create_mock_repo(&worktree, true);
    let launcher = copy_dev_launcher(&launcher_dir);
    install_mock_python(&path_bin.join(path_python_name()), "PATH_FALLBACK");

    let output = run_with_lock(
        Command::new(&launcher)
            .current_dir(&wt_sub)
            .env("PATH", &path_bin)
            .env_remove("ERARK_DEV_PYTHON")
            .env_remove("VIRTUAL_ENV")
            .arg("--no-pull"),
    );

    assert!(
        output.status.success(),
        "erArk-dev failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );

    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(stdout.contains("TAG=PATH_FALLBACK"), "stdout={stdout}");
    let cwd_line = stdout
        .lines()
        .find_map(|line| line.strip_prefix("CWD="))
        .expect("CWD line");
    assert_eq!(
        fs::canonicalize(cwd_line).expect("canon cwd"),
        fs::canonicalize(&worktree).expect("canon worktree")
    );
    assert!(stdout.contains("--no-pull"), "stdout={stdout}");

    cleanup_dirs(&[&worktree, &launcher_dir, &path_bin]);
}

#[test]
fn dev_launcher_propagates_nonzero_exit_code_without_pausing() {
    let repo = make_temp_dir("exit-repo");
    create_mock_repo(&repo, false);
    let launcher = copy_dev_launcher(&repo);
    install_mock_python(&venv_python_path(&repo), "EXIT_TEST");

    let output = run_with_lock(
        Command::new(&launcher)
            .current_dir(&repo)
            .env_remove("ERARK_DEV_PYTHON")
            .env_remove("VIRTUAL_ENV")
            .arg("--fail"),
    );

    assert_eq!(output.status.code(), Some(42));
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(!stderr.contains("Press Enter"), "stderr={stderr}");

    cleanup_dirs(&[&repo]);
}

#[test]
fn dev_launcher_reports_missing_repo_root_with_clear_stderr() {
    let outside = make_temp_dir("no-repo");
    let launcher = copy_dev_launcher(&outside);

    let output = run_with_lock(
        Command::new(&launcher)
            .current_dir(&outside)
            .env_remove("ERARK_DEV_PYTHON"),
    );

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("[erArk-dev]"), "stderr={stderr}");
    assert!(stderr.contains("run_local.py"), "stderr={stderr}");

    cleanup_dirs(&[&outside]);
}

#[cfg(unix)]
#[test]
fn dev_launcher_invokes_symlinked_venv_python_without_dereferencing() {
    use std::os::unix::fs::symlink;

    let repo = make_temp_dir("sym-repo");
    let real_bin = make_temp_dir("sym-real");
    create_mock_repo(&repo, false);
    let launcher = copy_dev_launcher(&repo);

    let real_py = real_bin.join("python3.12");
    install_mock_python(&real_py, "SYMLINK_VENV");

    let venv_py = venv_python_path(&repo);
    fs::create_dir_all(venv_py.parent().unwrap()).expect("venv bin");
    symlink(&real_py, &venv_py).expect("symlink venv python");

    let output = run_with_lock(
        Command::new(&launcher)
            .current_dir(&repo)
            .env_remove("ERARK_DEV_PYTHON")
            .env_remove("VIRTUAL_ENV")
            .arg("--no-launch"),
    );

    assert!(
        output.status.success(),
        "erArk-dev failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );

    let stdout = String::from_utf8_lossy(&output.stdout);
    let argv0 = stdout
        .lines()
        .find_map(|line| line.strip_prefix("ARGV0="))
        .expect("ARGV0 line");
    assert_eq!(PathBuf::from(argv0), venv_py);
    assert_ne!(PathBuf::from(argv0), real_py);

    cleanup_dirs(&[&repo, &real_bin]);
}
