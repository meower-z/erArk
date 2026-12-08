use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;

fn make_temp_dir(label: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("clock")
        .as_nanos();
    let dir = env::temp_dir().join(format!(
        "erark-launcher-it-{label}-{}-{nanos}",
        std::process::id()
    ));
    fs::create_dir_all(&dir).expect("create temp dir");
    dir
}

#[cfg(windows)]
fn build_windows_mock_python(runtime_dir: &Path) {
    let src_path = runtime_dir.join("mock_python.rs");
    let exe_path = runtime_dir.join("python.exe");
    let src = r#"
use std::env;
use std::process;

fn main() {
    let cwd = env::current_dir().unwrap();
    println!("CWD={}", cwd.display());
    println!("ERARK_REQUIRE_RUST={}", env::var("ERARK_REQUIRE_RUST").unwrap_or_default());
    println!("PYTHONHOME={}", env::var("PYTHONHOME").unwrap_or_else(|_| "__UNSET__".to_string()));
    println!("PYTHONPATH={}", env::var("PYTHONPATH").unwrap_or_else(|_| "__UNSET__".to_string()));
    println!("PYTHONUTF8={}", env::var("PYTHONUTF8").unwrap_or_default());
    println!("PYTHONNOUSERSITE={}", env::var("PYTHONNOUSERSITE").unwrap_or_default());
    let args: Vec<String> = env::args().skip(1).collect();
    println!("ARGS={}", args.join(" "));
    if args.iter().any(|a| a == "--fail") {
        process::exit(42);
    }
}
"#;
    fs::write(&src_path, src).expect("write mock_python.rs");
    let rustc = env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
    let status = Command::new(rustc)
        .arg("--edition=2021")
        .arg(&src_path)
        .arg("-o")
        .arg(&exe_path)
        .status()
        .expect("invoke rustc for mock python.exe");
    assert!(status.success(), "rustc failed to build mock python.exe");
    fs::copy(&exe_path, runtime_dir.join("pythonw.exe")).expect("copy pythonw.exe");
    let _ = fs::remove_file(&src_path);
}

fn setup_temp_bundle(label: &str) -> (PathBuf, PathBuf, PathBuf) {
    let root = make_temp_dir(label);
    let outside = make_temp_dir(&format!("{label}-outside"));
    let launcher_src = PathBuf::from(env!("CARGO_BIN_EXE_erArk"));
    let launcher_name = if cfg!(windows) { "erArk.exe" } else { "erArk" };
    let launcher_dst = root.join(launcher_name);
    fs::copy(&launcher_src, &launcher_dst).expect("copy launcher binary");

    let runtime_dir = root.join("runtime").join("python");
    #[cfg(windows)]
    {
        fs::create_dir_all(&runtime_dir).expect("create runtime dir");
        build_windows_mock_python(&runtime_dir);
    }
    #[cfg(not(windows))]
    {
        let bin_dir = runtime_dir.join("bin");
        fs::create_dir_all(&bin_dir).expect("create bin dir");
        let mock_py = bin_dir.join("python3");
        let script = r#"#!/bin/sh
echo "CWD=$(pwd)"
echo "ERARK_REQUIRE_RUST=$ERARK_REQUIRE_RUST"
echo "PYTHONHOME=${PYTHONHOME-__UNSET__}"
echo "PYTHONPATH=${PYTHONPATH-__UNSET__}"
echo "PYTHONUTF8=$PYTHONUTF8"
echo "PYTHONNOUSERSITE=$PYTHONNOUSERSITE"
echo "ARGS=$*"
for arg in "$@"; do
    if [ "$arg" = "--fail" ]; then
        exit 42
    fi
done
"#;
        fs::write(&mock_py, script).expect("write mock python3");
        let mut perms = fs::metadata(&mock_py).expect("meta").permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&mock_py, perms).expect("chmod");
    }

    fs::write(root.join("game.py"), b"print('game entry')\n").expect("write game.py");
    (root, outside, launcher_dst)
}

fn cleanup_dirs(dirs: &[&Path]) {
    for dir in dirs {
        let _ = fs::remove_dir_all(dir);
    }
}

#[test]
fn launcher_runs_game_entry_with_clean_env_and_bundle_cwd() {
    let (root, outside, launcher) = setup_temp_bundle("default");
    let expected_root = fs::canonicalize(&root).expect("canonical root");

    let output = Command::new(&launcher)
        .current_dir(&outside)
        .env("ERARK_LAUNCHER_CONSOLE", "1")
        .env("ERARK_LAUNCHER_NO_DIALOG", "1")
        .env("PYTHONHOME", "/nonexistent/pythonhome")
        .env("PYTHONPATH", "/nonexistent/pythonpath")
        .env_remove("ERARK_REQUIRE_RUST")
        .arg("--")
        .arg("hello")
        .output()
        .expect("run launcher");

    assert!(
        output.status.success(),
        "launcher failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    let cwd_line = stdout
        .lines()
        .find_map(|line| line.strip_prefix("CWD="))
        .expect("CWD line");
    assert_eq!(
        fs::canonicalize(cwd_line).expect("canonical cwd"),
        expected_root
    );
    assert!(stdout.contains("ERARK_REQUIRE_RUST=1"), "stdout={stdout}");
    assert!(stdout.contains("PYTHONHOME=__UNSET__"), "stdout={stdout}");
    assert!(stdout.contains("PYTHONPATH=__UNSET__"), "stdout={stdout}");
    assert!(stdout.contains("PYTHONUTF8=1"), "stdout={stdout}");
    assert!(stdout.contains("PYTHONNOUSERSITE=1"), "stdout={stdout}");
    assert!(stdout.contains("game.py"), "stdout={stdout}");
    assert!(stdout.contains("hello"), "stdout={stdout}");

    cleanup_dirs(&[&root, &outside]);
}

#[test]
fn launcher_python_passthrough_and_nonzero_exit() {
    let (root, outside, launcher) = setup_temp_bundle("passthrough");

    let output = Command::new(&launcher)
        .current_dir(&outside)
        .env("ERARK_LAUNCHER_NO_DIALOG", "1")
        .env_remove("ERARK_REQUIRE_RUST")
        .args(["--python", "-c", "probe_token"])
        .output()
        .expect("run passthrough");

    assert!(
        output.status.success(),
        "passthrough failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(stdout.contains("ERARK_REQUIRE_RUST=1"), "stdout={stdout}");
    assert!(stdout.contains("ARGS=-c probe_token"), "stdout={stdout}");
    assert!(!stdout.contains("game.py"), "stdout={stdout}");

    let fail_output = Command::new(&launcher)
        .current_dir(&outside)
        .env("ERARK_LAUNCHER_NO_DIALOG", "1")
        .args(["--python", "--fail"])
        .output()
        .expect("run failing passthrough");

    assert_eq!(fail_output.status.code(), Some(42));

    cleanup_dirs(&[&root, &outside]);
}
