//! `--teach`: watch the user do a task once and write it down as steps. Pure:
//! `win::teach` feeds the hooks' events and answers what is under the pointer.
//!
//! A step names the control (role and name), as an element table would. What
//! the user types is never recorded key by key: when they leave the field, its
//! whole text is read once. A password field is never read, only said to be
//! one (`yours`), so the app can give that part back to the user.

use freedive_client_core::protocol::brain::{LessonAction, LessonStep};

/// One event from the low-level hooks, with what the session's monitor drops.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Raw {
    Down {
        button: Button,
        x: i32,
        y: i32,
    },
    /// The wheel's own units (120 a notch, less on a touchpad), up is positive.
    Wheel {
        delta: i32,
        x: i32,
        y: i32,
    },
    Key {
        vk: u32,
        down: bool,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Button {
    Left,
    Right,
}

/// A control on the screen, as the step will name it.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Seen {
    pub app: String,
    pub window: String,
    /// "" when nothing with a use is there.
    pub role: String,
    pub title: Option<String>,
    pub label: Option<String>,
    pub id: Option<String>,
    pub secure: bool,
    /// Its centre as a share of the screen it is on.
    pub at: [f64; 2],
    /// The backend's own handle of the live element.
    pub handle: usize,
}

impl Seen {
    fn named(&self) -> bool {
        self.title.is_some() || self.label.is_some() || self.id.is_some()
    }
    fn takes_text(&self) -> bool {
        matches!(self.role.as_str(), "field" | "combobox" | "document")
    }
    fn same(&self, o: &Seen) -> bool {
        self.app == o.app && self.role == o.role && self.title == o.title && self.id == o.id && self.at == o.at
    }
}

/// What the recorder can look at.
pub trait Eyes {
    /// The control under a point: the nearest one up the tree that does
    /// something and has a name. None: a window that is not the task
    /// (FreeDive's own, the taskbar, the Start menu, the desktop).
    fn at(&mut self, x: i32, y: i32) -> Option<Seen>;
    /// The control with the keyboard focus.
    fn focused(&mut self) -> Option<Seen>;
    /// A text field's whole text; None when it cannot be read. Never asked
    /// for a password field.
    fn text(&mut self, seen: &Seen) -> Option<String>;
}

/// What the recorder says as the user goes.
#[derive(Debug, Clone, PartialEq)]
pub enum Taught {
    Step(LessonStep),
    /// The user typed in a password field: nothing was read.
    Yours(LessonStep),
}

const VK_TAB: u32 = 0x09;
const VK_RETURN: u32 = 0x0D;
const VK_ESCAPE: u32 = 0x1B;
const VK_DELETE: u32 = 0x2E;
const VK_BACK: u32 = 0x08;
const VK_SPACE: u32 = 0x20;
/// The longest text a lesson keeps (the brain's limit for one `type`).
const MAX_TEXT: usize = 2000;
const MAX_NAME: usize = 200;
/// A second click on the same control this soon makes it a double click.
const DOUBLE_S: f64 = 0.5;
/// After this long without a key, the field is read again, so its text is
/// known even when the click that leaves it also clears it.
const QUIET_S: f64 = 0.15;

struct Typing {
    field: Seen,
    text: Option<String>,
    last_key: f64,
    fresh: bool,
}

#[derive(Default)]
pub struct Teacher {
    ctrl: bool,
    alt: bool,
    shift: bool,
    win: bool,
    typing: Option<Typing>,
    /// Held back a moment: it becomes a double click, or a longer scroll.
    held: Option<(LessonStep, Option<Seen>, f64)>,
}

fn clip(s: &Option<String>) -> Option<String> {
    s.as_ref().map(|s| s.chars().take(MAX_NAME).collect())
}

fn step(action: LessonAction, seen: &Seen) -> LessonStep {
    let known = !seen.role.is_empty();
    LessonStep {
        action,
        app: Some(seen.app.chars().take(MAX_NAME).collect()),
        window: Some(seen.window.chars().take(MAX_NAME).collect()),
        role: known.then(|| seen.role.clone()),
        title: clip(&seen.title),
        label: clip(&seen.label),
        id: clip(&seen.id),
        value: None,
        at: Some(seen.at),
        ticks: None,
    }
}

