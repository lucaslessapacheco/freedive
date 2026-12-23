//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{AxAction, Backends, Launcher};
use crate::lines::{self, Line};
use crate::media::{self, MediaKind};
use crate::plan::{self, Mapping};
use crate::privacy::{self, CaptureScope, FrameGuard, TargetBinding};
use crate::protocol::*;
use crate::safety::{self, ConfirmPolicy, Decision, InputArbiter, UserEvent};
use crate::transport::{Incoming, Transport};

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "freedive-windows/0.1".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// Full screen: element tables of the window in front (`--foreground-elements`).
    pub foreground_elements: bool,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            foreground_elements: false,
        }
    }
}

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;

const KEEP_FRAMES: usize = 16;
const KEEP_TABLES: usize = 8;

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    b: Backends,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    /// Sequence of the microphone chunks sent in Live mode.
    audio_seq: u32,
    /// How many `confirm ...` log lines Live mode already printed.
    pub log_confirms_shown: usize,
    /// The user's mouse and keys answer a risk question in the app: they do not
    /// count as taking over while one is open, nor shortly after the answer.
    hands_free_until: Option<std::time::Instant>,
    /// Drawings not yet handed to the app's overlay, in screen coordinates.
    pub new_ink: Vec<Value>,
    /// Risk questions waiting for the user (Ask policy): confirm id, summary.
    pending_confirms: Vec<(String, String)>,
    /// Questions not yet shown to the user: confirm id, summary, seconds to answer.
    pub new_asks: Vec<(String, String, f64)>,
    /// Opens apps, folders and links for `open "name"`; None: not supported.
    launcher: Option<Box<dyn Launcher>>,
    frames: VecDeque<(u32, Mapping)>,
    guard: FrameGuard,
    /// Element tables sent, with the process each was read from.
    tables: VecDeque<(String, Vec<AxElement>, TargetBinding)>,
    last_table: Option<(Vec<AxElement>, [u32; 2], TargetBinding)>,
    table_serial: u32,
    arbiter: InputArbiter,
    /// Commands not finished yet, the running one first.
    queue: VecDeque<WireCommand>,
    /// When the `wait` at the front of the queue is over.
    wake: Option<Instant>,
    /// Results not sent yet.
    finished: Vec<CommandResult>,
    stopped: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
}

