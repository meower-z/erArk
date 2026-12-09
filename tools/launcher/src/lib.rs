pub mod dev;

use std::env;
use std::error::Error;
use std::ffi::{OsStr, OsString};
use std::fmt;
use std::fs::{self, OpenOptions};
#[cfg(windows)]
use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const ENV_REMOVE_KEYS: &[&str] = &[
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "TCL_LIBRARY",
    "TK_LIBRARY",
];

const ERROR_LOG_NAME: &str = "launcher_error.log";
#[cfg(windows)]
const ERROR_TAIL_BYTES: usize = 4096;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LaunchMode {
    Gui,
    Console,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LaunchTarget {
    GameEntry(PathBuf),
    PythonPassThrough,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaunchPlan {
    pub bundle_root: PathBuf,
    pub runtime_dir: PathBuf,
    pub python_exe: PathBuf,
    pub target: LaunchTarget,
    pub mode: LaunchMode,
    pub args: Vec<OsString>,
    pub env_set: Vec<(OsString, OsString)>,
    pub env_remove: Vec<OsString>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LaunchError {
    MissingRuntime(PathBuf),
    MissingEntry(PathBuf),
    SpawnFailed {
        path: PathBuf,
        detail: String,
    },
    NonZeroExit {
        code: i32,
        log_path: Option<PathBuf>,
        detail: String,
    },
}

impl LaunchError {
    pub fn exit_code(&self) -> i32 {
        match self {
            LaunchError::NonZeroExit { code, .. } if *code != 0 => *code,
            _ => 1,
        }
    }
}

impl fmt::Display for LaunchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            LaunchError::MissingRuntime(dir) => write!(
                f,
                "Bundled Python runtime was not found under '{}'. Please re-extract the complete erArk archive.",
                dir.display()
            ),
            LaunchError::MissingEntry(entry) => write!(
                f,
                "Game entry script '{}' was not found. Please keep erArk next to game.py.",
                entry.display()
            ),
            LaunchError::SpawnFailed { path, detail } => write!(
                f,
                "Failed to start '{}': {}",
                path.display(),
                detail
            ),
            LaunchError::NonZeroExit {
                code,
                log_path,
                detail,
            } => {
                write!(f, "erArk exited with status code {code}.")?;
                if let Some(log) = log_path {
                    write!(f, "\nError log: {}", log.display())?;
                }
                if !detail.trim().is_empty() {
                    write!(f, "\n\n{}", detail.trim())?;
                }
                Ok(())
            }
        }
    }
}

impl Error for LaunchError {}