/// A key the lesson repeats as a key, by the brain's name for it. Letters and
/// digits only with Ctrl or Alt: without them they are typing.
fn key_name(vk: u32) -> Option<String> {
    Some(match vk {
        VK_RETURN => "return".into(),
        VK_ESCAPE => "escape".into(),
        VK_DELETE => "delete".into(),
        0x21 => "pageup".into(),
        0x22 => "pagedown".into(),
        0x23 => "end".into(),
        0x24 => "home".into(),
        0x25 => "left".into(),
        0x26 => "up".into(),
        0x27 => "right".into(),
        0x28 => "down".into(),
        0x70..=0x7B => format!("f{}", vk - 0x6F),
        0x30..=0x39 | 0x41..=0x5A => char::from_u32(vk)?.to_ascii_lowercase().to_string(),
        _ => return None,
    })
}

/// Keys that change a field's text.
fn types(vk: u32) -> bool {
    matches!(vk, VK_BACK | VK_DELETE | VK_SPACE | 0x30..=0x39 | 0x41..=0x5A | 0x60..=0x6F | 0xBA..=0xC0 | 0xDB..=0xDF | 0xE2 | 0xE7)
}

impl Teacher {
    pub fn feed(&mut self, raw: Raw, t: f64, eyes: &mut dyn Eyes) -> Vec<Taught> {
        let mut out = Vec::new();
        match raw {
            Raw::Down { button, x, y } => {
                self.leave_field(eyes, &mut out);
                if let Some(seen) = eyes.at(x, y) {
                    self.click(button, seen, t, &mut out);
                } else {
                    self.let_go(&mut out);
                }
            }
            Raw::Wheel { delta, x, y } => {
                self.leave_field(eyes, &mut out);
                match &mut self.held {
                    Some((s, _, at)) if s.action == LessonAction::Scroll => {
                        s.ticks = Some(s.ticks.unwrap_or(0) + delta);
                        *at = t;
                    }
                    _ => {
                        self.let_go(&mut out);
                        if let Some(seen) = eyes.at(x, y) {
                            let mut s = step(LessonAction::Scroll, &seen);
                            (s.role, s.title, s.label, s.id) = (None, None, None, None);
                            s.ticks = Some(delta); // notches once it ends
                            self.held = Some((s, None, t));
                        }
                    }
                }
            }
            Raw::Key { vk, down } => self.key(vk, down, t, eyes, &mut out),
        }
        out
    }

    /// Between events: reads a field that went quiet, and lets go of a click
    /// that did not become a double click.
    pub fn tick(&mut self, t: f64, eyes: &mut dyn Eyes) -> Vec<Taught> {
        let mut out = Vec::new();
        // A click into a field waits: typing there makes it needless.
        let into_field = |s: &Option<Seen>| s.as_ref().is_some_and(Seen::takes_text);
        if self
            .held
            .as_ref()
            .is_some_and(|(_, seen, at)| t - at > DOUBLE_S && !into_field(seen))
        {
            self.let_go(&mut out);
        }
        if let Some(ty) = &mut self.typing
            && !ty.fresh
            && t - ty.last_key > QUIET_S
        {
            if !ty.field.secure {
                ty.text = eyes.text(&ty.field).or(ty.text.take());
            }
            ty.fresh = true;
        }
        out
    }

    /// The user is done: what was still being typed becomes a step.
    pub fn finish(&mut self, eyes: &mut dyn Eyes) -> Vec<Taught> {
        let mut out = Vec::new();
        self.leave_field(eyes, &mut out);
        self.let_go(&mut out);
        out
    }

