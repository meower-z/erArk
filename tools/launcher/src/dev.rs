use std::env;
use std::error::Error;
use std::ffi::{OsStr, OsString};
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
#[cfg(unix)]
use std::os::unix::process::ExitStatusExt;

pub const ENV_DEV_PYTHON: &str = "ERARK_DEV_PYTHON";
pub const ENV_DEV_NO_PAUSE: &str = "ERARK_DEV_NO_PAUSE";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PythonCommand {
    pub program: PathBuf,
    pub prefix_args: Vec<OsString>,
}

impl PythonCommand {
    pub fn new(program: PathBuf) -> Self {
        Self {
            program,
            prefix_args: Vec::new(),
        }
    }

    pub fn with_prefix_args<I, S>(program: PathBuf, prefix_args: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<OsString>,
    {
        Self {
            program,
            prefix_args: prefix_args.into_iter().map(Into::into).collect(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DevLaunchPlan {
    pub repo_root: PathBuf,
    pub python: PythonCommand,
    pub script: PathBuf,
    pub args: Vec<OsString>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ConsolePauseContext {
    pub is_windows: bool,
    pub owns_console: bool,
    pub stdin_is_console: bool,
    pub no_pause_env: bool,
}

impl ConsolePauseContext {
    pub fn should_pause_on_failure(&self) -> bool {
        self.is_windows && self.owns_console && self.stdin_is_console && !self.no_pause_env
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DevLaunchError {
    RepoRootNotFound {
        exe_path: Option<PathBuf>,
        cwd: Option<PathBuf>,
    },
    ConfiguredPythonNotFound {
        configured: OsString,
    },
    PythonNotFound,
    SpawnFailed {
        program: PathBuf,
        detail: String,
    },
    NonZeroExit {
        code: i32,
    },
}

impl DevLaunchError {
    pub fn exit_code(&self) -> i32 {
        match self {
            DevLaunchError::NonZeroExit { code } if *code != 0 => *code,
            _ => 1,
        }
    }

    pub fn is_child_exit(&self) -> bool {
        matches!(self, DevLaunchError::NonZeroExit { .. })
    }
}

impl fmt::Display for DevLaunchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            DevLaunchError::RepoRootNotFound { exe_path, cwd } => {
                write!(
                    f,
                    "Could not locate an erArk git repository containing tools/run_local.py"
                )?;
                if let Some(exe) = exe_path {
                    write!(f, " (exe: {})", exe.display())?;
                }
                if let Some(dir) = cwd {
                    write!(f, " (cwd: {})", dir.display())?;
                }
                write!(f, ".")
            }
            DevLaunchError::ConfiguredPythonNotFound { configured } => write!(
                f,
                "{ENV_DEV_PYTHON}='{}' was not found.",
                configured.to_string_lossy()
            ),
            DevLaunchError::PythonNotFound => write!(
                f,
                "Could not find a usable Python interpreter (.venv, venv, VIRTUAL_ENV, or PATH). \
                 Install Python 3.12+ or set {ENV_DEV_PYTHON}."
            ),
            DevLaunchError::SpawnFailed { program, detail } => write!(
                f,
                "Failed to start '{}': {detail}",
                program.display()
            ),
            DevLaunchError::NonZeroExit { code } => {
                write!(f, "tools/run_local.py exited with status code {code}.")
            }
        }
    }
}

impl Error for DevLaunchError {}

pub fn is_repo_root(dir: &Path) -> bool {
    dir.join("tools").join("run_local.py").is_file() && dir.join(".git").exists()
}

fn find_repo_root_in_ancestors(start: &Path) -> Option<PathBuf> {
    if start.as_os_str().is_empty() {
        return None;
    }
    for dir in start.ancestors() {
        if is_repo_root(dir) {
            return Some(dir.to_path_buf());
        }
    }
    None
}

fn strip_windows_verbatim_prefix(path: PathBuf) -> PathBuf {
    let Some(text) = path.to_str() else {
        return path;
    };
    if let Some(unc) = text.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{unc}"));
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        let bytes = rest.as_bytes();
        if bytes.len() >= 3
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && (bytes[2] == b'\\' || bytes[2] == b'/')
        {
            return PathBuf::from(rest);
        }
    }
    path
}

fn absolutize_without_deref(path: &Path, base_dir: Option<&Path>) -> PathBuf {
    if path.is_absolute() {
        return path.to_path_buf();
    }
    match base_dir {
        Some(base) if !base.as_os_str().is_empty() => base.join(path),
        _ => path.to_path_buf(),
    }
}

fn join_components(root: &Path, parts: &[&str]) -> PathBuf {
    let mut path = root.to_path_buf();
    for part in parts {
        path.push(part);
    }
    path
}

pub fn resolve_repo_root(
    exe_path: Option<&Path>,
    cwd: Option<&Path>,
) -> Result<PathBuf, DevLaunchError> {
    if let Some(exe) = exe_path {
        let abs_exe = absolutize_without_deref(exe, cwd);
        let exe_parent = abs_exe.parent();
        if let Some(parent) = exe_parent {
            if let Some(root) = find_repo_root_in_ancestors(parent) {
                return Ok(root);
            }
        }
        if let Ok(canonical) = fs::canonicalize(&abs_exe) {
            let canonical = strip_windows_verbatim_prefix(canonical);
            if let Some(canon_parent) = canonical.parent() {
                if exe_parent != Some(canon_parent) {
                    if let Some(root) = find_repo_root_in_ancestors(canon_parent) {
                        return Ok(root);
                    }
                }
            }
        }
    }

    if let Some(dir) = cwd {
        if let Some(root) = find_repo_root_in_ancestors(dir) {
            return Ok(root);
        }
    }

    Err(DevLaunchError::RepoRootNotFound {
        exe_path: exe_path.map(Path::to_path_buf),
        cwd: cwd.map(Path::to_path_buf),
    })
}

fn non_empty_env(env_lookup: &dyn Fn(&str) -> Option<OsString>, key: &str) -> Option<OsString> {
    let val = env_lookup(key)?;
    if val.to_string_lossy().trim().is_empty() {
        None
    } else {
        Some(val)
    }
}

fn has_path_separator(raw: &OsStr) -> bool {
    let text = raw.to_string_lossy();
    text.contains('/') || text.contains('\\') || text.contains(std::path::MAIN_SEPARATOR)
}

fn is_path_candidate_usable(path: &Path, is_windows: bool) -> bool {
    if !path.is_file() {
        return false;
    }
    if is_windows {
        return true;
    }
    #[cfg(unix)]
    {
        fs::metadata(path)
            .map(|meta| meta.permissions().mode() & 0o111 != 0)
            .unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn find_in_path_env(
    name: &OsStr,
    path_env: Option<&OsStr>,
    cwd: Option<&Path>,
    is_windows: bool,
) -> Option<PathBuf> {
    let path_var = path_env?;
    let mut names = Vec::with_capacity(2);
    if is_windows {
        let lower = name.to_string_lossy().to_ascii_lowercase();
        if !lower.ends_with(".exe")
            && !lower.ends_with(".cmd")
            && !lower.ends_with(".bat")
            && !lower.ends_with(".com")
        {
            let mut with_exe = name.to_os_string();
            with_exe.push(".exe");
            names.push(with_exe);
        }
    }
    names.push(name.to_os_string());

    let dirs: Vec<PathBuf> = env::split_paths(path_var)
        .filter(|dir| !dir.as_os_str().is_empty())
        .map(|dir| absolutize_without_deref(&dir, cwd))
        .collect();

    for candidate_name in &names {
        for dir in &dirs {
            let candidate = dir.join(candidate_name);
            if is_path_candidate_usable(&candidate, is_windows) {
                return Some(candidate);
            }
        }
    }
    None
}

fn find_all_in_path_env(
    names: &[&str],
    path_env: Option<&OsStr>,
    cwd: Option<&Path>,
    is_windows: bool,
) -> Vec<PathBuf> {
    let Some(path_var) = path_env else {
        return Vec::new();
    };
    let mut found = Vec::new();
    for dir in env::split_paths(path_var) {
        if dir.as_os_str().is_empty() {
            continue;
        }
        let abs_dir = absolutize_without_deref(&dir, cwd);
        for name in names {
            let candidate = abs_dir.join(name);
            if is_path_candidate_usable(&candidate, is_windows) {
                found.push(candidate);
            }
        }
    }
    found
}

pub fn resolve_python_command(
    repo_root: &Path,
    cwd: Option<&Path>,
    is_windows: bool,
    env_lookup: &dyn Fn(&str) -> Option<OsString>,
    probe: &dyn Fn(&PythonCommand) -> bool,
) -> Result<PythonCommand, DevLaunchError> {
    let path_env = env_lookup("PATH");

    if let Some(configured) = non_empty_env(env_lookup, ENV_DEV_PYTHON) {
        if has_path_separator(&configured) {
            let path = absolutize_without_deref(Path::new(&configured), cwd);
            if is_path_candidate_usable(&path, is_windows) {
                return Ok(PythonCommand::new(path));
            }
        } else if let Some(found) =
            find_in_path_env(&configured, path_env.as_deref(), cwd, is_windows)
        {
            return Ok(PythonCommand::new(found));
        }
        return Err(DevLaunchError::ConfiguredPythonNotFound { configured });
    }

    let local_venv_candidates: &[&[&str]] = if is_windows {
        &[
            &[".venv", "Scripts", "python.exe"],
            &["venv", "Scripts", "python.exe"],
        ]
    } else {
        &[
            &[".venv", "bin", "python"],
            &[".venv", "bin", "python3"],
            &["venv", "bin", "python"],
            &["venv", "bin", "python3"],
        ]
    };
    for parts in local_venv_candidates {
        let candidate = join_components(repo_root, parts);
        if is_path_candidate_usable(&candidate, is_windows) {
            return Ok(PythonCommand::new(candidate));
        }
    }

    if let Some(venv_raw) = non_empty_env(env_lookup, "VIRTUAL_ENV") {
        let venv_root = absolutize_without_deref(Path::new(&venv_raw), cwd);
        let active_venv_candidates: &[&[&str]] = if is_windows {
            &[&["Scripts", "python.exe"]]
        } else {
            &[&["bin", "python"], &["bin", "python3"]]
        };
        for parts in active_venv_candidates {
            let candidate = join_components(&venv_root, parts);
            if is_path_candidate_usable(&candidate, is_windows) {
                return Ok(PythonCommand::new(candidate));
            }
        }
    }

    if let Some(path_var) = path_env.as_deref() {
        let dirs: Vec<PathBuf> = env::split_paths(path_var)
            .filter(|d| !d.as_os_str().is_empty())
            .map(|d| absolutize_without_deref(&d, cwd))
            .collect();
        if is_windows {
            let py_launchers = find_all_in_path_env(&["py.exe", "py"], Some(path_var), cwd, true);
            for flag in ["-3.12", "-3"] {
                for py_bin in &py_launchers {
                    let cmd = PythonCommand::with_prefix_args(py_bin.clone(), [flag]);
                    if probe(&cmd) {
                        return Ok(cmd);
                    }
                }
            }

            for name in ["python3.12.exe", "python.exe", "python3.exe"] {
                for dir in &dirs {
                    let candidate = dir.join(name);
                    if candidate.is_file() {
                        let cmd = PythonCommand::new(candidate);
                        if probe(&cmd) {
                            return Ok(cmd);
                        }
                    }
                }
            }
        } else {
            for name in ["python3.12", "python3", "python"] {
                for dir in &dirs {
                    let candidate = dir.join(name);
                    if is_path_candidate_usable(&candidate, false) {
                        let cmd = PythonCommand::new(candidate);
                        if probe(&cmd) {
                            return Ok(cmd);
                        }
                    }
                }
            }
        }
    }

    Err(DevLaunchError::PythonNotFound)
}

pub fn probe_python_command(cmd: &PythonCommand) -> bool {
    Command::new(&cmd.program)
        .args(&cmd.prefix_args)
        .arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

pub fn build_dev_launch_plan(
    exe_path: Option<&Path>,
    cwd: Option<&Path>,
    raw_args: &[OsString],
    env_lookup: &dyn Fn(&str) -> Option<OsString>,
    probe: &dyn Fn(&PythonCommand) -> bool,
) -> Result<DevLaunchPlan, DevLaunchError> {
    let repo_root = resolve_repo_root(exe_path, cwd)?;
    let python = resolve_python_command(&repo_root, cwd, cfg!(windows), env_lookup, probe)?;
    let script = repo_root.join("tools").join("run_local.py");
    Ok(DevLaunchPlan {
        repo_root,
        python,
        script,
        args: raw_args.to_vec(),
    })
}

fn exit_code_from_status(status: ExitStatus) -> i32 {
    if let Some(code) = status.code() {
        return code;
    }
    #[cfg(unix)]
    if let Some(sig) = status.signal() {
        return 128 + sig;
    }
    1
}

pub fn run_dev_launch_plan(plan: &DevLaunchPlan) -> Result<(), DevLaunchError> {
    let mut cmd = Command::new(&plan.python.program);
    cmd.current_dir(&plan.repo_root);
    cmd.args(&plan.python.prefix_args);
    cmd.arg(&plan.script);
    cmd.args(&plan.args);
    cmd.stdin(Stdio::inherit());
    cmd.stdout(Stdio::inherit());
    cmd.stderr(Stdio::inherit());

    let status = cmd.status().map_err(|err| DevLaunchError::SpawnFailed {
        program: plan.python.program.clone(),
        detail: err.to_string(),
    })?;
    if status.success() {
        return Ok(());
    }
    Err(DevLaunchError::NonZeroExit {
        code: exit_code_from_status(status),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::{SystemTime, UNIX_EPOCH};

    static TEMP_SEQ: AtomicUsize = AtomicUsize::new(0);

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let seq = TEMP_SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = env::temp_dir().join(format!(
            "erark-dev-unit-{label}-{}-{nanos}-{seq}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    fn write_file(path: &Path, content: &[u8]) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).expect("create parent");
        }
        fs::write(path, content).expect("write file");
    }

    fn write_executable(path: &Path, content: &[u8]) {
        write_file(path, content);
        #[cfg(unix)]
        {
            let mut perms = fs::metadata(path).expect("meta").permissions();
            perms.set_mode(0o755);
            fs::set_permissions(path, perms).expect("chmod");
        }
    }

    fn create_mock_repo(root: &Path, git_is_file: bool) {
        write_file(&root.join("tools").join("run_local.py"), b"print('ok')\n");
        if git_is_file {
            write_file(&root.join(".git"), b"gitdir: /tmp/worktree-meta\n");
        } else {
            fs::create_dir_all(root.join(".git")).expect("create .git dir");
        }
    }

    fn env_lookup_from(entries: Vec<(&str, OsString)>) -> impl Fn(&str) -> Option<OsString> {
        let map: HashMap<String, OsString> = entries
            .into_iter()
            .map(|(k, v)| (k.to_string(), v))
            .collect();
        move |key: &str| map.get(key).cloned()
    }

    #[test]
    fn resolve_repo_root_handles_root_subdir_outside_worktree_and_missing() {
        let repo = make_temp_dir("repo-dir");
        create_mock_repo(&repo, false);
        let subdir = repo.join("tools").join("nested");
        fs::create_dir_all(&subdir).expect("subdir");

        let exe_at_root = repo.join("erArk-dev");
        assert_eq!(
            resolve_repo_root(Some(&exe_at_root), None).unwrap(),
            repo
        );

        let exe_in_subdir = subdir.join("erArk-dev");
        assert_eq!(
            resolve_repo_root(Some(&exe_in_subdir), None).unwrap(),
            repo
        );

        let outside = make_temp_dir("outside");
        let exe_outside = outside.join("erArk-dev");
        assert_eq!(
            resolve_repo_root(Some(&exe_outside), Some(&subdir)).unwrap(),
            repo
        );

        let worktree = make_temp_dir("worktree");
        create_mock_repo(&worktree, true);
        let wt_sub = worktree.join("Script");
        fs::create_dir_all(&wt_sub).expect("wt_sub");
        assert_eq!(
            resolve_repo_root(Some(&exe_outside), Some(&wt_sub)).unwrap(),
            worktree
        );

        let missing = resolve_repo_root(Some(&exe_outside), Some(&outside)).unwrap_err();
        assert!(matches!(missing, DevLaunchError::RepoRootNotFound { .. }));
        assert_eq!(missing.exit_code(), 1);
        assert!(!missing.is_child_exit());

        let _ = fs::remove_dir_all(&repo);
        let _ = fs::remove_dir_all(&outside);
        let _ = fs::remove_dir_all(&worktree);
    }

    #[test]
    fn resolve_python_unix_priority_and_override() {
        let base = make_temp_dir("py-unix");
        let repo = base.join("repo");
        create_mock_repo(&repo, false);

        let active_venv = base.join("active_venv");
        let active_py = active_venv.join("bin").join("python");
        write_executable(&active_py, b"");

        let path_dir1 = base.join("path1");
        let path_dir2 = base.join("path2");
        let path_py3 = path_dir1.join("python3");
        let path_py312 = path_dir2.join("python3.12");
        let path_py = path_dir1.join("python");
        write_executable(&path_py3, b"");
        write_executable(&path_py312, b"");
        write_executable(&path_py, b"");
        let joined_path = env::join_paths([&path_dir1, &path_dir2]).unwrap();

        let accept_all = |_: &PythonCommand| true;

        let env_path_only = env_lookup_from(vec![("PATH", joined_path.clone())]);
        let resolved =
            resolve_python_command(&repo, None, false, &env_path_only, &accept_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(path_py312.clone()));

        let skip_py312 = |cmd: &PythonCommand| cmd.program != path_py312;
        let resolved =
            resolve_python_command(&repo, None, false, &env_path_only, &skip_py312).unwrap();
        assert_eq!(resolved, PythonCommand::new(path_py3.clone()));

        let env_with_venv = env_lookup_from(vec![
            ("PATH", joined_path.clone()),
            ("VIRTUAL_ENV", active_venv.clone().into_os_string()),
        ]);
        let resolved =
            resolve_python_command(&repo, None, false, &env_with_venv, &accept_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(active_py.clone()));

        let repo_venv_py = repo.join("venv").join("bin").join("python3");
        write_executable(&repo_venv_py, b"");
        let resolved =
            resolve_python_command(&repo, None, false, &env_with_venv, &accept_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(repo_venv_py.clone()));

        let repo_dotvenv_py = repo.join(".venv").join("bin").join("python");
        write_executable(&repo_dotvenv_py, b"");
        let resolved =
            resolve_python_command(&repo, None, false, &env_with_venv, &accept_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(repo_dotvenv_py.clone()));

        let custom_py = base.join("custom").join("python3.12");
        write_executable(&custom_py, b"");
        let env_override = env_lookup_from(vec![
            (ENV_DEV_PYTHON, custom_py.clone().into_os_string()),
            ("PATH", joined_path.clone()),
            ("VIRTUAL_ENV", active_venv.clone().into_os_string()),
        ]);
        let resolved =
            resolve_python_command(&repo, None, false, &env_override, &accept_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(custom_py));

        let env_missing_override = env_lookup_from(vec![
            (
                ENV_DEV_PYTHON,
                base.join("does-not-exist").join("python").into_os_string(),
            ),
            ("PATH", joined_path),
        ]);
        let err =
            resolve_python_command(&repo, None, false, &env_missing_override, &accept_all)
                .unwrap_err();
        assert!(matches!(
            err,
            DevLaunchError::ConfiguredPythonNotFound { .. }
        ));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn resolve_python_windows_py_launcher_and_stub_skipping() {
        let base = make_temp_dir("py-win");
        let repo = base.join("repo");
        create_mock_repo(&repo, false);

        let win_apps = base.join("WindowsApps");
        let real_bin = base.join("Python312");
        let py_dir = base.join("PyLauncher");
        let stub_python = win_apps.join("python.exe");
        let real_python = real_bin.join("python.exe");
        let py_exe = py_dir.join("py.exe");
        write_file(&stub_python, b"");
        write_file(&real_python, b"");
        write_file(&py_exe, b"");

        let path_with_py = env::join_paths([&win_apps, &py_dir, &real_bin]).unwrap();
        let lookup = env_lookup_from(vec![("PATH", path_with_py.clone())]);

        let probe_312 = |cmd: &PythonCommand| {
            cmd.program == py_exe && cmd.prefix_args == vec![OsString::from("-3.12")]
        };
        let resolved = resolve_python_command(&repo, None, true, &lookup, &probe_312).unwrap();
        assert_eq!(
            resolved,
            PythonCommand::with_prefix_args(py_exe.clone(), ["-3.12"])
        );

        let probe_3_only = |cmd: &PythonCommand| {
            cmd.program == py_exe && cmd.prefix_args == vec![OsString::from("-3")]
        };
        let resolved = resolve_python_command(&repo, None, true, &lookup, &probe_3_only).unwrap();
        assert_eq!(
            resolved,
            PythonCommand::with_prefix_args(py_exe.clone(), ["-3"])
        );

        let probe_skip_stub = |cmd: &PythonCommand| cmd.program == real_python;
        let resolved =
            resolve_python_command(&repo, None, true, &lookup, &probe_skip_stub).unwrap();
        assert_eq!(resolved, PythonCommand::new(real_python.clone()));

        let reject_all = |_: &PythonCommand| false;
        let err = resolve_python_command(&repo, None, true, &lookup, &reject_all).unwrap_err();
        assert_eq!(err, DevLaunchError::PythonNotFound);

        let active_venv = base.join("win_venv");
        let active_py = active_venv.join("Scripts").join("python.exe");
        write_file(&active_py, b"");
        let lookup_venv = env_lookup_from(vec![
            ("PATH", path_with_py),
            ("VIRTUAL_ENV", active_venv.into_os_string()),
        ]);
        let resolved =
            resolve_python_command(&repo, None, true, &lookup_venv, &reject_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(active_py));

        let repo_venv = repo.join(".venv").join("Scripts").join("python.exe");
        write_file(&repo_venv, b"");
        let resolved =
            resolve_python_command(&repo, None, true, &lookup_venv, &reject_all).unwrap();
        assert_eq!(resolved, PythonCommand::new(repo_venv));

        let _ = fs::remove_dir_all(&base);
    }

    #[cfg(unix)]
    #[test]
    fn resolve_python_preserves_venv_symlink_without_dereferencing() {
        use std::os::unix::fs::symlink;

        let base = make_temp_dir("symlink");
        let repo = base.join("repo");
        create_mock_repo(&repo, false);

        let real_py = base.join("real_python3.12");
        write_executable(&real_py, b"#!/bin/sh\nexit 0\n");

        let venv_py = repo.join(".venv").join("bin").join("python");
        fs::create_dir_all(venv_py.parent().unwrap()).expect("venv bin");
        symlink(&real_py, &venv_py).expect("create symlink");

        let empty_env = env_lookup_from(Vec::new());
        let resolved =
            resolve_python_command(&repo, None, false, &empty_env, &|_| false).unwrap();
        assert_eq!(resolved.program, venv_py);
        assert_ne!(resolved.program, real_py);

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn resolve_python_absolutizes_relative_overrides_and_prefers_windows_exe_over_shim() {
        let base = make_temp_dir("rel-and-shim");
        let repo = base.join("repo");
        let caller_cwd = base.join("caller");
        create_mock_repo(&repo, false);

        let rel_override_py = caller_cwd.join("rel_py").join("python3");
        write_executable(&rel_override_py, b"");
        let lookup_rel_override = env_lookup_from(vec![(
            ENV_DEV_PYTHON,
            OsString::from("rel_py/python3"),
        )]);
        let resolved = resolve_python_command(
            &repo,
            Some(&caller_cwd),
            false,
            &lookup_rel_override,
            &|_| true,
        )
        .unwrap();
        assert_eq!(resolved.program, rel_override_py);

        let rel_venv_py = caller_cwd.join("myvenv").join("bin").join("python");
        write_executable(&rel_venv_py, b"");
        let lookup_rel_venv =
            env_lookup_from(vec![("VIRTUAL_ENV", OsString::from("myvenv"))]);
        let resolved = resolve_python_command(
            &repo,
            Some(&caller_cwd),
            false,
            &lookup_rel_venv,
            &|_| true,
        )
        .unwrap();
        assert_eq!(resolved.program, rel_venv_py);

        let rel_path_py = caller_cwd.join("rel_bin").join("python3.12");
        write_executable(&rel_path_py, b"");
        let lookup_rel_path = env_lookup_from(vec![("PATH", OsString::from("rel_bin"))]);
        let resolved = resolve_python_command(
            &repo,
            Some(&caller_cwd),
            false,
            &lookup_rel_path,
            &|_| true,
        )
        .unwrap();
        assert_eq!(resolved.program, rel_path_py);

        let shim_dir = base.join("shims");
        let real_win_dir = base.join("win_py");
        let shim_file = shim_dir.join("python");
        let exe_file = real_win_dir.join("python.exe");
        write_file(&shim_file, b"#!/bin/sh\n");
        write_file(&exe_file, b"MZ");
        let win_path = env::join_paths([&shim_dir, &real_win_dir]).unwrap();
        let lookup_win_bare = env_lookup_from(vec![
            (ENV_DEV_PYTHON, OsString::from("python")),
            ("PATH", win_path),
        ]);
        let resolved =
            resolve_python_command(&repo, None, true, &lookup_win_bare, &|_| true).unwrap();
        assert_eq!(resolved.program, exe_file);

        assert_eq!(
            strip_windows_verbatim_prefix(PathBuf::from(r"\\?\C:\erArk")),
            PathBuf::from(r"C:\erArk")
        );
        assert_eq!(
            strip_windows_verbatim_prefix(PathBuf::from(r"\\?\UNC\server\share\erArk")),
            PathBuf::from(r"\\server\share\erArk")
        );

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn build_dev_launch_plan_forwards_args_verbatim() {
        let base = make_temp_dir("plan");
        let repo = base.join("repo");
        create_mock_repo(&repo, false);

        let custom_py = base.join("py-override");
        write_executable(&custom_py, b"");

        let raw_args: Vec<OsString> = [
            "--no-pull",
            "--no-launch",
            "--debug",
            "--console",
            "--python",
            "--",
            "extra",
        ]
        .into_iter()
        .map(OsString::from)
        .collect();

        let lookup = env_lookup_from(vec![(ENV_DEV_PYTHON, custom_py.clone().into_os_string())]);
        let plan = build_dev_launch_plan(
            Some(&repo.join("erArk-dev")),
            None,
            &raw_args,
            &lookup,
            &|_| false,
        )
        .unwrap();

        assert_eq!(plan.repo_root, repo);
        assert_eq!(plan.python, PythonCommand::new(custom_py));
        assert_eq!(plan.script, repo.join("tools").join("run_local.py"));
        assert_eq!(plan.args, raw_args);

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn console_pause_context_matrix() {
        let should_pause = ConsolePauseContext {
            is_windows: true,
            owns_console: true,
            stdin_is_console: true,
            no_pause_env: false,
        };
        assert!(should_pause.should_pause_on_failure());

        let cases = [
            ConsolePauseContext {
                is_windows: false,
                ..should_pause
            },
            ConsolePauseContext {
                owns_console: false,
                ..should_pause
            },
            ConsolePauseContext {
                stdin_is_console: false,
                ..should_pause
            },
            ConsolePauseContext {
                no_pause_env: true,
                ..should_pause
            },
        ];
        for ctx in cases {
            assert!(!ctx.should_pause_on_failure(), "ctx={ctx:?}");
        }
    }
}