pub fn is_truthy_env(value: Option<&OsStr>) -> bool {
    let Some(raw) = value else {
        return false;
    };
    matches!(
        raw.to_string_lossy().trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

pub fn parse_launcher_args(
    raw_args: &[OsString],
    env_console: bool,
) -> (LaunchMode, bool, Vec<OsString>) {
    let mut mode = if env_console {
        LaunchMode::Console
    } else {
        LaunchMode::Gui
    };
    let mut python_passthrough = false;
    let mut forwarded = Vec::new();
    let mut iter = raw_args.iter();
    while let Some(arg) = iter.next() {
        if arg == "--console" {
            mode = LaunchMode::Console;
        } else if arg == "--python" {
            mode = LaunchMode::Console;
            python_passthrough = true;
            forwarded.extend(iter.cloned());
            break;
        } else if arg == "--" {
            forwarded.extend(iter.cloned());
            break;
        } else {
            forwarded.push(arg.clone());
        }
    }
    (mode, python_passthrough, forwarded)
}

pub fn resolve_python_exe(runtime_dir: &Path, mode: LaunchMode) -> Option<PathBuf> {
    let candidates: &[&str] = if cfg!(windows) {
        match mode {
            LaunchMode::Gui => &["pythonw.exe", "python.exe"],
            LaunchMode::Console => &["python.exe", "pythonw.exe"],
        }
    } else {
        &["bin/python3", "bin/python", "python3", "python"]
    };

    for rel in candidates {
        let candidate = runtime_dir.join(rel);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

fn find_tcl_or_tk(search_roots: &[PathBuf], preferred: &str, prefix: &str, marker: &str) -> Option<PathBuf> {
    for root in search_roots {
        let exact = root.join(preferred);
        if exact.join(marker).is_file() {
            return Some(exact);
        }
    }
    for root in search_roots {
        let Ok(entries) = fs::read_dir(root) else {
            continue;
        };
        let mut matches = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            if name.starts_with(prefix) && path.join(marker).is_file() {
                matches.push(path);
            }
        }
        matches.sort();
        if let Some(found) = matches.into_iter().next() {
            return Some(found);
        }
    }
    None
}

pub fn find_tcl_tk_dirs(runtime_dir: &Path) -> (Option<PathBuf>, Option<PathBuf>) {
    let search_roots = [runtime_dir.join("tcl"), runtime_dir.join("lib")];
    let tcl_dir = find_tcl_or_tk(&search_roots, "tcl8.6", "tcl", "init.tcl");
    let tk_dir = find_tcl_or_tk(&search_roots, "tk8.6", "tk", "tk.tcl");
    (tcl_dir, tk_dir)
}

fn build_runtime_path(runtime_dir: &Path, existing_path: Option<OsString>) -> Option<OsString> {
    let mut entries = vec![runtime_dir.to_path_buf()];
    if cfg!(windows) {
        let library_bin = runtime_dir.join("Library").join("bin");
        if library_bin.is_dir() {
            entries.push(library_bin);
        }
    } else {
        let unix_bin = runtime_dir.join("bin");
        if unix_bin.is_dir() {
            entries.push(unix_bin);
        }
    }
    if let Some(existing) = existing_path {
        entries.extend(env::split_paths(&existing));
    }
    env::join_paths(entries).ok()
}

pub fn build_launch_plan(
    bundle_root: &Path,
    raw_args: &[OsString],
    existing_env: &dyn Fn(&str) -> Option<OsString>,
) -> Result<LaunchPlan, LaunchError> {
    let runtime_dir = bundle_root.join("runtime").join("python");
    let env_console = is_truthy_env(existing_env("ERARK_LAUNCHER_CONSOLE").as_deref());
    let (mode, python_passthrough, forwarded) = parse_launcher_args(raw_args, env_console);

    let python_exe = resolve_python_exe(&runtime_dir, mode)
        .ok_or_else(|| LaunchError::MissingRuntime(runtime_dir.clone()))?;

    let (target, args) = if python_passthrough {
        (LaunchTarget::PythonPassThrough, forwarded)
    } else {
        let entry = bundle_root.join("game.py");
        if !entry.is_file() {
            return Err(LaunchError::MissingEntry(entry));
        }
        let mut child_args = Vec::with_capacity(forwarded.len() + 1);
        child_args.push(entry.clone().into_os_string());
        child_args.extend(forwarded);
        (LaunchTarget::GameEntry(entry), child_args)
    };

    let env_remove = ENV_REMOVE_KEYS.iter().map(OsString::from).collect();
    let mut env_set = Vec::new();

    let keep_require_rust = existing_env("ERARK_REQUIRE_RUST")
        .map(|val| !val.to_string_lossy().trim().is_empty())
        .unwrap_or(false);
    if !keep_require_rust {
        env_set.push((OsString::from("ERARK_REQUIRE_RUST"), OsString::from("1")));
    }

    env_set.push((OsString::from("PYTHONUTF8"), OsString::from("1")));
    env_set.push((OsString::from("PYTHONIOENCODING"), OsString::from("utf-8")));
    env_set.push((OsString::from("PYTHONNOUSERSITE"), OsString::from("1")));

    let (tcl_dir, tk_dir) = find_tcl_tk_dirs(&runtime_dir);
    if let Some(tcl) = tcl_dir {
        env_set.push((OsString::from("TCL_LIBRARY"), tcl.into_os_string()));
    }
    if let Some(tk) = tk_dir {
        env_set.push((OsString::from("TK_LIBRARY"), tk.into_os_string()));
    }
    if let Some(joined_path) = build_runtime_path(&runtime_dir, existing_env("PATH")) {
        env_set.push((OsString::from("PATH"), joined_path));
    }

    Ok(LaunchPlan {
        bundle_root: bundle_root.to_path_buf(),
        runtime_dir,
        python_exe,
        target,
        mode,
        args,
        env_set,
        env_remove,
    })
}

#[cfg(windows)]
fn read_tail(path: &Path, max_bytes: usize) -> String {
    let Ok(bytes) = fs::read(path) else {
        return String::new();
    };
    let slice = if bytes.len() > max_bytes {
        &bytes[bytes.len() - max_bytes..]
    } else {
        &bytes[..]
    };
    String::from_utf8_lossy(slice).into_owned()
}

pub fn run_launch_plan(plan: &LaunchPlan) -> Result<(), LaunchError> {
    let mut cmd = Command::new(&plan.python_exe);
    cmd.current_dir(&plan.bundle_root);
    cmd.args(&plan.args);
    for key in &plan.env_remove {
        cmd.env_remove(key);
    }
    for (key, val) in &plan.env_set {
        cmd.env(key, val);
    }

    #[cfg(windows)]
    if plan.mode == LaunchMode::Gui {
        let log_path = plan.bundle_root.join(ERROR_LOG_NAME);
        let log_file = File::create(&log_path).map_err(|err| LaunchError::SpawnFailed {
            path: log_path.clone(),
            detail: format!("failed to create error log: {err}"),
        })?;
        cmd.stdin(Stdio::null());
        cmd.stdout(Stdio::null());
        cmd.stderr(Stdio::from(log_file));
        cmd.creation_flags(CREATE_NO_WINDOW);

        let status = cmd.status().map_err(|err| LaunchError::SpawnFailed {
            path: plan.python_exe.clone(),
            detail: err.to_string(),
        })?;
        if status.success() {
            if let Ok(meta) = fs::metadata(&log_path) {
                if meta.len() == 0 {
                    let _ = fs::remove_file(&log_path);
                }
            }
            return Ok(());
        }
        let detail = read_tail(&log_path, ERROR_TAIL_BYTES);
        return Err(LaunchError::NonZeroExit {
            code: status.code().unwrap_or(1),
            log_path: Some(log_path),
            detail,
        });
    }

    cmd.stdin(Stdio::inherit());
    cmd.stdout(Stdio::inherit());
    cmd.stderr(Stdio::inherit());

    let status = cmd.status().map_err(|err| LaunchError::SpawnFailed {
        path: plan.python_exe.clone(),
        detail: err.to_string(),
    })?;
    if status.success() {
        return Ok(());
    }
    Err(LaunchError::NonZeroExit {
        code: status.code().unwrap_or(1),
        log_path: None,
        detail: String::new(),
    })
}

pub fn write_error_log(bundle_root: &Path, error: &LaunchError) -> Option<PathBuf> {
    if let LaunchError::NonZeroExit {
        log_path: Some(existing),
        ..
    } = error
    {
        if existing.is_file() {
            return Some(existing.clone());
        }
    }
    let log_path = bundle_root.join(ERROR_LOG_NAME);
    let mut file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&log_path)
        .ok()?;
    let _ = writeln!(file, "{error}");
    Some(log_path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let dir = env::temp_dir().join(format!(
            "erark-launcher-unit-{label}-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    fn create_mock_runtime(bundle_root: &Path) -> PathBuf {
        let runtime_dir = bundle_root.join("runtime").join("python");
        if cfg!(windows) {
            fs::create_dir_all(&runtime_dir).expect("create runtime");
            fs::write(runtime_dir.join("pythonw.exe"), b"").expect("pythonw");
            fs::write(runtime_dir.join("python.exe"), b"").expect("python");
        } else {
            let bin_dir = runtime_dir.join("bin");
            fs::create_dir_all(&bin_dir).expect("create bin");
            fs::write(bin_dir.join("python3"), b"").expect("python3");
        }
        runtime_dir
    }

    fn env_lookup(map: HashMap<&str, &str>) -> impl Fn(&str) -> Option<OsString> {
        let owned: HashMap<String, OsString> = map
            .into_iter()
            .map(|(k, v)| (k.to_string(), OsString::from(v)))
            .collect();
        move |key: &str| owned.get(key).cloned()
    }

    #[test]
    fn parse_args_default_and_flags() {
        let (mode, passthrough, args) = parse_launcher_args(&[], false);
        assert_eq!(mode, LaunchMode::Gui);
        assert!(!passthrough);
        assert!(args.is_empty());

        let (mode, passthrough, args) = parse_launcher_args(&[], true);
        assert_eq!(mode, LaunchMode::Console);
        assert!(!passthrough);
        assert!(args.is_empty());

        let raw: Vec<OsString> = ["--console", "--", "--python", "arg1"]
            .into_iter()
            .map(OsString::from)
            .collect();
        let (mode, passthrough, args) = parse_launcher_args(&raw, false);
        assert_eq!(mode, LaunchMode::Console);
        assert!(!passthrough);
        assert_eq!(
            args,
            vec![OsString::from("--python"), OsString::from("arg1")]
        );

        let raw: Vec<OsString> = ["--python", "-c", "print(1)", "--console"]
            .into_iter()
            .map(OsString::from)
            .collect();
        let (mode, passthrough, args) = parse_launcher_args(&raw, false);
        assert_eq!(mode, LaunchMode::Console);
        assert!(passthrough);
        assert_eq!(
            args,
            vec![
                OsString::from("-c"),
                OsString::from("print(1)"),
                OsString::from("--console"),
            ]
        );
    }

    #[test]
    fn build_plan_sets_isolated_env_and_discovers_tcl_tk() {
        let root = make_temp_dir("plan");
        let runtime_dir = create_mock_runtime(&root);
        fs::write(root.join("game.py"), b"print('ok')\n").expect("game.py");
        let tcl_dir = runtime_dir.join("tcl").join("tcl8.6");
        let tk_dir = runtime_dir.join("tcl").join("tk8.6");
        fs::create_dir_all(&tcl_dir).expect("tcl dir");
        fs::create_dir_all(&tk_dir).expect("tk dir");
        fs::write(tcl_dir.join("init.tcl"), b"").expect("init.tcl");
        fs::write(tk_dir.join("tk.tcl"), b"").expect("tk.tcl");

        let lookup = env_lookup(HashMap::from([("PATH", "/usr/bin")]));
        let plan = build_launch_plan(&root, &[], &lookup).expect("plan");

        assert_eq!(plan.bundle_root, root);
        assert_eq!(plan.mode, LaunchMode::Gui);
        assert_eq!(plan.target, LaunchTarget::GameEntry(root.join("game.py")));
        assert_eq!(plan.args, vec![root.join("game.py").into_os_string()]);
        assert!(plan.env_remove.contains(&OsString::from("PYTHONHOME")));
        assert!(plan.env_remove.contains(&OsString::from("PYTHONPATH")));
        assert!(plan.env_remove.contains(&OsString::from("TCL_LIBRARY")));
        assert!(plan.env_remove.contains(&OsString::from("TK_LIBRARY")));

        let env_map: HashMap<&OsStr, &OsStr> = plan
            .env_set
            .iter()
            .map(|(k, v)| (k.as_os_str(), v.as_os_str()))
            .collect();
        assert_eq!(env_map.get(OsStr::new("ERARK_REQUIRE_RUST")), Some(&OsStr::new("1")));
        assert_eq!(env_map.get(OsStr::new("PYTHONUTF8")), Some(&OsStr::new("1")));
        assert_eq!(env_map.get(OsStr::new("PYTHONIOENCODING")), Some(&OsStr::new("utf-8")));
        assert_eq!(env_map.get(OsStr::new("PYTHONNOUSERSITE")), Some(&OsStr::new("1")));
        assert_eq!(env_map.get(OsStr::new("TCL_LIBRARY")), Some(&tcl_dir.as_os_str()));
        assert_eq!(env_map.get(OsStr::new("TK_LIBRARY")), Some(&tk_dir.as_os_str()));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn build_plan_respects_existing_erark_require_rust() {
        let root = make_temp_dir("keep-rust-env");
        create_mock_runtime(&root);
        fs::write(root.join("game.py"), b"").expect("game.py");

        let lookup = env_lookup(HashMap::from([("ERARK_REQUIRE_RUST", "0")]));
        let plan = build_launch_plan(&root, &[], &lookup).expect("plan");
        assert!(!plan
            .env_set
            .iter()
            .any(|(k, _)| k == OsStr::new("ERARK_REQUIRE_RUST")));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn build_plan_errors_on_missing_runtime_or_entry() {
        let root = make_temp_dir("missing");
        let empty = env_lookup(HashMap::new());
        let err = build_launch_plan(&root, &[], &empty).unwrap_err();
        assert!(matches!(err, LaunchError::MissingRuntime(_)));

        create_mock_runtime(&root);
        let err = build_launch_plan(&root, &[], &empty).unwrap_err();
        assert!(matches!(err, LaunchError::MissingEntry(_)));

        let passthrough_args = [OsString::from("--python"), OsString::from("-V")];
        let plan = build_launch_plan(&root, &passthrough_args, &empty).expect("passthrough");
        assert_eq!(plan.target, LaunchTarget::PythonPassThrough);
        assert_eq!(plan.mode, LaunchMode::Console);
        assert_eq!(plan.args, vec![OsString::from("-V")]);

        let _ = fs::remove_dir_all(&root);
    }
}
