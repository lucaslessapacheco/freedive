//! End to end on a real Windows desktop (the windows-latest runner): the real
//! backends against the Win32 fixture app and the real brain with a scripted
//! fake model. Private mode, background mode: the client reads the fixture's
//! UI Automation tree, the scripted planner types into the Name field and
//! presses the button by element number, and the fixture reports the press.
//! Also: a full-screen frame, and the hooks seeing Esc twice.
//!
//! These inject input and capture the screen, so they only run when
//! FREEDIVE_WINDOWS_E2E=1 (CI sets it) and FREEDIVE_PYTHON points at a Python
//! with the brain installed. Elsewhere they return at once.
#![cfg(windows)]

use std::cell::RefCell;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use freedive_client_core::backend::{Accessibility, AxAction, Capture, Frame};
use freedive_client_core::privacy::{self, AxNode, CapturePlan, CaptureScope, TargetBinding, WindowInfo};
use freedive_client_core::protocol::{AxElement, BrainEvent, DisplayInfo, Mode};
use freedive_client_core::safety::{Decision, InputArbiter};
use freedive_client_core::transport::WsTransport;
use freedive_client_core::{Client, ClientConfig};
use freedive_windows::{CLIENT_NAME, win};

const SECRET: &str = "fixture-secret-7f3a";

fn enabled() -> bool {
    if std::env::var("FREEDIVE_WINDOWS_E2E").as_deref() != Ok("1") {
        eprintln!("skipped: set FREEDIVE_WINDOWS_E2E=1 on a Windows desktop you can give to the test");
        return false;
    }
    true
}

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

struct Proc(Child);

impl Drop for Proc {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn lines(child: &mut Child) -> Receiver<String> {
    let (tx, rx) = channel();
    let out = child.stdout.take().unwrap();
    std::thread::spawn(move || {
        for line in BufReader::new(out).lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    rx
}

/// The real brain with the scripted fake model, reading its replies from `script`.
fn brain(script: &PathBuf) -> Option<(Proc, String)> {
    let Ok(python) = std::env::var("FREEDIVE_PYTHON") else {
        eprintln!("skipped: set FREEDIVE_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = repo();
    let data = root.join(".scratch").join("fake-brain-windows");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients").join("scripts").join("fake_brain.py"))
        .args(["--provider", "fake:scripted", "--data-dir"])
        .arg(&data)
        .current_dir(&root)
        .env("FREEDIVE_FAKE_SCRIPT_FILE", script)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let rx = lines(&mut child);
    let line = rx
        .recv_timeout(Duration::from_secs(30))
        .expect("fake brain printed no port");
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"))
        .to_string();
    Some((Proc(child), format!("ws://127.0.0.1:{port}/v1/session")))
}

struct Fixture {
    _proc: Proc,
    pid: u32,
    out: Receiver<String>,
}

fn fixture() -> Fixture {
    let mut child = Command::new(env!("CARGO_BIN_EXE_freedive-fixture"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("start the fixture");
    let out = lines(&mut child);
    let ready = out.recv_timeout(Duration::from_secs(10)).expect("fixture not ready");
    let pid = ready
        .strip_prefix("ready pid=")
        .and_then(|p| p.parse().ok())
        .unwrap_or_else(|| panic!("{ready:?}"));
    Fixture {
        _proc: Proc(child),
        pid,
        out,
    }
}

/// Records every tree the real backend returns.
struct RecordingAx {
    inner: Box<dyn Accessibility>,
    trees: Rc<RefCell<Vec<Vec<AxNode>>>>,
    reads: Rc<RefCell<Vec<TargetBinding>>>,
}

impl Accessibility for RecordingAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        let t = self.inner.tree(target, region, frame)?;
        self.trees.borrow_mut().push(t.clone());
        Ok(t)
    }
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        self.inner.act(target, element, action)
    }
}

/// Owner, width and height of one captured frame.
type FrameRecord = (Option<TargetBinding>, u32, u32);

/// Records the owner and size of every frame.
struct RecordingCapture {
    inner: Box<dyn Capture>,
    frames: Rc<RefCell<Vec<FrameRecord>>>,
}

impl Capture for RecordingCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        self.inner.displays()
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        self.inner.display_bounds(display)
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.inner.windows()
    }
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let f = self.inner.grab(display, plan)?;
        assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8], "a JPEG");
        self.frames.borrow_mut().push((f.owner, f.width, f.height));
        Ok(f)
    }
}

