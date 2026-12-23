//! The command line both client binaries share.
//!
//! ```text
//! freedive-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|guide|drive] [--drive-consent]
//!                  [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.
//!
//! Drive (the agent moves the real pointer and types on the whole screen)
//! runs only with `--drive-consent`: the app that starts the client passes it
//! after the user agreed in its own window (FreeDive asks once per launch).

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding, private_display};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode, ev};
use crate::safety::ConfirmPolicy;
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// The app that started this client asked the user and got a yes.
    pub drive_consent: bool,
    /// Live mode: an always-on realtime session with this provider ("" for
    /// the brain's own). Microphone audio comes on stdin (PCM16, 24 kHz,
    /// mono) until it closes; events go to stdout as they happen.
    pub live: Option<String>,
    /// In drive, approve questions whose only reason is an unknown focused
    /// element (typing a space or Return); every risk question stays denied.
    pub approve_unknown_focus: bool,
    /// Risk questions (send, delete, pay, credentials) go to the user: an
    /// `ask {...}` line on stdout, the answer as a stdin frame. Implies
    /// --approve-unknown-focus. Drive (with consent) or background only.
    pub ask_confirm: bool,
    /// A UTF-8 file with the user's memory (preferences, recent tasks): sent
    /// as `memory.set` right after the session starts. Up to 2000 characters.
    pub memory_file: Option<String>,
    /// Full screen: send element tables of the window in front, so the brain
    /// can act on elements instead of pixels.
    pub foreground_elements: bool,
    /// A lesson (JSON, protocol `Lesson`): `--text` is repeated from it.
    pub lesson_file: Option<String>,
    /// Watch the user do a task once: a `taught {step}` line for each thing
    /// they click or type, until stdin closes or Esc twice. No brain, no
    /// screenshot; the OS binary runs it (Windows).
    pub teach: bool,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        drive_consent: false,
        approve_unknown_focus: false,
        ask_confirm: false,
        memory_file: None,
        live: None,
        foreground_elements: false,
        lesson_file: None,
        teach: false,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--drive-consent" => a.drive_consent = true,
            "--approve-unknown-focus" => a.approve_unknown_focus = true,
            "--ask-confirm" => a.ask_confirm = true,
            "--memory-file" => a.memory_file = Some(value()?),
            "--foreground-elements" => a.foreground_elements = true,
            "--live" => a.live = Some(value()?),
            "--lesson-file" => a.lesson_file = Some(value()?),
            "--teach" => a.teach = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // Drive needs the consent of the app that started us (its own window
    // asked the user). The drive fixes from the #55 review (held keys,
    // release on Esc twice and takeover, require_on_target) ran on a real
    // Windows desktop in tests/e2e_windows.rs.
    if a.mode == Mode::Drive && !a.drive_consent {
        return Err("drive mode needs --drive-consent, given by an app that asked the user first".into());
    }
    if a.drive_consent && a.mode != Mode::Drive {
        return Err("--drive-consent goes with --mode drive only".into());
    }
    // Background acts only inside the one app the user bound, so a typed space
    // or Return can only land there; drive acts after the user agreed.
    if (a.approve_unknown_focus || a.ask_confirm) && !matches!(a.mode, Mode::Drive | Mode::Background) {
        return Err("--approve-unknown-focus goes with --mode drive or background only".into());
    }
    if a.lesson_file.is_some() && (a.text.is_none() || !matches!(a.mode, Mode::Drive | Mode::Background)) {
        return Err("--lesson-file goes with --text and --mode drive or background".into());
    }
    if a.teach && (a.text.is_some() || a.live.is_some() || a.private.is_some()) {
        return Err("--teach only watches: no --text, --live or --private".into());
    }
    if a.live.is_some() && a.text.is_some() {
        return Err("--live takes requests by voice, not --text".into());
    }
    if a.live
        .as_ref()
        .is_some_and(|p| p.len() > 200 || p.chars().any(char::is_control))
    {
        return Err("--live needs a provider spec such as gemini-live:MODEL, or \"\" for the default".into());
    }
    if a.foreground_elements && a.private.is_some() {
        return Err("--foreground-elements is for the whole screen; --private already reads its app".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT] [--mode dry-run|background|guide|drive] [--drive-consent] [--approve-unknown-focus] [--ask-confirm] [--memory-file PATH] [--live PROVIDER] [--private NAME] [--foreground-elements] [--lesson-file PATH] [--teach] [--seconds N]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    exit_code(run_with_output(client_name, &a, backends, RunHooks::fake(), |line| {
        println!("{line}")
    }))
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
    /// What `open "name"` uses to start apps and open folders and links.
    pub launcher: Option<Box<dyn crate::backend::Launcher>>,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target and no user input.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
            launcher: None,
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    if a.text.is_some() && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    cfg.drive_consent = a.mode == Mode::Drive && a.drive_consent;
    cfg.foreground_elements = a.foreground_elements && a.private.is_none();
    if (a.approve_unknown_focus || a.ask_confirm) && (cfg.drive_consent || a.mode == Mode::Background) {
        cfg.confirm = if a.ask_confirm {
            ConfirmPolicy::Ask
        } else {
            ConfirmPolicy::ApproveFocusUnknown
        };
    }
    if let Some(name) = &a.private {
        // Select once. Capture still checks the bound instance on every frame.
        let display = if cfg.platform.as_deref() == Some("windows") {
            match backends.capture.displays().as_slice() {
                [] => return Err("no display".into()),
                [only] => only.id,
                displays => private_display(hooks.target, displays, &backends.capture.windows())
                    .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
            }
        } else {
            1
        };
        cfg.scope = CaptureScope::Private {
            display,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    if let Some(l) = hooks.launcher {
        c.set_launcher(l);
    }
    let created = c.start(Duration::from_secs(5))?;
    output(format!("session {} with {}", created.session, created.brain));
    if let Some(path) = &a.memory_file {
        let text = std::fs::read_to_string(path).map_err(|e| format!("memory file: {e}"))?;
        c.set_memory(&text.chars().take(MAX_MEMORY_CHARS).collect::<String>())?;
    }
    c.capture_once()?;
    if let Some(provider) = &a.live {
        let spec = (!provider.trim().is_empty()).then_some(provider.trim());
        c.live_start(spec)?;
        let audio = stdin_frames();
        let start = Instant::now();
        let outcome = live_loop(
            &mut c,
            &audio,
            Duration::from_secs(a.seconds),
            || start.elapsed(),
            &mut output,
        );
        let _ = c.live_stop();
        if c.stopped() {
            output("stopped: Esc pressed twice".into());
        }
        let released = c.release_input();
        if !released.is_empty() {
            output(format!("released: {}", released.join(", ")));
        }
        return outcome;
    }
    let outcome = match &a.text {
        None => Ok(()), // a connection check
        Some(text) => {
            match &a.lesson_file {
                Some(path) => c.send_lesson(text, &read_lesson(path)?)?,
                None => c.send_text(text)?,
            }
            let start = Instant::now();
            let answers = a.ask_confirm.then(stdin_frames);
            // stdin stays the app's even without questions: drawings go out only.
            wait_for_task_asking(
                &mut c,
                Duration::from_secs(a.seconds),
                || start.elapsed(),
                answers.as_ref(),
                &mut output,
            )
        }
    };
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    // The questions the safety gate asked and how they were answered.
    for line in c
        .log
        .iter()
        .filter(|l| l.starts_with("confirm ") || l.starts_with("takeover "))
    {
        output(line.clone());
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    outcome
}

fn read_lesson(path: &str) -> Result<crate::protocol::brain::Lesson, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("lesson file: {e}"))?;
    serde_json::from_str(&text).map_err(|e| format!("lesson file: {e}"))
}

/// What the app that started the client sends on stdin, one frame at a
/// time: a kind byte, a big-endian u32 length, then the payload.
#[derive(Debug, Clone, PartialEq)]
pub enum Input {
    /// Kind 1: microphone audio for Live mode, PCM16, 24 kHz, mono.
    Audio(Vec<u8>),
    /// Kind 2: the user's answer to a risk question, `{"id": ..., "approved": ...}`.
    Answer { id: String, approved: bool },
}

const MAX_FRAME: usize = 1 << 20;
/// The brain's limit for `memory.set`.
const MAX_MEMORY_CHARS: usize = 2000;

/// Read one frame. None at the end of the stream or on a malformed frame
/// (the app is gone or confused: stop reading).
pub fn read_frame(r: &mut impl std::io::Read) -> Option<Input> {
    let mut head = [0u8; 5];
    r.read_exact(&mut head).ok()?;
    let len = u32::from_be_bytes([head[1], head[2], head[3], head[4]]) as usize;
    if len > MAX_FRAME {
        return None;
    }
    let mut payload = vec![0u8; len];
    r.read_exact(&mut payload).ok()?;
    match head[0] {
        1 if len % 2 == 0 => Some(Input::Audio(payload)),
        2 => {
            let v: serde_json::Value = serde_json::from_slice(&payload).ok()?;
            Some(Input::Answer {
                id: v.get("id")?.as_str()?.to_string(),
                approved: v.get("approved")?.as_bool()?,
            })
        }
        _ => None,
    }
}

/// Frames from stdin on their own thread. The channel closes when stdin does
/// (the app stopped Live mode, or quit).
pub fn stdin_frames() -> std::sync::mpsc::Receiver<Input> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut stdin = std::io::stdin().lock();
        while let Some(f) = read_frame(&mut stdin) {
            if tx.send(f).is_err() {
                break;
            }
        }
    });
    rx
}

