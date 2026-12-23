//! What `--teach` sees: UI Automation at the pointer and at the focus, only
//! when the user clicks or types there. The decisions are in [`crate::teach`].
//! Nothing is captured, and nothing leaves this process but its own output.

use std::time::Duration;

use freedive_client_core::runner::{live_line, stdin_frames};
use freedive_client_core::safety::{Decision, InputArbiter};
use windows::Win32::Foundation::{HWND, POINT};
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationCacheRequest, IUIAutomationElement, IUIAutomationTreeWalker,
    IUIAutomationValuePattern, TreeScope_Element, UIA_PROPERTY_ID, UIA_ValuePatternId,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GA_ROOT, GetAncestor, GetForegroundWindow, GetWindowDisplayAffinity, GetWindowTextW, WindowFromPoint,
};

use super::monitor::{self, Monitor};
use super::probe;
use crate::teach::{Eyes, Seen, Taught, Teacher};
use crate::uia::{self, property};

/// Up from what is under the pointer to the control it belongs to.
const MAX_UP: usize = 6;
/// The app that started us: its own window, by title.
const OURS: &str = "FreeDive";
/// The shell's windows: the taskbar, the desktop, and what hosts the Start
/// menu, search and notifications. What the user opens there shows in the
/// next step's app.
const SHELL_CLASSES: [&str; 5] = [
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "NotifyIconOverflowWindow",
];
const SHELL_APPS: [&str; 5] = [
    "searchhost",
    "searchapp",
    "startmenuexperiencehost",
    "shellexperiencehost",
    "lockapp",
];

struct WinEyes {
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    walker: IUIAutomationTreeWalker,
    live: Vec<IUIAutomationElement>,
    woken: isize,
}

fn title(h: HWND) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: buf is a valid out buffer; a stale handle yields 0 characters.
    let n = unsafe { GetWindowTextW(h, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// The program and title of a window that can be part of a task, else None.
fn task_window(h: HWND) -> Option<(String, String)> {
    if h.0.is_null() || SHELL_CLASSES.contains(&probe::class_name(h).as_str()) {
        return None;
    }
    let mut affinity = 0u32;
    // SAFETY: a plain query. A window kept out of captures (FreeDive's bar) is not the task.
    if unsafe { GetWindowDisplayAffinity(h, &mut affinity) }.is_ok() && affinity != 0 {
        return None;
    }
    let window = title(h);
    let path = probe::image_path(probe::owner_of(h).0)?;
    let app = path.rsplit(['\\', '/']).next()?.to_lowercase();
    let mut app = app.strip_suffix(".exe").unwrap_or(&app).to_string();
    if app == "applicationframehost" {
        app = window.clone(); // a Store app: the Start menu knows it by its title
    }
    (window != OURS && !SHELL_APPS.contains(&app.as_str())).then_some((app, window))
}

fn share(x: f64, y: f64) -> [f64; 2] {
    let mut info = MONITORINFO {
        cbSize: size_of::<MONITORINFO>() as u32,
        ..Default::default()
    };
    // SAFETY: MONITORINFO is sized; the nearest monitor always exists.
    unsafe {
        let m = MonitorFromPoint(
            POINT {
                x: x as i32,
                y: y as i32,
            },
            MONITOR_DEFAULTTONEAREST,
        );
        let _ = GetMonitorInfoW(m, &mut info);
    }
    let r = info.rcMonitor;
    let part = |v: f64, from: i32, to: i32| ((v - from as f64) / ((to - from).max(1)) as f64).clamp(0.0, 1.0);
    [part(x, r.left, r.right), part(y, r.top, r.bottom)]
}

impl WinEyes {
    fn new() -> Result<WinEyes, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let e = |e: windows::core::Error| format!("uia: {e}");
            let uia: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(e)?;
            let cache = uia.CreateCacheRequest().map_err(e)?;
            for id in property::CACHED {
                cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(e)?;
            }
            cache.SetTreeScope(TreeScope_Element).map_err(e)?;
            let walker = uia.ControlViewWalker().map_err(e)?;
            Ok(WinEyes {
                uia,
                cache,
                walker,
                live: Vec::new(),
                woken: 0,
            })
        }
    }

    /// The nearest control with a use and a name, from `e` up. `near` is the
    /// point clicked, for a spot without one.
    fn control(&mut self, e: IUIAutomationElement, app: String, window: String, near: Option<(i32, i32)>) -> Seen {
        let text = |r: windows::core::Result<windows::core::BSTR>| {
            r.ok().map(|s| s.to_string()).filter(|s| !s.trim().is_empty())
        };
        let mut found = Seen {
            app,
            window,
            at: near.map(|(x, y)| share(x as f64, y as f64)).unwrap_or_default(),
            ..Default::default()
        };
        let mut unnamed: Option<Seen> = None;
        let mut next = Some(e);
        for _ in 0..MAX_UP {
            let Some(e) = next.take() else { break };
            // SAFETY: cached reads on an element this thread's client built.
            unsafe {
                let kind = e.CachedControlType().map(|c| c.0).unwrap_or(0);
                let role = uia::role(kind);
                let r = e.CachedBoundingRectangle().unwrap_or_default();
                let centre = share((r.left + r.right) as f64 / 2.0, (r.top + r.bottom) as f64 / 2.0);
                let here = Seen {
                    role: role.into(),
                    title: text(e.CachedName()),
                    label: text(e.CachedHelpText()),
                    id: text(e.CachedAutomationId()),
                    secure: e.CachedIsPassword().map(|b| b.as_bool()).unwrap_or(true),
                    at: centre,
                    handle: self.live.len(),
                    ..found.clone()
                };
                if role == "window" {
                    break;
                }
                // A page is a document too, but not a text field: its value is its address.
                let usable = match role {
                    "text" | "image" | "group" => false,
                    "document" => self.writable(&e),
                    _ => true,
                };
                if usable {
                    self.live.push(e.clone());
                    if here.title.is_some() || here.id.is_some() || here.secure {
                        return here;
                    }
                    unnamed.get_or_insert(here);
                }
                next = self.walker.GetParentElementBuildCache(&e, &self.cache).ok();
            }
        }
        if let Some(u) = unnamed {
            return u;
        }
        found.role = String::new();
        found
    }

    fn writable(&self, e: &IUIAutomationElement) -> bool {
        // SAFETY: a pattern query on a live element.
        unsafe {
            e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                .and_then(|p| p.CurrentIsReadOnly())
                .is_ok_and(|ro| !ro.as_bool())
        }
    }

    /// Chromium builds a page's tree only after someone asks: ask as soon as
    /// its window comes to the front, before the first click there.
    fn wake(&mut self) {
        // SAFETY: plain queries on the window in front.
        unsafe {
            let h = GetForegroundWindow();
            if h.0 as isize == self.woken {
                return;
            }
            self.woken = h.0 as isize;
            if probe::class_name(h).starts_with(uia::CHROMIUM_CLASS)
                && let Ok(root) = self.uia.ElementFromHandle(h)
            {
                let _ = self
                    .uia
                    .CreateTrueCondition()
                    .and_then(|c| root.FindFirst(windows::Win32::UI::Accessibility::TreeScope_Subtree, &c));
            }
        }
    }
}