fn values(nodes: &[AxNode], out: &mut Vec<String>) {
    for n in nodes {
        out.extend(n.value.clone());
        out.extend(n.title.clone());
        out.extend(n.label.clone());
        values(&n.children, out);
    }
}

#[test]
fn private_background_session_types_and_presses_through_ui_automation() {
    if !enabled() {
        return;
    }
    let script = repo().join(".scratch").join("windows-e2e-script.txt");
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(&script, "done \"nothing yet\"\n").unwrap();
    let Some((_brain, url)) = brain(&script) else { return };
    win::init().unwrap();
    let fx = fixture();

    let deadline = Instant::now() + Duration::from_secs(10);
    let target = loop {
        match win::find_target("freedive-fixture") {
            Ok(t) => break t,
            Err(e) if Instant::now() > deadline => panic!("{e}"),
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    assert_eq!(target.pid, fx.pid);

    let mut b = win::backends(Some(target)).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let reads = Rc::new(RefCell::new(Vec::new()));
    let frames = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx {
        inner: b.ax,
        trees: trees.clone(),
        reads: reads.clone(),
    });
    b.capture = Box::new(RecordingCapture {
        inner: b.capture,
        frames: frames.clone(),
    });

    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "freedive-fixture".into(),
    };
    assert_eq!(cfg.platform.as_deref(), Some("windows"));
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, b);
    c.start(Duration::from_secs(10)).unwrap();
    assert!(c.capture_once().unwrap(), "first Private-mode frame: {:?}", c.log);

    // Number the elements exactly as the client did, then script the planner.
    let (owner, w, h) = *frames.borrow().last().unwrap();
    assert_eq!(owner, Some(target), "Private-mode frames come from the target only");
    let tree = trees.borrow().last().unwrap().clone();
    let (table, _) = privacy::element_table(&tree, target, [w, h]);
    let field = table
        .iter()
        .find(|e| e.role == "field")
        .unwrap_or_else(|| panic!("no field in {table:?}"));
    let button = table
        .iter()
        .find(|e| e.title.as_deref() == Some("Press me"))
        .unwrap_or_else(|| panic!("no button in {table:?}"));
    assert_eq!(
        table.iter().filter(|e| e.role == "field").count(),
        1,
        "the password field is never listed: {table:?}"
    );
    std::fs::write(
        &script,
        format!(
            "type #{} \"hello from freedive\"\npress #{}\ndone \"typed and pressed\"\n",
            field.n.unwrap(),
            button.n.unwrap()
        ),
    )
    .unwrap();

    c.send_text("fill in the name and press the button").unwrap();
    let deadline = Instant::now() + Duration::from_secs(40);
    let mut last = Instant::now();
    loop {
        assert!(
            Instant::now() < deadline,
            "task did not finish: {:?} {:?}",
            c.results,
            c.log
        );
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            break;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    let via: Vec<String> = c
        .results
        .iter()
        .map(|r| r.observed.as_ref().map(|o| o["via"].to_string()).unwrap_or_default())
        .collect();
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    assert!(via.iter().any(|v| v.contains("ax-value")), "{via:?}");
    assert!(via.iter().any(|v| v.contains("ax-press")), "{via:?}");
    let pressed = fx
        .out
        .recv_timeout(Duration::from_secs(5))
        .expect("the fixture saw no press");
    assert_eq!(pressed, "pressed name=hello from freedive");

    // Privacy: the secret never left the client, nothing else was read.
    let mut seen = Vec::new();
    for t in trees.borrow().iter() {
        values(t, &mut seen);
    }
    assert!(
        !seen.iter().any(|v| v.contains(SECRET)),
        "the password field was read: {seen:?}"
    );
    assert!(reads.borrow().iter().all(|r| *r == target));
    assert!(frames.borrow().iter().all(|(o, _, _)| *o == Some(target)));
}

