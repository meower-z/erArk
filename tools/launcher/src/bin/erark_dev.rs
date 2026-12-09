use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::process::ExitCode;

use erark_launcher::dev::{
    build_dev_launch_plan, probe_python_command, run_dev_launch_plan, ConsolePauseContext,
    DevLaunchError, ENV_DEV_NO_PAUSE,
};
use erark_launcher::is_truthy_env;

#[cfg(windows)]
mod win_console {
    const STD_INPUT_HANDLE: u32 = (-10i32) as u32;

    #[link(name = "kernel32")]
    extern "system" {
        fn GetConsoleProcessList(lpdw_process_list: *mut u32, dw_process_count: u32) -> u32;
        fn GetStdHandle(n_std_handle: u32) -> *mut core::ffi::c_void;
        fn GetConsoleMode(h_console_handle: *mut core::ffi::c_void, lp_mode: *mut u32) -> i32;
    }

    pub fn owns_console() -> bool {
        let mut pids = [0u32; 2];
        let count = unsafe { GetConsoleProcessList(pids.as_mut_ptr(), pids.len() as u32) };
        count == 1
    }

    pub fn stdin_is_console() -> bool {
        unsafe {
            let handle = GetStdHandle(STD_INPUT_HANDLE);
            let invalid = (-1isize) as *mut core::ffi::c_void;
            if handle.is_null() || handle == invalid {
                return false;
            }
            let mut mode = 0u32;
            GetConsoleMode(handle, &mut mode) != 0
        }
    }
}

fn current_pause_context() -> ConsolePauseContext {
    let no_pause_env = is_truthy_env(env::var_os(ENV_DEV_NO_PAUSE).as_deref());
    #[cfg(windows)]
    {
        ConsolePauseContext {
            is_windows: true,
            owns_console: win_console::owns_console(),
            stdin_is_console: win_console::stdin_is_console(),
            no_pause_env,
        }
    }
    #[cfg(not(windows))]
    {
        ConsolePauseContext {
            is_windows: false,
            owns_console: false,
            stdin_is_console: false,
            no_pause_env,
        }
    }
}

fn run() -> Result<(), DevLaunchError> {
    let exe_path = env::current_exe().ok();
    let cwd = env::current_dir().ok();
    let raw_args: Vec<OsString> = env::args_os().skip(1).collect();
    let plan = build_dev_launch_plan(
        exe_path.as_deref(),
        cwd.as_deref(),
        &raw_args,
        &|key| env::var_os(key),
        &probe_python_command,
    )?;
    run_dev_launch_plan(&plan)
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            let pause_ctx = current_pause_context();
            if !err.is_child_exit() {
                eprintln!("[erArk-dev] {err}");
            }
            if pause_ctx.should_pause_on_failure() {
                if err.is_child_exit() {
                    eprintln!("[erArk-dev] {err}");
                }
                eprintln!("[erArk-dev] Press Enter to close...");
                let _ = io::stderr().flush();
                let mut line = String::new();
                let _ = io::stdin().read_line(&mut line);
            }
            let code = u8::try_from(err.exit_code().clamp(1, 255)).unwrap_or(1);
            ExitCode::from(code)
        }
    }
}