impl Eyes for WinEyes {
    fn at(&mut self, x: i32, y: i32) -> Option<Seen> {
        let p = POINT { x, y };
        // SAFETY: plain queries at a point of the screen.
        unsafe {
            let (app, window) = task_window(GetAncestor(WindowFromPoint(p), GA_ROOT))?;
            match self.uia.ElementFromPointBuildCache(p, &self.cache) {
                Ok(e) => Some(self.control(e, app, window, Some((x, y)))),
                Err(_) => Some(Seen {
                    app,
                    window,
                    at: share(x as f64, y as f64),
                    ..Default::default()
                }),
            }
        }
    }

    fn focused(&mut self) -> Option<Seen> {
        // SAFETY: plain queries on the window in front.
        unsafe {
            let (app, window) = task_window(GetForegroundWindow())?;
            let e = self.uia.GetFocusedElementBuildCache(&self.cache).ok()?;
            Some(self.control(e, app, window, None))
        }
    }

    fn text(&mut self, seen: &Seen) -> Option<String> {
        let e = self.live.get(seen.handle)?;
        // SAFETY: a read on a live element that is not a password field
        // (asked again: a field can turn into one).
        unsafe {
            if e.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true) {
                return None;
            }
            e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                .and_then(|p| p.CurrentValue())
                .ok()
                .map(|v| v.to_string())
        }
    }
}

/// Watch until stdin closes or Esc twice.
pub fn run(mut output: impl FnMut(String)) -> Result<(), String> {
    let mut eyes = WinEyes::new()?;
    let raw = monitor::raw_events()?;
    let hooks = Monitor::start()?;
    let stop = stdin_frames();
    let (mut teacher, mut esc) = (Teacher::default(), InputArbiter::new());
    let lines = |all: Vec<Taught>| {
        all.into_iter().map(|t| match t {
            Taught::Step(s) => live_line("taught", &s),
            Taught::Yours(s) => live_line("yours", &s),
        })
    };
    output("teaching".into());
    loop {
        eyes.wake();
        if let Ok((r, t)) = raw.recv_timeout(Duration::from_millis(50)) {
            lines(teacher.feed(r, t, &mut eyes)).for_each(&mut output);
        }
        lines(teacher.tick(monitor::clock(), &mut eyes)).for_each(&mut output);
        if hooks
            .drain()
            .into_iter()
            .any(|e| esc.observe(e, true) == Decision::KillAll)
        {
            // The two Esc were steps so far: the app drops them on this line.
            output("esc-twice".into());
            break;
        }
        if matches!(stop.try_recv(), Err(std::sync::mpsc::TryRecvError::Disconnected)) {
            break;
        }
    }
    lines(teacher.finish(&mut eyes)).for_each(&mut output);
    Ok(())
}
