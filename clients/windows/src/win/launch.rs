//! The Windows launcher behind `open "name"` (decisions in `crate::launch`).
//!
//! Apps come from `Get-StartApps` (desktop and Store apps, under the names
//! the user's Start menu shows), read once per session from Windows
//! PowerShell by its absolute path, and start through
//! `explorer.exe shell:AppsFolder\<AppID>`. Folders are the user's known
//! folders (SHGetKnownFolderPath: OneDrive-redirected ones too), links go to
//! the default browser or mail app. No command line is ever built from a name.

use std::os::windows::process::CommandExt;
use std::process::Command;

use freedive_client_core::backend::Launcher;
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::Shell::{
    FOLDERID_Desktop, FOLDERID_Documents, FOLDERID_Downloads, FOLDERID_Music, FOLDERID_Pictures, FOLDERID_Videos,
    KF_FLAG_DEFAULT, SHGetKnownFolderPath, ShellExecuteW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, GetForegroundWindow, GetWindowThreadProcessId, IsIconic, SW_RESTORE, SW_SHOWNORMAL,
    SetForegroundWindow, ShowWindow,
};
use windows::core::{HSTRING, PCWSTR, w};

use crate::launch::{self, Folder, StartApp, Target};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Default)]
pub struct WinLauncher {
    apps: Option<Vec<StartApp>>,
}

fn system_root() -> String {
    std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into())
}

fn start_apps() -> Vec<StartApp> {
    let ps = format!(r"{}\System32\WindowsPowerShell\v1.0\powershell.exe", system_root());
    let out = Command::new(ps)
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output();
    match out {
        Ok(o) if o.status.success() => launch::parse_start_apps(&String::from_utf8_lossy(&o.stdout)),
        _ => Vec::new(),
    }
}

fn shell_open(file: &str, params: Option<&str>) -> Result<(), String> {
    let file = HSTRING::from(file);
    let params = params.map(HSTRING::from);
    // SAFETY: valid wide strings for the call; ShellExecuteW returns > 32 on success.
    let h = unsafe {
        ShellExecuteW(
            None,
            w!("open"),
            &file,
            params.as_ref().map_or(PCWSTR::null(), |p| PCWSTR(p.as_ptr())),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        )
    };
    if h.0 as isize > 32 {
        Ok(())
    } else {
        Err(format!("Windows could not open it (code {})", h.0 as isize))
    }
}

fn folder_path(f: Folder) -> Result<String, String> {
    let id = match f {
        Folder::Downloads => &FOLDERID_Downloads,
        Folder::Documents => &FOLDERID_Documents,
        Folder::Desktop => &FOLDERID_Desktop,
        Folder::Pictures => &FOLDERID_Pictures,
        Folder::Music => &FOLDERID_Music,
        Folder::Videos => &FOLDERID_Videos,
    };
    // SAFETY: the returned buffer is read once and freed with CoTaskMemFree.
    unsafe {
        let p = SHGetKnownFolderPath(id, KF_FLAG_DEFAULT, None).map_err(|e| format!("folder: {e}"))?;
        let path = p.to_string().map_err(|e| format!("folder: {e}"));
        CoTaskMemFree(Some(p.0 as *const _));
        path
    }
}

/// Bring an open window to the front (restored if minimized). Windows lets a
/// background process do it while its input is attached to the foreground
/// window's thread.
fn bring_forward(hwnd: isize) -> bool {
    let h = HWND(hwnd as *mut _);
    // SAFETY: plain window calls; the attachment is undone before returning.
    unsafe {
        if IsIconic(h).as_bool() {
            let _ = ShowWindow(h, SW_RESTORE);
        }
        let fg = GetForegroundWindow();
        let fg_thread = GetWindowThreadProcessId(fg, None);
        let me = GetCurrentThreadId();
        let attached = fg_thread != 0 && fg_thread != me && AttachThreadInput(me, fg_thread, true).as_bool();
        let _ = BringWindowToTop(h);
        let ok = SetForegroundWindow(h).as_bool();
        if attached {
            let _ = AttachThreadInput(me, fg_thread, false);
        }
        ok
    }
}

/// Visible app windows, topmost first, with their process name.
fn open_windows() -> Vec<(isize, String)> {
    super::probe::windows()
        .into_iter()
        .filter_map(|(h, w)| {
            let path = super::probe::image_path(w.owner.pid)?;
            Some((h, path.rsplit(['\\', '/']).next()?.to_string()))
        })
        .collect()
}

impl Launcher for WinLauncher {
    fn open(&mut self, target: &str) -> Result<String, String> {
        if let Some(h) = launch::window_of(&open_windows(), target)
            && bring_forward(h)
        {
            return Ok(format!("app {target} (already open, brought forward)"));
        }
        let apps = self.apps.get_or_insert_with(start_apps);
        match launch::resolve(apps, target).map_err(|e| format!("bad_command: {e}"))? {
            Target::Link(url) => shell_open(&url, None).map(|_| "link".into()),
            Target::Folder(f) => {
                let path = folder_path(f)?;
                shell_open(
                    &format!(r"{}\explorer.exe", system_root()),
                    Some(&format!("\"{path}\"")),
                )
                .map(|_| "folder".into())
            }
            Target::App(app) => {
                if let Some(h) = launch::running_window(&app, &open_windows())
                    && bring_forward(h)
                {
                    return Ok(format!("app {} (already open, brought forward)", app.name));
                }
                shell_open(
                    &format!(r"{}\explorer.exe", system_root()),
                    Some(&format!(r"shell:AppsFolder\{}", app.app_id)),
                )
                .map(|_| format!("app {}", app.name))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Opens the Calculator for real: run by hand with `--ignored` on a desktop.
    #[test]
    #[ignore]
    fn opens_an_app_by_its_start_menu_name() {
        let mut l = WinLauncher::default();
        assert!(l.apps.is_none());
        let opened = l.open("calculadora").unwrap();
        assert!(opened.starts_with("app Calc"), "{opened}");
        assert!(
            l.apps.as_ref().is_some_and(|a| a.len() > 10),
            "Get-StartApps listed the apps"
        );
        assert!(l.open(r"C:\Windows\System32\cmd.exe").is_err(), "never a path");
    }
}