#[test]
fn full_screen_capture_sends_the_primary_display() {
    if !enabled() {
        return;
    }
    // Each step is logged first, so a crash in native code names its call.
    eprintln!("capture e2e: backends");
    win::init().unwrap();
    let mut b = win::backends(None).unwrap();
    let bounds = b.capture.display_bounds(1).unwrap();
    eprintln!("capture e2e: display 1 is {bounds:?}, grabbing");
    let plan = privacy::plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &[]).unwrap();
    let f = b.capture.grab(1, &plan).unwrap();
    eprintln!("capture e2e: frame {}x{}", f.width, f.height);
    assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8]);
    assert_eq!(f.owner, None);
    assert!(f.width as f64 <= bounds[2] && f.width <= 1920 && f.height > 0);
}

#[test]
fn the_hooks_see_the_users_escape_twice_and_ignore_the_agents() {
    if !enabled() {
        return;
    }
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VK_ESCAPE,
    };
    let monitor = win::monitor::Monitor::start().unwrap();
    let esc = |extra: usize| {
        let key = |flags| INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VK_ESCAPE,
                    wScan: 0,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: extra,
                },
            },
        };
        let inputs = [key(KEYBD_EVENT_FLAGS(0)), key(KEYEVENTF_KEYUP)];
        // SAFETY: two initialized keyboard records.
        unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) };
        std::thread::sleep(Duration::from_millis(50));
    };
    // The agent's own Esc (tagged) twice: ignored.
    esc(freedive_windows::keys::EXTRA_INFO);
    esc(freedive_windows::keys::EXTRA_INFO);
    std::thread::sleep(Duration::from_millis(200));
    let mut a = InputArbiter::new();
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(!decisions.is_empty(), "the hooks saw nothing");
    assert!(decisions.iter().all(|d| *d == Decision::Ignore), "{decisions:?}");
    // The same keys untagged (as if the user pressed them): Esc twice stops everything.
    esc(0);
    esc(0);
    std::thread::sleep(Duration::from_millis(200));
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(decisions.contains(&Decision::KillAll), "{decisions:?}");
}

