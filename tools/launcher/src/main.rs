#![cfg_attr(windows, windows_subsystem = "windows")]

use std::env;
use std::ffi::OsString;
use std::path::PathBuf;
use std::process::ExitCode;

use erark_launcher::{
    build_launch_plan, is_truthy_env, parse_launcher_args, run_launch_plan, write_error_log,
    LaunchMode,
};

#[cfg(windows)]
mod win_ui {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::ptr;

    const ATTACH_PARENT_PROCESS: u32 = u32::MAX;
    const STD_OUTPUT_HANDLE: u32 = (-11i32) as u32;
    const MB_OK: u32 = 0x0000_0000;
    const MB_ICONERROR: u32 = 0x0000_0010;

    #[link(name = "kernel32")]
    extern "system" {
        fn AttachConsole(dw_process_id: u32) -> i32;
        fn GetStdHandle(n_std_handle: u32) -> *mut core::ffi::c_void;
    }

    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(
            h_wnd: *mut core::ffi::c_void,
            lp_text: *const u16,
            lp_caption: *const u16,
            u_type: u32,
        ) -> i32;
    }

    pub fn attach_parent_console_if_needed() {
        unsafe {
            let stdout = GetStdHandle(STD_OUTPUT_HANDLE);
            if stdout.is_null() || stdout == (-1isize as *mut core::ffi::c_void) {
                let _ = AttachConsole(ATTACH_PARENT_PROCESS);
            }
        }
    }

    pub fn show_error_dialog(title: &str, message: &str) {
        let mut title_wide: Vec<u16> = OsStr::new(title).encode_wide().collect();
        title_wide.push(0);
        let mut msg_wide: Vec<u16> = OsStr::new(message).encode_wide().collect();
        msg_wide.push(0);
        unsafe {
            MessageBoxW(
                ptr::null_mut(),
                msg_wide.as_ptr(),
                title_wide.as_ptr(),
                MB_OK | MB_ICONERROR,
            );
        }
    }
}

fn resolve_bundle_root() -> Result<PathBuf, String> {
    let exe = env::current_exe().map_err(|err| format!("failed to locate launcher exe: {err}"))?;
    exe.parent()
        .map(PathBuf::from)
        .ok_or_else(|| format!("launcher path has no parent directory: {}", exe.display()))
}

fn main() -> ExitCode {
    let raw_args: Vec<OsString> = env::args_os().skip(1).collect();
    let env_console = is_truthy_env(env::var_os("ERARK_LAUNCHER_CONSOLE").as_deref());
    let (requested_mode, _, _) = parse_launcher_args(&raw_args, env_console);

    #[cfg(windows)]
    if requested_mode == LaunchMode::Console {
        win_ui::attach_parent_console_if_needed();
    }

    let bundle_root = match resolve_bundle_root() {
        Ok(root) => root,
        Err(detail) => {
            eprintln!("{detail}");
            #[cfg(windows)]
            if requested_mode == LaunchMode::Gui
                && !is_truthy_env(env::var_os("ERARK_LAUNCHER_NO_DIALOG").as_deref())
            {
                win_ui::show_error_dialog("erArk Launcher Error", &detail);
            }
            return ExitCode::from(1);
        }
    };

    let plan = match build_launch_plan(&bundle_root, &raw_args, &|key| env::var_os(key)) {
        Ok(plan) => plan,
        Err(err) => {
            let _ = write_error_log(&bundle_root, &err);
            let message = err.to_string();
            if requested_mode == LaunchMode::Console || !cfg!(windows) {
                eprintln!("{message}");
            }
            #[cfg(windows)]
            if requested_mode == LaunchMode::Gui
                && !is_truthy_env(env::var_os("ERARK_LAUNCHER_NO_DIALOG").as_deref())
            {
                win_ui::show_error_dialog("erArk Launcher Error", &message);
            }
            return ExitCode::from(1);
        }
    };

    match run_launch_plan(&plan) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            let _ = write_error_log(&bundle_root, &err);
            let message = err.to_string();
            if plan.mode == LaunchMode::Console || !cfg!(windows) {
                eprintln!("{message}");
            }
            #[cfg(windows)]
            if plan.mode == LaunchMode::Gui
                && !is_truthy_env(env::var_os("ERARK_LAUNCHER_NO_DIALOG").as_deref())
            {
                win_ui::show_error_dialog("erArk Launcher Error", &message);
            }
            let code = u8::try_from(err.exit_code().clamp(1, 255)).unwrap_or(1);
            ExitCode::from(code)
        }
    }
}