impl<T: Transport> Client<T> {
    pub fn new(cfg: ClientConfig, t: T, b: Backends) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        Client {
            cfg,
            t,
            b,
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            audio_seq: 0,
            log_confirms_shown: 0,
            launcher: None,
            pending_confirms: Vec::new(),
            new_ink: Vec::new(),
            hands_free_until: None,
            new_asks: Vec::new(),
            frames: VecDeque::new(),
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            queue: VecDeque::new(),
            wake: None,
            finished: Vec::new(),
            stopped: false,
            monitor: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
        }
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// Whose elements a table holds: the bound target in Private mode; on the
    /// whole screen with `foreground_elements`, the window in front (only that
    /// window is read). None: no table.
    fn element_target(&mut self) -> Option<TargetBinding> {
        match self.cfg.scope {
            CaptureScope::Private { .. } => {
                self.b.ax.only_window(None);
                self.binding()
            }
            CaptureScope::FullScreen { .. } if self.cfg.foreground_elements => {
                let front = self.b.capture.foreground();
                self.b.ax.only_window(front.map(|(_, w)| w));
                front.map(|(t, _)| t)
            }
            CaptureScope::FullScreen { .. } => None,
        }
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![CAPABILITIES[0].to_string()];
        if target_app.is_some() {
            capabilities.push(CAPABILITIES[1].to_string()); // element tables need a bound target
        } else if self.cfg.foreground_elements {
            capabilities.push(CAPABILITIES[2].to_string()); // or, on the whole screen, the window in front
        }
        // The brain uses the first display until the frame metadata arrives.
        let mut displays = self.b.capture.displays();
        if self.cfg.platform.as_deref() == Some("windows")
            && let CaptureScope::Private { display, .. } = self.cfg.scope
            && let Some(index) = displays.iter().position(|d| d.id == display)
        {
            displays[..=index].rotate_right(1);
        }
        let create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays,
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.b.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
        };
        self.send(ev::SESSION_CREATE, &create)?;
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if let Some(BrainEvent::SessionCreated(c)) = self.pump(deadline - Instant::now())? {
                return Ok(c);
            }
        }
        Err("no session.created from the brain".into())
    }

    /// Live mode: one always-on realtime session that hears the microphone
    /// (`send_audio`), watches the frames and acts through the usual commands.
    /// `provider` None: the brain's configured live provider.
    pub fn live_start(&mut self, provider: Option<&str>) -> Result<(), String> {
        let start = LiveStart {
            provider: provider.map(str::to_string),
            speak: false,
        };
        self.send(ev::LIVE_START, &start)
    }

    pub fn live_stop(&mut self) -> Result<(), String> {
        self.send(ev::LIVE_STOP, &json!({}))
    }

    /// Microphone audio for Live mode: PCM16, 24 kHz, mono, an even number of bytes.
    pub fn send_audio(&mut self, pcm: &[u8]) -> Result<(), String> {
        if pcm.is_empty() || pcm.len() % 2 != 0 || self.stopped {
            return Ok(());
        }
        self.audio_seq = self.audio_seq.wrapping_add(1);
        let frame = media::encode(MediaKind::AudioIn, self.now(), self.audio_seq, pcm);
        self.t.send_binary(frame)
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Repeat a task the user showed once.
    pub fn send_lesson(&mut self, text: &str, lesson: &crate::protocol::brain::Lesson) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text, "lesson": lesson }))
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent.
    pub fn capture_once(&mut self) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        // Several monitors: full screen shows the one the active window is on,
        // so opening or switching to an app on another monitor moves the view.
        if let CaptureScope::FullScreen { display } = &mut self.cfg.scope
            && let Some(active) = self.b.capture.active_display()
            && active != *display
        {
            self.log.push(format!("display {active}"));
            *display = active;
        }
        let display = self.cfg.scope.display();
        let bounds = self.b.capture.display_bounds(display).ok_or("unknown display")?;
        let windows = self.b.capture.windows();
        let plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        // Commands run in this same loop, so every input acknowledged so far
        // was posted before this instant and none during the grab.
        let captured = self.now();
        let frame = self.b.capture.grab(display, &plan)?;
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: None,
            region: private.then_some(plan.region),
            windows: plan.windows,
            captured: Some(captured),
        };
        self.send(ev::FRAME_META, &meta)?;
        self.frames.push_back((
            seq,
            Mapping {
                region: plan.region,
                frame: size,
            },
        ));
        while self.frames.len() > KEEP_FRAMES {
            self.frames.pop_front();
        }
        if let Some(target) = self.element_target() {
            self.send_table(target, seq, plan.region, size)?;
        }
        Ok(true)
    }

    fn send_table(&mut self, target: TargetBinding, seq: u32, region: [f64; 4], size: [u32; 2]) -> Result<(), String> {
        let tree = self.b.ax.tree(target, region, size)?;
        let (elements, truncated) = privacy::element_table(&tree, target, size);
        if self.last_table.as_ref() == Some(&(elements.clone(), size, target))
            && let Some((table, _, _)) = self.tables.back()
        {
            let table = table.clone();
            return self.send(
                ev::AX_ELEMENTS,
                &AxElements {
                    table,
                    frame_seq: seq,
                    frame: size,
                    elements: None,
                    truncated: None,
                    unchanged: Some(true),
                },
            );
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), elements.clone(), target));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((elements.clone(), size, target));
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
            },
        )
    }

    /// Receive and handle at most one message, and carry on after a `wait`
    /// that is over. Returns early when a `wait` ends before `timeout`.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let left = |t: Instant| t.saturating_duration_since(Instant::now());
        let timeout = self.wake.map_or(timeout, |t| timeout.min(left(t)));
        let text = match self.t.recv(timeout)? {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(_)) => return Ok(None), // agent voice: not in this skeleton
            Some(Incoming::Closed) => return Err("brain closed the session".into()),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text)?;
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Label(l) => {
                if matches!(l.label.as_str(), "Paused" | "Listening") {
                    // The task ended. As on macOS, what is left never runs and
                    // nothing stays held; the brain forgets its holds here too.
                    self.queue.clear();
                    self.wake = None;
                    self.release_input();
                }
                self.labels.push(l.label.clone());
            }
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) if self.cfg.confirm.asks(r.category.as_deref()) && !self.stopped => {
                // The brain waits `countdown_s` for the answer, then reads silence as no.
                self.log.push(format!("confirm ask: {}", r.summary));
                self.pending_confirms.push((r.confirm_id.clone(), r.summary.clone()));
                self.new_asks
                    .push((r.confirm_id.clone(), r.summary.clone(), r.countdown_s));
            }
            BrainEvent::ConfirmRequest(r) => {
                let approved = self.cfg.confirm.answer(r.category.as_deref()) && !self.stopped;
                self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; without one, nothing (no other app is read).
                let (elements, frame) = match (self.binding(), self.frames.back().map(|(_, m)| *m)) {
                    (Some(target), Some(m)) => {
                        let tree = self.b.ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    _ => (Vec::new(), None),
                };
                let app = match &self.cfg.scope {
                    CaptureScope::Private { name, .. } => Some(name.clone()),
                    CaptureScope::FullScreen { .. } => None,
                };
                self.send(
                    ev::AX_RESULT,
                    &AxResult {
                        query_id: q.query_id.clone(),
                        app,
                        elements,
                        frame,
                    },
                )?;
            }
            BrainEvent::TaskUpdated(_)
            | BrainEvent::LiveState(_)
            | BrainEvent::LiveTranscript(_)
            | BrainEvent::LiveActivity(_)
            | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
            // The user moves first: a takeover or Esc twice since the last
            // command NACKs the rest, which then never run.
            if self.poll_user()? != Decision::Ignore {
                break;
            }
            if let Ok(Line::Wait { ms }) = lines::parse(&c.line)
                && !self.stopped
            {
                let now = Instant::now();
                if now < *self.wake.get_or_insert(now + Duration::from_millis(ms)) {
                    break;
                }
                self.wake = None;
            }
            let result = self.execute(&c);
            self.finished.push(result);
            self.queue.pop_front();
        }
        self.send_results()
    }

    fn send_results(&mut self) -> Result<(), String> {
        if self.finished.is_empty() {
            return Ok(());
        }
        let results = std::mem::take(&mut self.finished);
        self.results.extend(results.iter().cloned());
        self.send(ev::COMMAND_RESULTS, &CommandResults { results })
    }

    fn execute(&mut self, c: &WireCommand) -> CommandResult {
        let outcome = self.run(c);
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: false,
                at,
                error: Some(error),
                observed: None,
            },
        }
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if let Line::Draw { shape, label } = &line {
            return self.draw(c, shape, label.clone());
        }
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if line.is_element() {
            return self.run_element(c, &line);
        }
        if matches!(&line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target: what } = &line {
            if target.is_some() {
                // Opening starts another app (a link: the default browser),
                // outside the one the user chose.
                return Err("bad_command: open acts outside the chosen app; use the app's own controls".into());
            }
            return self.open(what);
        }
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let mapping = self
            .frames
            .iter()
            .find(|(s, _)| *s == seq)
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        let events = plan::plan(&line, &mapping)?;
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        match self.b.input.post(&events, self.cfg.mode, target) {
            Ok(via) => Ok(json!({ "via": via })),
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                Err(e)
            }
        }
    }

    /// A v1 drawing for the app's overlay: frame pixels to screen points. In
    /// every mode, Guide and dry-run included: nothing is posted.
    fn draw(&mut self, c: &WireCommand, shape: &lines::Shape, label: Option<String>) -> Result<Value, String> {
        use lines::Shape;
        if let Shape::Clear = shape {
            self.new_ink.push(json!({ "shape": "clear" }));
            return Ok(json!({ "via": "overlay" }));
        }
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let m = self
            .frames
            .iter()
            .find(|(s, _)| *s == seq)
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        let p = |x: i64, y: i64| m.to_global(x, y).map(|(x, y)| [x.round(), y.round()]);
        let scale = m.region[2] / m.frame[0].max(1) as f64;
        let ink = match shape {
            Shape::Point { x, y } => json!({ "shape": "point", "at": p(*x, *y)? }),
            Shape::PointAtTarget => {
                let t = c.target.as_ref().ok_or("bad_command: point #N without a target")?;
                json!({ "shape": "point", "at": p(t.x.round() as i64, t.y.round() as i64)? })
            }
            Shape::Circle { x, y, r } => {
                json!({ "shape": "circle", "at": p(*x, *y)?, "r": (*r as f64 * scale).round() })
            }
            Shape::Arrow { x1, y1, x2, y2 } => {
                json!({ "shape": "arrow", "from": p(*x1, *y1)?, "at": p(*x2, *y2)? })
            }
            Shape::Rect { x, y, w, h } => {
                let a = p(*x, *y)?;
                let b = p(
                    (*x + *w).min(m.frame[0] as i64 - 1),
                    (*y + *h).min(m.frame[1] as i64 - 1),
                )?;
                json!({ "shape": "rect", "at": a, "to": b })
            }
            Shape::Clear => unreachable!(),
        };
        let mut ink = ink;
        if let Some(l) = label {
            ink["label"] = json!(l);
        }
        self.new_ink.push(ink);
        Ok(json!({ "via": "overlay" }))
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.b.input.let_go()
        } else {
            self.b.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    /// The user's memory (preferences, recent tasks) as planner context for
    /// this session; empty clears it.
    pub fn set_memory(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::MEMORY_SET, &json!({ "text": text }))
    }

    /// The user's answer to a risk question (Ask policy). False when the
    /// question is not pending (answered, or never asked).
    pub fn answer_confirm(&mut self, confirm_id: &str, approved: bool) -> Result<bool, String> {
        let Some(i) = self.pending_confirms.iter().position(|(id, _)| id == confirm_id) else {
            return Ok(false);
        };
        let (id, summary) = self.pending_confirms.remove(i);
        self.hands_free_until = Some(std::time::Instant::now() + std::time::Duration::from_secs(2));
        let approved = approved && !self.stopped;
        self.log.push(format!("confirm {approved:?}: {summary}"));
        self.send(
            ev::CONFIRM_REPLY,
            &ConfirmReply {
                confirm_id: id,
                approved,
            },
        )?;
        Ok(true)
    }

    pub fn set_launcher(&mut self, launcher: Box<dyn Launcher>) {
        self.launcher = Some(launcher);
    }

    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    pub fn poll_user(&mut self) -> Result<Decision, String> {
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; acting needs
    /// the client's launcher, and says so when there is none.
    fn open(&mut self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        if let CaptureScope::Private { name: target, .. } = &self.cfg.scope
            && app(name) != app(target)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        if self.cfg.mode == Mode::Guide {
            return Err("bad_command: guide mode never acts".into());
        }
        match self.launcher.as_mut() {
            Some(l) => Ok(json!({ "via": "launcher", "opened": l.open(name)? })),
            None => Err("bad_command: this client cannot open apps or folders yet".into()),
        }
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Value, String> {
        if self.binding().is_none() && !self.cfg.foreground_elements {
            return Err("no_target_app".into()); // full screen without element tables
        }
        if self.cfg.mode == Mode::Guide {
            return Err("bad_command: guide mode never acts".into());
        }
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        let (_, table, target) = self
            .tables
            .iter()
            .find(|(t, _, _)| *t == r.table)
            .ok_or("stale_target")?;
        let (el, target) = (
            table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?,
            *target,
        );
        // The table's window must still be the one it was read from: on the
        // whole screen, the window in front; a different one means the user
        // moved on, and nothing is done there.
        if self.element_target() != Some(target) {
            return Err(if self.binding().is_some() {
                "no_target_app"
            } else {
                "stale_target"
            }
            .into());
        }
        // Re-read: the element must still be there with the same role, name and frame.
        let m = self.frames.back().map(|(_, m)| *m).ok_or("no_frame_mapping")?;
        let tree = self.b.ax.tree(target, m.region, m.frame)?;
        let (now, _) = privacy::element_table(&tree, target, m.frame);
        let same = |e: &AxElement| {
            e.role == el.role
                && (
                    e.title.as_ref(),
                    e.label.as_ref(),
                    e.placeholder.as_ref(),
                    e.id.as_ref(),
                ) == (
                    el.title.as_ref(),
                    el.label.as_ref(),
                    el.placeholder.as_ref(),
                    el.id.as_ref(),
                )
                && (e.x - el.x).abs() <= 1
                && (e.y - el.y).abs() <= 1
                && (e.w - el.w).abs() <= 1
                && (e.h - el.h).abs() <= 1
        };
        let current = now.into_iter().find(same).ok_or("stale_target")?;
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        if current.enabled == Some(false) && action != AxAction::Focus {
            return Err("element_disabled".into());
        }
        let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
        if self.cfg.mode == Mode::DryRun {
            let verb = match action {
                AxAction::Press => "press",
                AxAction::Focus => "focus",
                AxAction::Insert(_) => "insert",
            };
            return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{n}")], "element": read_back }));
        }
        match self.b.ax.act(target, &current, &action) {
            Ok(via) => Ok(json!({ "via": via, "element": read_back })),
            // Some controls refuse the accessibility action (a list option in
            // a page: UI Automation's InvalidOperation). On the whole screen
            // the press becomes a click at the element's centre, the same
            // element just re-read above; never in No app or for typing.
            Err(e) if self.cfg.mode == Mode::Drive && action == AxAction::Press && e != "stale_target" => {
                let (x, y) = (current.x + current.w / 2, current.y + current.h / 2);
                let click = Line::Click {
                    x,
                    y,
                    button: lines::Button::Left,
                    count: 1,
                };
                let events = plan::plan(&click, &m)?;
                let via = self
                    .b
                    .input
                    .post(&events, self.cfg.mode, self.binding())
                    .map_err(|_| e.clone())?;
                self.log
                    .push(format!("ax press failed ({e}); clicked the element's centre instead"));
                Ok(json!({ "via": via, "element": read_back, "fallback": "click" }))
            }
            Err(e) => Err(e),
        }
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover follows the macOS client: it applies while commands are in
    /// flight or the agent holds a key or button, and not in background or
    /// guide mode (the user keeps working elsewhere there). Esc twice applies
    /// in every mode. Both let go of whatever the agent holds.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        // Taking over only interrupts an agent that is acting on the whole
        // screen: dry-run and guide touch nothing, background never moves the
        // user's pointer or keyboard.
        let answering =
            !self.pending_confirms.is_empty() || self.hands_free_until.is_some_and(|t| std::time::Instant::now() < t);
        // Esc twice still stops everything: the arbiter checks it before `busy`.
        let interrupts = self.cfg.mode == Mode::Drive && !answering;
        let busy = interrupts && (!self.queue.is_empty() || !self.b.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        self.log.push(format!("takeover {:?} (tag {})", e.kind, e.tag));
        let released = self.release_input();
        self.wake = None;
        let cmd_ids: Vec<String> = self.queue.drain(..).map(|c| c.cmd_id).collect();
        let at = self.now();
        self.finished.extend(cmd_ids.iter().map(|id| CommandResult {
            cmd_id: id.clone(),
            ok: false,
            at,
            error: Some("bad_command: interrupted by the user".into()),
            observed: None,
        }));
        let nack = InputNack {
            scope,
            cmd_ids,
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        self.send_results()?;
        Ok(d)
    }

    /// `client.state` with the pointer and held keys. `frontmost` is the
    /// frontmost app instance; only the target's name is ever sent.
    pub fn send_state(
        &mut self,
        held: Vec<String>,
        pointer: Point,
        frontmost: Option<TargetBinding>,
    ) -> Result<(), String> {
        let state = ClientState {
            held,
            frontmost_app: privacy::frontmost_for_wire(frontmost, &self.cfg.scope),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
        };
        self.send(ev::CLIENT_STATE, &state)
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        let _ = self.release_input();
    }
}