    fn let_go(&mut self, out: &mut Vec<Taught>) {
        let Some((mut s, _, _)) = self.held.take() else { return };
        if let Some(delta) = s.ticks {
            let ticks = (delta as f64 / 120.0).round().clamp(-100.0, 100.0) as i32;
            if ticks == 0 {
                return;
            }
            s.ticks = Some(ticks);
        }
        out.push(Taught::Step(s));
    }

    fn click(&mut self, button: Button, seen: Seen, t: f64, out: &mut Vec<Taught>) {
        if button == Button::Left
            && let Some((s, Some(before), at)) = &mut self.held
            && s.action == LessonAction::Press
            && t - *at <= DOUBLE_S
            && before.same(&seen)
        {
            // A field takes one click however many it got: selecting a word is not a step.
            if !seen.takes_text() {
                s.action = LessonAction::Double;
            }
            return self.let_go(out);
        }
        self.let_go(out);
        let useful = !seen.role.is_empty() && (seen.named() || seen.takes_text());
        let action = match (useful, button) {
            (false, _) => LessonAction::Unclear,
            (true, Button::Left) => LessonAction::Press,
            (true, Button::Right) => LessonAction::Right,
        };
        self.held = Some((step(action, &seen), Some(seen), t));
    }

    fn leave_field(&mut self, eyes: &mut dyn Eyes, out: &mut Vec<Taught>) {
        let Some(ty) = self.typing.take() else { return };
        // The click that focused the field says nothing the typing does not.
        if let Some((s, Some(before), _)) = &self.held
            && s.action == LessonAction::Press
            && before.same(&ty.field)
        {
            self.held = None;
        }
        self.let_go(out);
        if ty.field.secure {
            return out.push(Taught::Yours(step(LessonAction::Unclear, &ty.field)));
        }
        let now = eyes.text(&ty.field);
        // Cleared by the very click or key that left it: what it held before.
        let text = match (now, ty.text) {
            (Some(n), Some(before)) if n.is_empty() && ty.fresh => before,
            (Some(n), _) => n,
            (None, Some(before)) => before,
            (None, None) => return out.push(Taught::Step(step(LessonAction::Unclear, &ty.field))),
        };
        let mut s = step(LessonAction::Type, &ty.field);
        s.value = Some(text.chars().take(MAX_TEXT).collect());
        out.push(Taught::Step(s));
    }

