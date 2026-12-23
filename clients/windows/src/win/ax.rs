//! UI Automation on the bound target only: ElementFromHandleBuildCache on each
//! of the target's top-level windows with one cache request (control view,
//! subtree), then `uia::to_ax`. Field values are read afterwards for plain
//! text fields only; a password field, and anything under one, is never read.
//!
//! A Store app is read from its CoreWindow (winlist::owner), never from the
//! frame host that draws every Store app.
//!
//! Acting never touches the pointer: InvokePattern, TogglePattern,
//! SelectionItemPattern, ExpandCollapsePattern, ValuePattern.SetValue and
//! SetFocus on the element the session picked from the table, and as the last
//! press choice LegacyIAccessible DoDefaultAction (classic Win32 controls with
//! none of those patterns). One action is chosen in `uia::plan_act`; never a
//! password field.

use std::collections::HashSet;

use freedive_client_core::backend::{Accessibility, AxAction};
use freedive_client_core::privacy::{AxNode, TargetBinding};
use freedive_client_core::protocol::AxElement;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::{
    CUIAutomation, ExpandCollapseState_Expanded, IUIAutomation, IUIAutomationCacheRequest, IUIAutomationElement,
    IUIAutomationExpandCollapsePattern, IUIAutomationInvokePattern, IUIAutomationLegacyIAccessiblePattern,
    IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern, IUIAutomationValuePattern, TreeScope_Subtree,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ControlTypePropertyId,
    UIA_ExpandCollapsePatternId, UIA_HelpTextPropertyId, UIA_InvokePatternId, UIA_IsEnabledPropertyId,
    UIA_IsPasswordPropertyId, UIA_LegacyIAccessiblePatternId, UIA_ListItemControlTypeId, UIA_NamePropertyId,
    UIA_PROPERTY_ID, UIA_ProcessIdPropertyId, UIA_SelectionItemPatternId, UIA_TogglePatternId, UIA_ValuePatternId,
};
use windows::core::BSTR;

use super::probe;
use crate::uia::{self, Patterns, UiaAct, UiaElement, property};
use crate::winlist;

// The pure module's ids are the SDK's: checked when this compiles for Windows.
const _: () = {
    assert!(UIA_BoundingRectanglePropertyId.0 == property::BOUNDING_RECTANGLE);
    assert!(UIA_ProcessIdPropertyId.0 == property::PROCESS_ID);
    assert!(UIA_ControlTypePropertyId.0 == property::CONTROL_TYPE);
    assert!(UIA_NamePropertyId.0 == property::NAME);
    assert!(UIA_IsEnabledPropertyId.0 == property::IS_ENABLED);
    assert!(UIA_AutomationIdPropertyId.0 == property::AUTOMATION_ID);
    assert!(UIA_HelpTextPropertyId.0 == property::HELP_TEXT);
    assert!(UIA_IsPasswordPropertyId.0 == property::IS_PASSWORD);
};

/// Bounds of one read, so a huge app cannot stall the session.
const MAX_NODES: usize = 3000;
const MAX_DEPTH: usize = 40;

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("uia: {what}: {e}")
}

/// How long the first read of a browser window waits for its page: 6 x 150 ms.
const PAGE_TRIES: u32 = 6;
const PAGE_WAIT: std::time::Duration = std::time::Duration::from_millis(150);

/// How long an opened list has to show its options, and a picked option to
/// become the box's value: 10 x 60 ms.
const LIST_TRIES: u32 = 10;
const LIST_WAIT: std::time::Duration = std::time::Duration::from_millis(60);
/// How long a combo box has to show typed text: 4 x 60 ms.
const TEXT_TRIES: u32 = 4;

/// UIA_E_INVALIDOPERATION: the control refused, and did nothing.
const INVALID_OPERATION: i32 = 0x8013_1509_u32 as i32;

pub struct WinAx {
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    /// Live elements of the last read, indexed by `UiaElement::handle`.
    store: Vec<IUIAutomationElement>,
    last: Vec<UiaElement>,
    /// Full screen: only this top-level window is read (the one in front).
    only: Option<isize>,
    /// Browser windows whose page was already waited for.
    woken: HashSet<isize>,
}

