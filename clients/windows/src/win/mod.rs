//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod ax;
pub mod capture;
pub mod input;
pub mod jpeg;
pub mod launch;
pub mod monitor;
pub mod probe;
pub mod teach;

use freedive_client_core::backend::Backends;
use freedive_client_core::privacy::TargetBinding;
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoIncrementMTAUsage, CoInitializeEx};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};

use crate::winlist;

/// Once per process, on the thread that runs the session: per-monitor DPI
/// awareness (every coordinate is a physical pixel) and a COM apartment.
pub fn init() -> Result<(), String> {
    // SAFETY: process-wide settings, called before any window or COM object.
    unsafe {
        // Fails when already set (by a manifest): fine either way.
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        if hr.is_err() {
            return Err(format!("COM: {}", windows::core::Error::from(hr)));
        }
    }
    keep_mta_alive()
}

/// Keeps the multithreaded apartment alive for the rest of the process.
///
/// `windows` caches WinRT activation factories process-wide (the capture
/// item interop, GraphicsCaptureSession statics). When the last thread in
/// the MTA exits, COM tears the apartment down and those cached pointers
/// dangle: the next `backends()` on another thread crashed with
/// STATUS_ACCESS_VIOLATION (seen on Windows 11 with the e2e tests, where
/// every test runs on its own thread). One usage cookie, never released.
fn keep_mta_alive() -> Result<(), String> {
    static KEPT: std::sync::OnceLock<Result<(), String>> = std::sync::OnceLock::new();
    KEPT.get_or_init(|| {
        // SAFETY: no preconditions; the cookie is deliberately leaked.
        unsafe { CoIncrementMTAUsage() }
            .map(|_cookie| ())
            .map_err(|e| format!("COM: keep MTA: {e}"))
    })
    .clone()
}

/// The app instance for `--private NAME`: the process of the topmost visible
/// window whose executable is NAME.exe.
pub fn find_target(name: &str) -> Result<TargetBinding, String> {
    winlist::find_target(&probe::windows(), name, &probe::image_path)
}

/// Capture, UI Automation, input and the process probe. `target` is the
/// bound instance in Private mode; None for full screen.
pub fn backends(target: Option<TargetBinding>) -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCapture::new(target)?),
        ax: Box::new(ax::WinAx::new()?),
        input: Box::new(input::WinInput::from_env()),
        probe: Box::new(probe::WinProbe),
    })
}
