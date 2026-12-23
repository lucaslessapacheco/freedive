//! `open "name"`: what a name means (OS-neutral, tested on any OS).
//!
//! A name is a web link (http, https or mailto, already checked by the
//! brain), one of the user's known folders (in English or Portuguese), or an
//! app the Start menu lists. Nothing else: never a path or a command line.

/// One app of the Start menu (`Get-StartApps`: display name and AppUserModelID).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StartApp {
    pub name: String,
    pub app_id: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Folder {
    Downloads,
    Documents,
    Desktop,
    Pictures,
    Music,
    Videos,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Target {
    Link(String),
    Folder(Folder),
    App(StartApp),
}

/// Lower case, accents folded, only letters, digits and single spaces.
pub fn normalize(s: &str) -> String {
    let folded: String = s
        .to_lowercase()
        .chars()
        .map(|c| match c {
            'á' | 'à' | 'â' | 'ã' | 'ä' => 'a',
            'é' | 'è' | 'ê' | 'ë' => 'e',
            'í' | 'ì' | 'î' | 'ï' => 'i',
            'ó' | 'ò' | 'ô' | 'õ' | 'ö' => 'o',
            'ú' | 'ù' | 'û' | 'ü' => 'u',
            'ç' => 'c',
            'ñ' => 'n',
            c if c.is_alphanumeric() => c,
            _ => ' ',
        })
        .collect();
    folded.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn is_link(name: &str) -> bool {
    let n = name.trim().to_ascii_lowercase();
    n.starts_with("http://") || n.starts_with("https://") || n.starts_with("mailto:")
}

pub fn known_folder(name: &str) -> Option<Folder> {
    Some(match normalize(name).as_str() {
        "downloads" | "download" | "transferencias" | "baixados" => Folder::Downloads,
        "documents" | "documentos" | "meus documentos" => Folder::Documents,
        "desktop" | "area de trabalho" => Folder::Desktop,
        "pictures" | "imagens" | "fotos" => Folder::Pictures,
        "music" | "musicas" | "musica" => Folder::Music,
        "videos" | "video" => Folder::Videos,
        _ => return None,
    })
}

/// The Start menu app a name means: the exact name, else one that starts
/// with it, else one that has all its words, else one whose AppID names that
/// program (`msedge`, a lesson's app); the shortest name in the first tier
/// that has any (`Word` before `Word Mobile`). `.exe` is ignored.
pub fn find_app<'a>(apps: &'a [StartApp], name: &str) -> Option<&'a StartApp> {
    let q = normalize(name.trim().trim_end_matches(".exe").trim_end_matches(".EXE"));
    if q.is_empty() {
        return None;
    }
    let words: Vec<&str> = q.split(' ').collect();
    let tiers: [&dyn Fn(&str) -> bool; 3] = [&|n: &str| n == q, &|n: &str| n.starts_with(&q), &|n: &str| {
        words.iter().all(|w| n.split(' ').any(|part| part.starts_with(w)))
    }];
    for tier in tiers {
        let best = apps
            .iter()
            .filter(|a| tier(&normalize(&a.name)))
            .min_by_key(|a| a.name.chars().count());
        if best.is_some() {
            return best;
        }
    }
    let program = |id: &str| {
        normalize(id)
            .split(' ')
            .any(|w| w == q || w.strip_prefix("windows") == Some(&q))
    };
    apps.iter()
        .filter(|a| q.len() >= 3 && program(&a.app_id))
        .min_by_key(|a| a.name.chars().count())
}

/// The topmost open window of the program called exactly that (`msedge` for
/// msedge.exe). A lesson names its apps so: the window is brought forward
/// even when the Start menu does not list the program.
pub fn window_of(windows: &[(isize, String)], name: &str) -> Option<isize> {
    let stem = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
    let q = stem(name);
    windows
        .iter()
        .find(|(_, exe)| !q.is_empty() && !NOT_AN_APP.contains(&q.as_str()) && stem(exe) == q)
        .map(|(h, _)| *h)
}