/// Drive mode is not reachable from the binary yet (runner.rs refuses it);
/// this drives the real input backend directly on the runner's desktop.
#[test]
fn drive_holds_are_tracked_released_and_kept_on_the_target() {
    if !enabled() {
        return;
    }
    use freedive_client_core::plan::PlannedEvent;
    use windows::Win32::UI::Input::KeyboardAndMouse::GetAsyncKeyState;
    win::init().unwrap();
    let fx = fixture();
    let deadline = Instant::now() + Duration::from_secs(10);
    let target = loop {
        match win::find_target("freedive-fixture") {
            Ok(t) => break t,
            Err(e) if Instant::now() > deadline => panic!("{e}"),
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    assert_eq!(target.pid, fx.pid);
    let mut b = win::backends(Some(target)).unwrap();
    // SAFETY: reads key state only.
    let lshift_down = || unsafe { GetAsyncKeyState(0xA0) } < 0;

    // Full screen drive: hold shift, then a second post is not blocked by
    // the agent's own shift (the modifier guard leaves it out).
    let hold = [PlannedEvent::KeyDown { key: "shift".into() }];
    assert_eq!(b.input.post(&hold, Mode::Drive, None).unwrap(), "hid-events");
    assert!(lshift_down());
    assert_eq!(b.input.held(), ["shift"]);
    assert!(
        b.input
            .post(&[PlannedEvent::Sleep { ms: 1 }], Mode::Drive, None)
            .is_ok(),
        "own hold is not the user's"
    );
    // Esc twice, takeover and exit all go through release_all.
    assert_eq!(b.input.release_all().unwrap(), ["shift"]);
    assert!(!lshift_down(), "shift is up again");
    assert!(b.input.held().is_empty());

    // Private mode drive: a point far outside the fixture's window is refused
    // before anything is sent (the fixture sits at 120,120, 440x200).
    let away = [
        PlannedEvent::MouseMove { x: 5.0, y: 5.0 },
        PlannedEvent::MouseDown {
            button: freedive_client_core::lines::Button::Left,
        },
    ];
    assert!(
        b.input
            .post(&away, Mode::Drive, Some(target))
            .unwrap_err()
            .contains("off_target_window")
    );
    assert!(b.input.held().is_empty(), "nothing went down");
}

/// A page's `<select>` in Edge: SetValue answers success and changes nothing,
/// so the option is picked from its list; a list already open closes on a
/// press instead of refusing it; plain text says it has no press action.
#[test]
fn a_page_list_takes_an_option_by_name_without_the_pointer() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe";
    let dir = std::env::temp_dir().join(format!("freedive-select-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let page = dir.join("list.html");
    std::fs::write(
        &page,
        "<!doctype html><meta charset=utf-8><title>List</title><p>Plain words</p>\
         <label>Day <select><option>Monday<option>Tuesday<option>Thursday</select></label>",
    )
    .unwrap();
    let child = Command::new(edge)
        .arg(format!("--user-data-dir={}", dir.join("profile").display()))
        .args(["--no-first-run", "--window-size=700,500"])
        .arg(format!(
            "--app=file:///{}",
            page.display().to_string().replace('\\', "/")
        ))
        .spawn()
        .unwrap();
    let app = Proc(child);
    let pid = app.0.id();
    let target = TargetBinding {
        pid,
        start_time: win::probe::start_time(pid).unwrap(),
    };
    let mut ax = win::ax::WinAx::new().unwrap();
    let region = [0.0, 0.0, 4000.0, 4000.0];
    let frame = [4000, 4000];
    let find = |ax: &mut win::ax::WinAx, role: &str, name: &str| -> AxElement {
        let until = Instant::now() + Duration::from_secs(20);
        loop {
            let tree = ax.tree(target, region, frame).unwrap_or_default();
            let (found, _) = privacy::element_table(&tree, target, frame);
            let named = |e: &AxElement| [&e.title, &e.label].into_iter().flatten().any(|t| t.contains(name));
            if let Some(e) = found.iter().find(|e| e.role == role && named(e)) {
                return e.clone();
            }
            assert!(Instant::now() < until, "no {role} {name:?} in {found:?}");
            std::thread::sleep(Duration::from_millis(200));
        }
    };
    let pick = |t: &str| AxAction::Insert(t.into());

    let list = find(&mut ax, "combobox", "Day");
    assert_eq!(list.value.as_deref(), Some("Monday"));
    assert_eq!(ax.act(target, &list, &pick("thursday")), Ok("ax-value"));
    let list = find(&mut ax, "combobox", "Day");
    assert_eq!(list.value.as_deref(), Some("Thursday"));

    let refused = ax.act(target, &list, &pick("Sunday")).unwrap_err();
    assert!(refused.starts_with("not_an_option"), "{refused}");
    let list = find(&mut ax, "combobox", "Day");
    assert_eq!(list.value.as_deref(), Some("Thursday"), "nothing else was picked");

    for _ in 0..2 {
        // Opens, then closes.
        let list = find(&mut ax, "combobox", "Day");
        assert_eq!(ax.act(target, &list, &AxAction::Press), Ok("ax-press"));
    }
    let words = find(&mut ax, "text", "Plain words");
    let refused = ax.act(target, &words, &AxAction::Press).unwrap_err();
    assert!(refused.starts_with("no_press_action"), "{refused}");

    drop(app);
    std::thread::sleep(Duration::from_millis(500));
    let _ = std::fs::remove_dir_all(&dir);
}

/// "Teach once", the whole way: the real recorder watches real clicks and
/// keys on the fixture, then the real brain repeats the lesson on a new one.
/// The planner has nothing useful to say, so only the lesson can press.
#[test]
fn a_task_shown_once_is_repeated_and_its_password_is_never_read() {
    if !enabled() {
        return;
    }
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP,
        MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEINPUT, SendInput, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::SetCursorPos;
    // Untagged input, as the user's own mouse and keyboard send it.
    let send = |inputs: &[INPUT]| {
        // SAFETY: initialized records.
        let n = unsafe { SendInput(inputs, size_of::<INPUT>() as i32) };
        assert_eq!(n as usize, inputs.len(), "this desktop takes no input");
        std::thread::sleep(Duration::from_millis(80));
    };
    let click = |x: i32, y: i32| {
        // SAFETY: moves the pointer.
        unsafe { SetCursorPos(x, y) }.unwrap();
        std::thread::sleep(Duration::from_millis(100));
        for flags in [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP] {
            send(&[INPUT {
                r#type: INPUT_MOUSE,
                Anonymous: INPUT_0 {
                    mi: MOUSEINPUT {
                        dwFlags: flags,
                        ..Default::default()
                    },
                },
            }]);
        }
        std::thread::sleep(Duration::from_millis(400));
    };
    let keys = |text: &str| {
        for c in text.chars() {
            for flags in [KEYBD_EVENT_FLAGS(0), KEYEVENTF_KEYUP] {
                send(&[INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: VIRTUAL_KEY(c as u16),
                            dwFlags: flags,
                            ..Default::default()
                        },
                    },
                }]);
            }
        }
        std::thread::sleep(Duration::from_millis(400));
    };

    let shown = fixture();
    let mut teacher = Command::new(env!("CARGO_BIN_EXE_freedive-windows"))
        .arg("--teach")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let said = lines(&mut teacher);
    assert_eq!(said.recv_timeout(Duration::from_secs(10)).unwrap(), "teaching");
    // The fixture's controls: its window is at 120,120.
    click(120 + 200, 120 + 25);
    keys("ANA");
    click(120 + 200, 120 + 65);
    keys("X");
    click(120 + 170, 120 + 127);
    assert!(
        shown
            .out
            .recv_timeout(Duration::from_secs(5))
            .unwrap()
            .starts_with("pressed name="),
        "the click reached the button"
    );
    drop(teacher.stdin.take());
    let all: Vec<String> = said.iter().collect();
    assert!(teacher.wait().unwrap().success());
    assert!(!all.iter().any(|l| l.contains(SECRET)), "the password was read");
    let kinds: Vec<&str> = all.iter().map(|l| l.split(' ').next().unwrap()).collect();
    assert_eq!(kinds, ["taught", "yours", "taught"], "{all:#?}");
    let steps: Vec<serde_json::Value> = all
        .iter()
        .filter_map(|l| serde_json::from_str(l.strip_prefix("taught ")?).ok())
        .collect();
    assert_eq!(steps[0]["action"], "type", "{all:#?}");
    assert_eq!(steps[0]["value"].as_str().unwrap().to_lowercase(), "ana");
    assert_eq!(steps[1]["action"], "press", "{all:#?}");
    assert_eq!(steps[1]["title"], "Press me");
    drop(shown);

    let dir = repo().join(".scratch");
    std::fs::create_dir_all(&dir).unwrap();
    let (script, file) = (dir.join("teach-script.txt"), dir.join("teach-lesson.json"));
    std::fs::write(&script, "done \"CANNOT: nothing\"\n").unwrap();
    std::fs::write(
        &file,
        serde_json::json!({ "name": "cadastro", "steps": steps }).to_string(),
    )
    .unwrap();
    let Some((_brain, url)) = brain(&script) else { return };
    let again = fixture();
    let out = Command::new(env!("CARGO_BIN_EXE_freedive-windows"))
        .args([
            "--brain",
            &url,
            "--mode",
            "background",
            "--private",
            "freedive-fixture",
            "--seconds",
            "60",
        ])
        .args(["--text", "cadastro", "--lesson-file"])
        .arg(&file)
        .output()
        .unwrap();
    let told = format!(
        "{}\n{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(out.status.success(), "{told}");
    let pressed = again.out.recv_timeout(Duration::from_secs(5)).expect("no press");
    assert_eq!(pressed.to_lowercase(), "pressed name=ana", "{told}");
}