impl WinAx {
    pub fn new() -> Result<WinAx, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation"))?;
            let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
            for id in property::CACHED {
                cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(err("cache property"))?;
            }
            cache.SetTreeScope(TreeScope_Subtree).map_err(err("tree scope"))?;
            cache
                .SetTreeFilter(&uia.ControlViewCondition().map_err(err("control view"))?)
                .map_err(err("tree filter"))?;
            Ok(WinAx {
                uia,
                cache,
                store: Vec::new(),
                only: None,
                woken: HashSet::new(),
                last: Vec::new(),
            })
        }
    }

    /// One cached element to the pure struct; its value read only when allowed.
    fn read(&mut self, e: &IUIAutomationElement, under_password: bool, depth: usize) -> Result<UiaElement, String> {
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let control_type = e.CachedControlType().map(|c| c.0).unwrap_or(0); // unknown: "group", never listed as a control
            let is_password = e.CachedIsPassword().map(|b| b.as_bool()).unwrap_or(true); // unknown: treat as secret
            let r = e.CachedBoundingRectangle().unwrap_or_default();
            let mut out = UiaElement {
                handle: self.store.len(),
                control_type,
                name: e.CachedName().map(|s| s.to_string()).unwrap_or_default(),
                automation_id: e.CachedAutomationId().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CachedHelpText().map(|s| s.to_string()).unwrap_or_default(),
                is_enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(false),
                is_password,
                process_id: e.CachedProcessId().unwrap_or(0) as u32,
                // Screen rect for now; mapped to frame pixels by `tree`.
                rect: [
                    r.left as i64,
                    r.top as i64,
                    (r.right - r.left) as i64,
                    (r.bottom - r.top) as i64,
                ],
                ..Default::default()
            };
            self.store.push(e.clone());
            if uia::reads_value(control_type, is_password, under_password)
                && let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                && let Ok(v) = p.CurrentValue()
            {
                out.value = Some(uia::clip_value(&v.to_string()));
            }
            if depth < MAX_DEPTH
                && self.store.len() < MAX_NODES
                && let Ok(children) = e.GetCachedChildren()
            {
                let n = children.Length().unwrap_or(0);
                for i in 0..n {
                    if self.store.len() >= MAX_NODES {
                        break;
                    }
                    if let Ok(c) = children.GetElement(i) {
                        let child = self.read(&c, under_password || is_password, depth + 1)?;
                        out.children.push(child);
                    }
                }
            }
            Ok(out)
        }
    }

    fn patterns(e: &IUIAutomationElement) -> Patterns {
        // SAFETY: pattern queries on a live element; failures mean "not supported".
        unsafe {
            Patterns {
                invoke: e
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .is_ok(),
                toggle: e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .is_ok(),
                selection_item: e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .is_ok(),
                expand_collapse: e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .is_ok(),
                value: e
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .is_ok(),
                default_action: e
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.CurrentDefaultAction())
                    .is_ok_and(|a| !a.is_empty()),
            }
        }
    }
}

/// The current text of a combo box.
fn value_of(e: &IUIAutomationElement) -> Option<String> {
    // SAFETY: a read on a live element; a failure means it has no value.
    unsafe {
        e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            .and_then(|p| p.CurrentValue())
            .ok()
            .map(|v| v.to_string())
    }
}

impl WinAx {
    /// Text for a combo box whose value did not take it. A page's `<select>`
    /// answers SetValue with success and changes nothing (Edge, Chrome): its
    /// list is opened, the option with exactly that name selected, and the
    /// list closed again. The pointer is not used.
    fn pick_option(&self, combo: &IUIAutomationElement, wanted: &str) -> Result<(), String> {
        // SAFETY: pattern calls on a live element of the bound target.
        unsafe {
            let list = combo
                .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                .map_err(|_| "act_refused: the box did not take the text")?;
            if list.CurrentExpandCollapseState() != Ok(ExpandCollapseState_Expanded) {
                list.Expand().map_err(|_| "act_refused: the list did not open")?;
            }
            let is_option = self
                .uia
                .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(UIA_ListItemControlTypeId.0))
                .map_err(err("condition"))?;
            let mut options = Vec::new();
            for _ in 0..LIST_TRIES {
                if let Ok(found) = combo.FindAll(TreeScope_Subtree, &is_option) {
                    options = (0..found.Length().unwrap_or(0))
                        .filter_map(|i| found.GetElement(i).ok())
                        .collect();
                }
                if !options.is_empty() {
                    break;
                }
                std::thread::sleep(LIST_WAIT);
            }
            let names: Vec<String> = options
                .iter()
                .map(|o| o.CurrentName().map(|n| n.to_string()).unwrap_or_default())
                .collect();
            let picked = match uia::option_index(names.iter().map(String::as_str), wanted) {
                Some(i) => options[i]
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .and_then(|p| p.Select())
                    .map_err(|_| "act_refused: the option could not be selected".to_string()),
                None => Err("not_an_option: the list has no option with exactly that name".to_string()),
            };
            let mut taken = picked.is_err();
            for _ in 0..LIST_TRIES {
                if taken || value_of(combo).is_some_and(|v| uia::option_index([v.as_str()], wanted).is_some()) {
                    taken = true;
                    break;
                }
                std::thread::sleep(LIST_WAIT);
            }
            // Some lists close themselves on a pick; closing twice is refused, which is fine.
            let _ = list.Collapse();
            picked?;
            if taken {
                Ok(())
            } else {
                Err("act_refused: the option did not stay selected".into())
            }
        }
    }
}

fn map_rects(e: &mut UiaElement, region: [f64; 4], frame: [u32; 2]) {
    let r = e.rect;
    e.rect = uia::frame_rect([r[0] as f64, r[1] as f64, r[2] as f64, r[3] as f64], region, frame);
    for c in &mut e.children {
        map_rects(c, region, frame);
    }
}