/// What `open "name"` opens, or why it cannot.
pub fn resolve(apps: &[StartApp], name: &str) -> Result<Target, String> {
    let name = name.trim();
    if is_link(name) {
        return Ok(Target::Link(name.to_string()));
    }
    if let Some(f) = known_folder(name) {
        return Ok(Target::Folder(f));
    }
    find_app(apps, name)
        .map(|a| Target::App(a.clone()))
        .ok_or_else(|| format!("no app named {name:?} in the Start menu"))
}

/// The `Get-StartApps | ConvertTo-Json` output (an array, or one object).
pub fn parse_start_apps(json: &str) -> Vec<StartApp> {
    let v: serde_json::Value = match serde_json::from_str(json.trim()) {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    let items = match v {
        serde_json::Value::Array(a) => a,
        o @ serde_json::Value::Object(_) => vec![o],
        _ => return Vec::new(),
    };
    items
        .iter()
        .filter_map(|o| {
            let name = o.get("Name")?.as_str()?.trim();
            let id = o.get("AppID")?.as_str()?.trim();
            (!name.is_empty() && !id.is_empty() && !id.chars().any(char::is_control)).then(|| StartApp {
                name: name.to_string(),
                app_id: id.to_string(),
            })
        })
        .collect()
}

/// Processes that host other apps' windows or the shell: never "the app".
const NOT_AN_APP: [&str; 4] = ["explorer", "applicationframehost", "searchhost", "shellexperiencehost"];

/// The window of `app` that is already open, if any: the topmost one whose
/// process name (`chrome` for chrome.exe) is a word of the app's Start menu
/// name ("Google Chrome") or part of its AppID (`...\chrome.exe`,
/// `Microsoft.WindowsNotepad_...!App`). `windows`: (handle, process name),
/// topmost first. Opening an app that is open brings that window forward
/// instead of starting another one.
pub fn running_window(app: &StartApp, windows: &[(isize, String)]) -> Option<isize> {
    let words: Vec<String> = normalize(&app.name).split_whitespace().map(String::from).collect();
    let id = app.app_id.to_lowercase();
    windows.iter().find_map(|(h, exe)| {
        let exe = exe.to_lowercase();
        let exe = exe.trim_end_matches(".exe");
        let fits = exe.len() >= 3
            && !NOT_AN_APP.contains(&exe)
            && (words.iter().any(|w| w == exe) || id.contains(&format!("{exe}.exe")) || id.contains(exe));
        fits.then_some(*h)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn apps() -> Vec<StartApp> {
        [
            ("Bloco de Notas", "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"),
            ("Google Chrome", "Chrome"),
            ("Word", "Microsoft.Office.WINWORD.EXE.15"),
            ("Word Mobile", "Microsoft.Office.Word_8wekyb3d8bbwe!microsoft.word"),
            ("Calculadora", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"),
            (
                "Configurações",
                "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
            ),
        ]
        .iter()
        .map(|(n, i)| StartApp {
            name: n.to_string(),
            app_id: i.to_string(),
        })
        .collect()
    }

    #[test]
    fn names_match_without_case_or_accents() {
        let a = apps();
        assert_eq!(find_app(&a, "bloco de notas").unwrap().name, "Bloco de Notas");
        assert_eq!(find_app(&a, "CONFIGURACOES").unwrap().name, "Configurações");
        assert_eq!(find_app(&a, "chrome").unwrap().name, "Google Chrome", "all words");
        assert_eq!(find_app(&a, "word").unwrap().name, "Word", "exact before longer");
        assert_eq!(find_app(&a, "Calc").unwrap().name, "Calculadora", "a prefix");
        assert_eq!(find_app(&a, "chrome.exe").unwrap().name, "Google Chrome");
        assert!(find_app(&a, "Photoshop").is_none());
        assert!(find_app(&a, "  ").is_none());
    }

    #[test]
    fn a_program_is_found_by_its_window_or_its_app_id() {
        let mut a = apps();
        a.push(StartApp {
            name: "Microsoft Edge".into(),
            app_id: "MSEdge".into(),
        });
        assert_eq!(find_app(&a, "msedge").unwrap().name, "Microsoft Edge");
        assert_eq!(find_app(&a, "winword").unwrap().name, "Word");
        assert_eq!(find_app(&a, "notepad").unwrap().name, "Bloco de Notas");
        assert!(find_app(&a, "erp").is_none());
        let open = [
            (1, "explorer.exe".to_string()),
            (2, "ERP.exe".into()),
            (3, "erp.exe".into()),
        ];
        assert_eq!(window_of(&open, "erp"), Some(2), "the topmost one");
        assert_eq!(window_of(&open, "er"), None, "never part of a name");
        assert_eq!(window_of(&open, "explorer"), None);
        assert_eq!(window_of(&open, ""), None);
    }

    #[test]
    fn links_folders_then_apps() {
        let a = apps();
        assert_eq!(
            resolve(&a, "https://example.com").unwrap(),
            Target::Link("https://example.com".into())
        );
        assert_eq!(resolve(&a, "Downloads").unwrap(), Target::Folder(Folder::Downloads));
        assert_eq!(
            resolve(&a, "Área de Trabalho").unwrap(),
            Target::Folder(Folder::Desktop)
        );
        assert!(matches!(resolve(&a, "Bloco de notas").unwrap(), Target::App(x) if x.name == "Bloco de Notas"));
        assert!(resolve(&a, r"C:\Windows\System32\cmd.exe").is_err(), "never a path");
        assert!(
            resolve(&a, "file:///C:/x").is_err(),
            "only http, https and mailto links"
        );
    }

    #[test]
    fn start_apps_json_is_read_carefully() {
        let two = r#"[{"Name":"Bloco de Notas","AppID":"Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},{"Name":"","AppID":"x"}]"#;
        assert_eq!(parse_start_apps(two).len(), 1, "an entry without a name is skipped");
        let one = r#"{"Name":"Calculadora","AppID":"Calc"}"#;
        assert_eq!(parse_start_apps(one)[0].name, "Calculadora");
        assert!(parse_start_apps("not json").is_empty());
        assert!(
            parse_start_apps(r#"[{"Name":"x","AppID":"a\nb"}]"#).is_empty(),
            "control characters"
        );
    }

    #[test]
    fn an_open_app_is_brought_forward_not_started_again() {
        let chrome = StartApp {
            name: "Google Chrome".into(),
            app_id: "Chrome".into(),
        };
        let notepad = StartApp {
            name: "Bloco de Notas".into(),
            app_id: "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App".into(),
        };
        let word = StartApp {
            name: "Word".into(),
            app_id: r"{6D809377-6AF0-444B-8957-A3773F02200E}\Microsoft Office\root\Office16\WINWORD.EXE".into(),
        };
        let open = [
            (1, "explorer.exe".to_string()),
            (2, "Code.exe".into()),
            (3, "chrome.exe".into()),
            (4, "Notepad.exe".into()),
            (5, "WINWORD.EXE".into()),
        ];
        assert_eq!(running_window(&chrome, &open), Some(3));
        assert_eq!(running_window(&notepad, &open), Some(4));
        assert_eq!(running_window(&word, &open), Some(5));
        let calc = StartApp {
            name: "Calculadora".into(),
            app_id: "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App".into(),
        };
        assert_eq!(running_window(&calc, &open), None, "not open: start it");
        let files = StartApp {
            name: "Explorador de Arquivos".into(),
            app_id: "Microsoft.Windows.Explorer".into(),
        };
        assert_eq!(running_window(&files, &open), None, "the shell is not an app window");
    }
}