    fn key(&mut self, vk: u32, down: bool, t: f64, eyes: &mut dyn Eyes, out: &mut Vec<Taught>) {
        match vk {
            0x10 | 0xA0 | 0xA1 => return self.shift = down,
            0x11 | 0xA2 | 0xA3 => return self.ctrl = down,
            0x12 | 0xA4 | 0xA5 => return self.alt = down,
            0x5B | 0x5C => return self.win = down,
            _ if !down => return,
            _ => {}
        }
        // Alt+Tab, Win+anything: moving between windows. Each step says its own app.
        if self.win || vk == VK_TAB || (self.alt && !self.ctrl) && matches!(vk, VK_ESCAPE | VK_SPACE) {
            return self.leave_field(eyes, out);
        }
        // AltGr (Ctrl and Alt together) types a character.
        let alt_gr = self.ctrl && self.alt;
        let edits = self.ctrl && !self.alt && matches!(vk, 0x41 | 0x43 | 0x56 | 0x58 | 0x59 | 0x5A); // Ctrl+A C V X Y Z
        let plain = (!self.ctrl && !self.alt) || alt_gr;
        let moves = plain && matches!(vk, 0x23..=0x28);
        if (types(vk) && plain) || edits || (moves && self.typing.is_some()) {
            if let Some(ty) = &mut self.typing {
                (ty.last_key, ty.fresh) = (t, false);
                return;
            }
            if let Some(field) = eyes.focused().filter(Seen::takes_text) {
                let text = None;
                // Ctrl+C in a field reads it, it does not change it.
                if !(edits && vk == 0x43) {
                    self.typing = Some(Typing {
                        field,
                        text,
                        last_key: t,
                        fresh: false,
                    });
                    return;
                }
            }
        }
        let Some(name) = key_name(vk) else { return };
        if plain && !self.shift && matches!(vk, 0x30..=0x39 | 0x41..=0x5A) {
            return; // a letter outside any field
        }
        self.leave_field(eyes, out);
        self.let_go(out);
        let Some(seen) = eyes.focused() else { return };
        let mut s = step(LessonAction::Key, &seen);
        (s.role, s.title, s.label, s.id, s.at) = (None, None, None, None, None);
        let mut keys = Vec::new();
        for (on, k) in [(self.ctrl, "control"), (self.alt, "option"), (self.shift, "shift")] {
            if on {
                keys.push(k.to_string());
            }
        }
        keys.push(name);
        s.value = Some(keys.join("+"));
        out.push(Taught::Step(s));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    #[derive(Default)]
    struct Screen {
        spots: HashMap<(i32, i32), Seen>,
        focus: Option<Seen>,
        texts: HashMap<usize, String>,
        read: Vec<usize>,
    }

    impl Eyes for Screen {
        fn at(&mut self, x: i32, y: i32) -> Option<Seen> {
            self.spots.get(&(x, y)).cloned()
        }
        fn focused(&mut self) -> Option<Seen> {
            self.focus.clone()
        }
        fn text(&mut self, seen: &Seen) -> Option<String> {
            assert!(!seen.secure, "a password field is never read");
            self.read.push(seen.handle);
            self.texts.get(&seen.handle).cloned()
        }
    }

    fn seen(role: &str, title: &str, handle: usize) -> Seen {
        Seen {
            app: "erp".into(),
            window: "Cadastro".into(),
            role: role.into(),
            title: (!title.is_empty()).then(|| title.into()),
            at: [0.1 * handle as f64, 0.5],
            handle,
            ..Default::default()
        }
    }

    fn screen() -> Screen {
        let mut s = Screen::default();
        s.spots.insert((1, 1), seen("field", "Nome", 1));
        s.spots.insert((2, 2), seen("button", "Salvar", 2));
        s.spots.insert((3, 3), seen("row", "Pedido 7", 3));
        s.spots.insert((4, 4), seen("", "", 4));
        s
    }

    fn click(x: i32) -> Raw {
        Raw::Down {
            button: Button::Left,
            x,
            y: x,
        }
    }

    fn press(t: &mut Teacher, vk: u32, at: f64, s: &mut Screen) -> Vec<Taught> {
        let mut out = t.feed(Raw::Key { vk, down: true }, at, s);
        out.extend(t.feed(Raw::Key { vk, down: false }, at, s));
        out
    }

    fn brief(all: &[Taught]) -> Vec<String> {
        all.iter()
            .map(|t| match t {
                Taught::Step(s) => format!(
                    "{:?} {} {}",
                    s.action,
                    s.title.as_deref().unwrap_or("-"),
                    s.value
                        .clone()
                        .unwrap_or_else(|| s.ticks.map(|n| n.to_string()).unwrap_or_default())
                )
                .trim_end()
                .to_string(),
                Taught::Yours(_) => "yours".into(),
            })
            .collect()
    }

    #[test]
    fn a_form_becomes_one_step_per_field_and_one_per_click() {
        let (mut t, mut s) = (Teacher::default(), screen());
        let mut out = t.feed(click(1), 0.0, &mut s);
        s.focus = Some(seen("field", "Nome", 1));
        for (i, vk) in [0x41, 0x4E, 0x41].into_iter().enumerate() {
            out.extend(press(&mut t, vk, 0.6 + i as f64 * 0.05, &mut s));
        }
        s.texts.insert(1, "Ana".into());
        out.extend(t.tick(1.0, &mut s));
        out.extend(t.feed(click(2), 2.0, &mut s));
        out.extend(t.finish(&mut s));
        assert_eq!(brief(&out), ["Type Nome Ana", "Press Salvar"]);
    }

    #[test]
    fn a_field_cleared_by_the_enter_that_sent_it_keeps_its_text() {
        let (mut t, mut s) = (Teacher::default(), screen());
        s.focus = Some(seen("field", "Busca", 1));
        s.texts.insert(1, "euro".into());
        press(&mut t, 0x45, 0.0, &mut s);
        t.tick(0.5, &mut s);
        s.texts.insert(1, String::new());
        let out = press(&mut t, VK_RETURN, 0.6, &mut s);
        assert_eq!(brief(&out), ["Type Busca euro", "Key - return"]);
    }

    #[test]
    fn a_password_is_never_read() {
        let (mut t, mut s) = (Teacher::default(), screen());
        s.focus = Some(Seen {
            secure: true,
            ..seen("field", "Senha", 5)
        });
        press(&mut t, 0x41, 0.0, &mut s);
        t.tick(1.0, &mut s);
        let out = t.feed(click(2), 2.0, &mut s);
        assert_eq!(brief(&out), ["yours"]);
        assert!(s.read.is_empty());
    }

    #[test]
    fn two_quick_clicks_are_a_double_click_and_two_slow_ones_are_two() {
        let (mut t, mut s) = (Teacher::default(), screen());
        let mut out = t.feed(click(3), 0.0, &mut s);
        out.extend(t.feed(click(3), 0.2, &mut s));
        assert_eq!(brief(&out), ["Double Pedido 7"]);
        let mut out = t.feed(click(3), 5.0, &mut s);
        out.extend(t.tick(6.0, &mut s));
        out.extend(t.feed(click(3), 7.0, &mut s));
        out.extend(t.finish(&mut s));
        assert_eq!(brief(&out), ["Press Pedido 7", "Press Pedido 7"]);
    }

    #[test]
    fn what_has_no_name_is_said_to_be_unclear_and_other_windows_are_not_steps() {
        let (mut t, mut s) = (Teacher::default(), screen());
        let mut out = t.feed(click(4), 0.0, &mut s);
        out.extend(t.feed(click(9), 1.0, &mut s)); // the taskbar, FreeDive itself
        out.extend(t.finish(&mut s));
        assert_eq!(brief(&out), ["Unclear -"]);
    }

    #[test]
    fn shortcuts_are_keys_and_wheel_turns_add_up() {
        let (mut t, mut s) = (Teacher::default(), screen());
        s.focus = Some(seen("document", "Relatório", 1));
        let mut out = t.feed(Raw::Key { vk: 0xA2, down: true }, 0.0, &mut s);
        out.extend(press(&mut t, 0x53, 0.1, &mut s)); // Ctrl+S
        out.extend(t.feed(Raw::Key { vk: 0xA2, down: false }, 0.2, &mut s));
        out.extend(t.feed(Raw::Wheel { delta: -60, x: 2, y: 2 }, 1.0, &mut s));
        out.extend(t.feed(
            Raw::Wheel {
                delta: -300,
                x: 2,
                y: 2,
            },
            1.1,
            &mut s,
        ));
        out.extend(t.feed(Raw::Key { vk: 0xA4, down: true }, 3.0, &mut s));
        out.extend(press(&mut t, VK_TAB, 3.1, &mut s)); // Alt+Tab
        out.extend(t.finish(&mut s));
        assert_eq!(brief(&out), ["Key - control+s", "Scroll - -3"]);
    }

    #[test]
    fn pasting_counts_as_typing_and_a_letter_outside_a_field_does_not() {
        let (mut t, mut s) = (Teacher::default(), screen());
        s.focus = Some(seen("button", "Salvar", 2));
        assert!(press(&mut t, 0x41, 0.0, &mut s).is_empty());
        s.focus = Some(seen("field", "CNPJ", 1));
        s.texts.insert(1, "colado".into());
        t.feed(Raw::Key { vk: 0xA2, down: true }, 1.0, &mut s);
        press(&mut t, 0x56, 1.1, &mut s);
        t.feed(Raw::Key { vk: 0xA2, down: false }, 1.2, &mut s);
        assert_eq!(brief(&t.finish(&mut s)), ["Type CNPJ colado"]);
    }
}
