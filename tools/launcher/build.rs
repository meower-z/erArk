use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

fn is_truthy(raw: &str) -> bool {
    matches!(
        raw.trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

fn find_in_path(names: &[&str]) -> Option<PathBuf> {
    let path_var = env::var_os("PATH")?;
    for dir in env::split_paths(&path_var) {
        for name in names {
            let candidate = dir.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

fn find_windows_kit_rc() -> Option<PathBuf> {
    let mut candidates = Vec::new();
    for env_key in ["ProgramFiles(x86)", "ProgramFiles"] {
        let Some(base) = env::var_os(env_key) else {
            continue;
        };
        let kits_bin = PathBuf::from(base)
            .join("Windows Kits")
            .join("10")
            .join("bin");
        let Ok(entries) = fs::read_dir(&kits_bin) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let version_name = entry.file_name().to_string_lossy().into_owned();
            for (arch_rank, arch) in [(0u8, "x64"), (1u8, "arm64"), (2u8, "x86")] {
                let rc = path.join(arch).join("rc.exe");
                if rc.is_file() {
                    candidates.push((version_name.clone(), arch_rank, rc));
                }
            }
        }
    }
    candidates.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    candidates.into_iter().next().map(|(_, _, path)| path)
}

fn find_rc_compiler() -> Option<PathBuf> {
    find_in_path(&["rc.exe", "llvm-rc.exe", "rc", "llvm-rc"])
        .or_else(find_windows_kit_rc)
}

fn escape_rc_path(path: &Path) -> String {
    path.to_string_lossy()
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
}

fn fail_or_warn(required: bool, message: &str) {
    if required {
        panic!("erark_launcher icon embedding failed: {message}");
    }
    println!("cargo:warning={message}");
}

fn main() {
    println!("cargo:rerun-if-env-changed=ERARK_LAUNCHER_ICON_ICO");
    println!("cargo:rerun-if-env-changed=ERARK_LAUNCHER_REQUIRE_ICON");

    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let require_icon = env::var("ERARK_LAUNCHER_REQUIRE_ICON")
        .map(|val| is_truthy(&val))
        .unwrap_or(false);

    let icon_raw = env::var("ERARK_LAUNCHER_ICON_ICO")
        .unwrap_or_default()
        .trim()
        .to_string();
    if icon_raw.is_empty() {
        if require_icon {
            fail_or_warn(
                true,
                "ERARK_LAUNCHER_REQUIRE_ICON=1 but ERARK_LAUNCHER_ICON_ICO is not set",
            );
        }
        return;
    }

    let icon_path = PathBuf::from(&icon_raw);
    println!("cargo:rerun-if-changed={}", icon_path.display());
    if !icon_path.is_file() {
        fail_or_warn(
            require_icon,
            &format!("icon file does not exist: {}", icon_path.display()),
        );
        return;
    }

    let out_dir = PathBuf::from(env::var_os("OUT_DIR").expect("OUT_DIR missing"));
    let rc_path = out_dir.join("erark_icon.rc");
    let res_path = out_dir.join("erark_icon.res");

    let rc_body = format!("1 ICON \"{}\"\n", escape_rc_path(&icon_path));
    if let Err(err) = fs::write(&rc_path, rc_body) {
        fail_or_warn(
            require_icon,
            &format!("failed to write {}: {err}", rc_path.display()),
        );
        return;
    }

    let Some(rc_tool) = find_rc_compiler() else {
        fail_or_warn(
            require_icon,
            "could not find rc.exe or llvm-rc.exe in PATH or Windows Kits",
        );
        return;
    };

    let mut cmd = Command::new(&rc_tool);
    let is_llvm_rc = rc_tool
        .file_name()
        .map(|name| name.to_string_lossy().to_ascii_lowercase().contains("llvm-rc"))
        .unwrap_or(false);
    if !is_llvm_rc {
        cmd.arg("/nologo");
    }
    let output = cmd.arg("/fo").arg(&res_path).arg(&rc_path).output();
    match output {
        Ok(out) if out.status.success() && res_path.is_file() => {
            println!("cargo:rustc-link-arg-bin=erArk={}", res_path.display());
            println!("cargo:rustc-link-arg-bin=erArk-dev={}", res_path.display());
        }
        Ok(out) => {
            let stdout = String::from_utf8_lossy(&out.stdout);
            let stderr = String::from_utf8_lossy(&out.stderr);
            fail_or_warn(
                require_icon,
                &format!(
                    "{} failed (status {:?}): stdout={} stderr={}",
                    rc_tool.display(),
                    out.status.code(),
                    stdout.trim(),
                    stderr.trim()
                ),
            );
        }
        Err(err) => {
            fail_or_warn(
                require_icon,
                &format!("failed to execute {}: {err}", rc_tool.display()),
            );
        }
    }
}