/// Risk questions to the user as `ask {...}` lines, drawings for the app's
/// overlay as `ink {...}` lines (screen coordinates).
fn relay_asks<T: Transport>(c: &mut Client<T>, output: &mut impl FnMut(String)) {
    for ink in std::mem::take(&mut c.new_ink) {
        output(live_line("ink", &ink));
    }
    for (id, summary, countdown_s) in std::mem::take(&mut c.new_asks) {
        output(live_line(
            "ask",
            &serde_json::json!({"id": id, "summary": summary, "countdown_s": countdown_s}),
        ));
    }
}

/// One JSON line per live event, for the app that reads stdout.
pub fn live_line(kind: &str, data: &impl serde::Serialize) -> String {
    format!("{kind} {}", serde_json::to_string(data).unwrap_or_default())
}

/// Live mode until stdin closes, the brain ends the session, Esc twice or
/// `budget` runs out. Audio goes up as it arrives, a frame at the live
/// provider's pace, and results, replies and transcripts come out as they happen.
fn live_loop<T: Transport>(
    c: &mut Client<T>,
    audio: &std::sync::mpsc::Receiver<Input>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    output: &mut impl FnMut(String),
) -> Result<(), String> {
    use std::sync::mpsc::TryRecvError;
    let mut fps = 1.0_f64;
    let mut last_frame = elapsed();
    let (mut shown, mut said) = (c.results.len(), c.said.len());
    loop {
        if elapsed() >= budget {
            return Ok(());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        loop {
            match audio.try_recv() {
                Ok(Input::Audio(chunk)) => c.send_audio(&chunk)?,
                Ok(Input::Answer { id, approved }) => {
                    c.answer_confirm(&id, approved)?;
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return Ok(()),
            }
        }
        match c.pump(Duration::from_millis(20))? {
            Some(BrainEvent::LiveState(s)) => {
                output(live_line(ev::LIVE_STATE, &s));
                if !s.on {
                    return match s.error {
                        Some(e) => Err(format!("live: {e}")),
                        None => Ok(()),
                    };
                }
                if let Some(f) = s.fps.filter(|f| *f > 0.0 && f.is_finite()) {
                    fps = f.min(10.0);
                }
            }
            Some(BrainEvent::LiveTranscript(t)) => output(live_line(ev::LIVE_TRANSCRIPT, &t)),
            Some(BrainEvent::LiveActivity(a)) => output(live_line(ev::LIVE_ACTIVITY, &a)),
            _ => {}
        }
        for r in &c.results[shown..] {
            output(format!(
                "{} ok={} {}",
                r.cmd_id,
                r.ok,
                r.error.as_deref().unwrap_or_default()
            ));
        }
        shown = c.results.len();
        for s in &c.said[said..] {
            output(format!("say: {s}"));
        }
        said = c.said.len();
        relay_asks(c, output);
        for line in c
            .log
            .iter()
            .filter(|l| l.starts_with("confirm "))
            .skip(c.log_confirms_shown)
        {
            output(line.clone());
        }
        c.log_confirms_shown = c.log.iter().filter(|l| l.starts_with("confirm ")).count();
        let now = elapsed();
        if now.saturating_sub(last_frame).as_secs_f64() >= 1.0 / fps {
            c.capture_once()?;
            last_frame = now;
        }
    }
}

/// Answer the brain until the task ends, relaying drawings and risk
/// questions out and, when `answers` is given (--ask-confirm), answers in.
fn wait_for_task_asking<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    answers: Option<&std::sync::mpsc::Receiver<Input>>,
    output: &mut impl FnMut(String),
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            return Err(TASK_TIMEOUT.into());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        while let Some(Ok(input)) = answers.map(|a| a.try_recv()) {
            if let Input::Answer { id, approved } = input {
                c.answer_confirm(&id, approved)?;
            }
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        relay_asks(c, output);
        if c.stopped() {
            return Ok(());
        }
        if let Some(BrainEvent::TaskUpdated(t)) = event {
            match t.state.as_str() {
                "done" => return Ok(()),
                "stopped" => return Err("task stopped".into()),
                _ => {}
            }
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            return Err(TASK_TIMEOUT.into());
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
}

/// Answer the brain until the task ends.
#[cfg(test)]
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    wait_for_task_asking(c, budget, elapsed, None, &mut |_| {})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    fn frame(kind: u8, payload: &[u8]) -> Vec<u8> {
        let mut f = vec![kind];
        f.extend_from_slice(&(payload.len() as u32).to_be_bytes());
        f.extend_from_slice(payload);
        f
    }

    #[test]
    fn stdin_frames_carry_audio_and_answers() {
        let mut bytes = frame(1, &[1, 2, 3, 4]);
        bytes.extend(frame(2, br#"{"id":"c1","approved":true}"#));
        let mut r = std::io::Cursor::new(bytes);
        assert_eq!(read_frame(&mut r), Some(Input::Audio(vec![1, 2, 3, 4])));
        assert_eq!(
            read_frame(&mut r),
            Some(Input::Answer {
                id: "c1".into(),
                approved: true
            })
        );
        assert_eq!(read_frame(&mut r), None, "end of stream");
        let odd = frame(1, &[1, 2, 3]);
        assert_eq!(read_frame(&mut std::io::Cursor::new(odd)), None, "half a sample");
        let mut huge = vec![1u8];
        huge.extend_from_slice(&u32::MAX.to_be_bytes());
        assert_eq!(read_frame(&mut std::io::Cursor::new(huge)), None, "too large");
        let bad = frame(2, br#"{"id":"c1"}"#);
        assert_eq!(
            read_frame(&mut std::io::Cursor::new(bad)),
            None,
            "an answer needs approved"
        );
    }

    #[test]
    fn ask_confirm_goes_with_acting_modes() {
        assert!(parse_args(&s(&["--ask-confirm"])).is_err(), "not in dry-run");
        assert!(
            parse_args(&s(&["--mode", "background", "--ask-confirm"]))
                .unwrap()
                .ask_confirm
        );
        assert!(ConfirmPolicy::Ask.asks(Some("risk")) && ConfirmPolicy::Ask.asks(None));
        assert!(!ConfirmPolicy::Ask.asks(Some("focus_unknown")) && ConfirmPolicy::Ask.answer(Some("focus_unknown")));
        assert!(!ConfirmPolicy::ApproveFocusUnknown.asks(Some("risk")));
    }

    #[test]
    fn live_takes_a_provider_and_no_text() {
        let a = parse_args(&s(&["--fake", "--live", "gemini-live:gemini-4-live"])).unwrap();
        assert_eq!(a.live.as_deref(), Some("gemini-live:gemini-4-live"));
        assert_eq!(
            parse_args(&s(&["--live", ""])).unwrap().live.as_deref(),
            Some(""),
            "the brain's default"
        );
        assert!(
            parse_args(&s(&["--live", "x", "--text", "hi"])).is_err(),
            "Live hears requests"
        );
        assert!(parse_args(&s(&["--live", "a\nb"])).is_err());
        assert!(parse_args(&s(&["--live"])).is_err());
    }

    #[test]
    fn live_lines_are_one_json_object() {
        let t = crate::protocol::LiveTranscript {
            role: "user".into(),
            text: "abre o \"bloco\"".into(),
            is_final: Some(true),
        };
        assert_eq!(
            live_line(ev::LIVE_TRANSCRIPT, &t),
            r#"live.transcript {"role":"user","text":"abre o \"bloco\"","final":true}"#
        );
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err(), "drive without consent");
        assert!(parse_args(&s(&["--drive-consent"])).is_err(), "consent without drive");
        let d = parse_args(&s(&["--mode", "drive", "--drive-consent", "--text", "hi"])).unwrap();
        assert!(d.mode == Mode::Drive && d.drive_consent && !d.approve_unknown_focus);
        assert!(parse_args(&s(&["--approve-unknown-focus"])).is_err(), "not in dry-run");
        assert!(parse_args(&s(&["--mode", "background", "--approve-unknown-focus"])).is_ok());
        let f = parse_args(&s(&["--mode", "drive", "--drive-consent", "--approve-unknown-focus"])).unwrap();
        assert!(f.approve_unknown_focus);
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