impl Accessibility for WinAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.store.clear();
        self.last.clear();
        if probe::start_time(target.pid) != Some(target.start_time) {
            return Err("uia: the target app exited".into());
        }
        // Only the target's own top-level windows: no other process is read.
        let windows = probe::windows();
        for (hwnd, _) in winlist::paint_order(&windows, target).into_iter().rev() {
            if self.only.is_some_and(|w| w != hwnd) {
                continue; // full screen: the window in front only, not the app's others
            }
            // A Store app is read from its CoreWindow: the frame around it
            // belongs to the frame host, and to_ax drops other processes' nodes.
            let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid {
                continue; // changed owner between the list and the read
            }
            // SAFETY: a window of the target, checked just above.
            let root = match unsafe { self.uia.ElementFromHandleBuildCache(probe::hwnd(root), &self.cache) } {
                Ok(r) => r,
                Err(_) => continue, // closed between the list and the read
            };
            let mut e = self.read(&root, false, 0)?;
            // Chromium (Edge, Chrome, Electron) builds the page's tree only
            // after someone asks: the first read has the title bar alone, and
            // a click on the page would have no name. Waited for once per window.
            if self.woken.insert(hwnd) && probe::class_name(probe::hwnd(hwnd)).starts_with(uia::CHROMIUM_CLASS) {
                for _ in 0..PAGE_TRIES {
                    if uia::has_page(&e) {
                        break;
                    }
                    std::thread::sleep(PAGE_WAIT);
                    // SAFETY: as above.
                    let Ok(r) = (unsafe {
                        self.uia
                            .ElementFromHandleBuildCache(probe::hwnd(probe::owner_of(probe::hwnd(hwnd)).1), &self.cache)
                    }) else {
                        break;
                    };
                    e = self.read(&r, false, 0)?;
                }
            }
            map_rects(&mut e, region, frame);
            self.last.push(e);
        }
        let start = probe::memo_start_time();
        Ok(self.last.iter().map(|e| uia::to_ax(e, &start)).collect())
    }

    fn only_window(&mut self, window: Option<isize>) {
        self.only = window;
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let start = probe::memo_start_time();
        let found = uia::locate(&self.last, element, &start, target)
            .ok_or("stale_target")?
            .clone();
        let live = self.store.get(found.handle).ok_or("stale_target")?.clone();
        let mut e = found;
        e.patterns = Self::patterns(&live);
        // The current text, to append to (never read for a password field:
        // plan_act refuses those before anything is read or written).
        let current = if matches!(action, AxAction::Insert(_)) && !e.is_password {
            // SAFETY: ValuePattern on a live, non-password element of the target.
            unsafe {
                let p = live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .ok();
                if let Some(p) = &p
                    && p.CurrentIsReadOnly().map(|b| b.as_bool()).unwrap_or(true)
                {
                    return Err("bad_command: the field is read-only".into());
                }
                p.and_then(|p| p.CurrentValue().ok()).map(|v| v.to_string())
            }
        } else {
            None
        };
        let act = uia::plan_act(&e, action, current.as_deref())?;
        let combo = e.control_type == uia::control::COMBO_BOX;
        // SAFETY: pattern calls on a live element of the bound target.
        unsafe {
            match &act {
                UiaAct::Invoke => live
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .and_then(|p| p.Invoke()),
                UiaAct::Toggle => live
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .and_then(|p| p.Toggle()),
                UiaAct::Select => live
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .and_then(|p| p.Select()),
                UiaAct::Expand => live
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .and_then(|p| {
                        // Like a click: an open list closes. Expanding it again is refused.
                        if p.CurrentExpandCollapseState() == Ok(ExpandCollapseState_Expanded) {
                            p.Collapse()
                        } else {
                            p.Expand()
                        }
                    }),
                UiaAct::DefaultAction => live
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.DoDefaultAction()),
                UiaAct::Focus => live.SetFocus(),
                UiaAct::SetValue(v) => live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .and_then(|p| p.SetValue(&BSTR::from(v.as_str()))),
            }
        }
        .map_err(|e| {
            if e.code().0 == INVALID_OPERATION {
                "act_refused: the element refused the action".into()
            } else {
                err("act")(e)
            }
        })
        .or_else(|e: String| {
            if combo && matches!(act, UiaAct::SetValue(_)) {
                Ok(())
            } else {
                Err(e)
            }
        })?;
        // A combo box says it took the text even when it did not: read it back,
        // giving the app a moment. Any change means it took the text (some
        // reformat it); only a value that stays put sends us to its list.
        if let UiaAct::SetValue(v) = &act
            && combo
        {
            let same = |now: &str| uia::option_index([now], v).is_some();
            let mut took = false;
            for i in 0..=TEXT_TRIES {
                let now = value_of(&live);
                took = now != current || now.as_deref().is_some_and(same);
                if took || i == TEXT_TRIES {
                    break;
                }
                std::thread::sleep(LIST_WAIT);
            }
            if !took {
                self.pick_option(&live, v)?;
            }
        }
        Ok(act.via())
    }
}
