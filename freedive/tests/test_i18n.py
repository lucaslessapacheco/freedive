"""The interface in English: every text the user reads has its translation.

A new text in tr("..."), in the window's HTML or in its script fails here
until lang_en.json has it, and so does a Portuguese text nobody marked.
"""

import ast
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import companion  # noqa: E402
import freedive_core as core  # noqa: E402
import i18n  # noqa: E402
import instant  # noqa: E402
import routines  # noqa: E402

PY = sorted([*APP.glob("*.py"), APP / "freedive_app.pyw"])
UI = (APP / "ui.html").read_text(encoding="utf-8")
HTML, SCRIPT = UI[: UI.index("<script>")], UI[UI.index("<script>") :]
ACCENT = re.compile(r"[À-ÖØ-öø-ú]")
# Portuguese on purpose: words the user says or writes, and names in the
# language they are in ("Português" in the language list).
NOT_SHOWN = {"Português", "Português (Brasil)"}
SPOKEN_FILES = {"instant.py", "routines.py", "numbered.py"}


def tables() -> set[str]:
    """Texts kept in tables, translated where they are shown."""
    out = {x for p in core.PROVIDERS.values() for x in (p.label, p.hint)}
    out |= {f.label for f in core.FAMILIES} | set(core.VOICE_ENGINES.values()) | set(core.MODES.values())
    out |= {v[0] for v in core.VOICE_MODELS.values()} | {v[0] for v in core.LIVE_PROVIDERS.values()}
    out |= set(core.BAR_MODES.values()) | {x for v in core._HOWTO.values() for x in v} | {core.SPOKEN_HINT}
    out |= {v for v in companion.WORDS.values() if v} | {companion.COUNTDOWN, companion.CANCEL_HINT}
    out |= {v[0] for v in (*instant.APPS.values(), *instant.FOLDERS.values())}
    out |= {"segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"}
    return out


def python_texts() -> set[str]:
    out = set()
    for path in PY:
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "tr" and isinstance(n.args[0], ast.Constant):
                out.add(n.args[0].value)
    return out


class Texts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.skip = set(), 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag == "style"
        self.found |= {v for k, v in attrs if k in ("title", "aria-label", "placeholder") and v}

    def handle_endtag(self, tag):
        self.skip -= tag == "style"

    def handle_data(self, data):
        if not self.skip and re.search(r"[A-Za-zÀ-ú]{2}", data):
            self.found.add(data.strip())


def page_texts() -> set[str]:
    p = Texts()
    p.feed(HTML[HTML.index("<body>") :])
    return p.found


def tagged(script: str) -> set[str]:
    """The keys of L`...${x}...` texts: "Baixando: {0}%"."""
    out = set()
    for m in re.finditer(r"\bL`", script):
        i, key, n = m.end(), "", 0
        while script[i] != "`":
            if script.startswith("${", i):
                depth, i = 1, i + 2
                while depth:
                    depth += {"{": 1, "}": -1}.get(script[i], 0)
                    i += 1
                key, n = key + "{%d}" % n, n + 1
            else:
                key, i = key + script[i], i + 1
        out.add(key)
    return out


def script_texts() -> set[str]:
    code = SCRIPT[SCRIPT.index("const api") :]
    return set(re.findall(r"\bL\('([^']*)'\)", code)) | tagged(code)


# The same in both languages: names, key names, units.
SAME = re.compile(
    r"^(?:FreeDive|Esc|English|ChatGPT|Claude|OpenRouter|Google Gemini|Ollama|(?:ChatGPT|Claude) · (?:CLI|API)|Total"
    r"|OpenAI Realtime|Gemini Live \(Google\)|npm install .*|Ctrl \+ Alt \+ [VM]|Zoom normal|Word|Excel|PowerPoint"
    r"|WhatsApp|Teams|Spotify|VS Code|Firefox|Google Chrome|Microsoft Edge|Downloads|Tema|60|CLI)$"
)


def every_text() -> set[str]:
    return (tables() | python_texts() | page_texts() | script_texts()) - NOT_SHOWN


def test_every_text_has_its_english():
    missing = sorted(x for x in every_text() if x not in i18n.EN and not SAME.match(x))
    assert not missing, "add to freedive/app/lang_en.json:\n" + "\n".join(repr(m) for m in missing)


def test_no_translation_is_left_behind():
    stale = sorted(set(i18n.EN) - every_text())
    assert not stale, "no longer in the app:\n" + "\n".join(repr(m) for m in stale)


def test_translations_keep_the_values_and_are_english():
    holes = re.compile(r"\{(\w+)[^}]*\}")
    for pt, en in i18n.EN.items():
        extra = set(holes.findall(en)) - set(holes.findall(pt))
        assert not extra, (pt, en)
        lost = set(holes.findall(pt)) - set(holes.findall(en)) - {"s"}  # {s}: the Portuguese plural
        assert not lost, (pt, en)
        assert not ACCENT.search(en), en
        assert pt[:1].isspace() == en[:1].isspace() and pt[-1:].isspace() == en[-1:].isspace(), (pt, en)


def test_no_portuguese_text_is_left_unmarked():
    known = every_text()
    for path in PY:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Constant) and isinstance(n.value, str)) or id(n) in docs:
                continue
            if path.name in SPOKEN_FILES and n.value not in known:
                continue
            words = ACCENT.search(n.value) and not re.search(r"[\\|]", n.value)  # a pattern is not shown
            assert not words or n.value in known, f"{path.name}:{n.lineno}: {n.value!r} is not in tr()"
    code = re.sub(r"(?m)^\s*//.*$|\s// .*$", "", SCRIPT)
    code = re.sub(r"\bL\('[^']*'\)", "", code)
    for key in sorted(tagged(code), key=len, reverse=True):
        for piece in re.split(r"\{\d\}", key):
            code = code.replace(piece, "") if ACCENT.search(piece) else code
    left = [ln.strip()[:120] for ln in code.splitlines() if ACCENT.search(ln)]
    assert not left, left


@pytest.fixture
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("pt-BR")


def test_steps_and_answers_in_english(english):
    assert core.describe_command('type #7 "Ana\\n"') == ("act", "Typing “Ana” in element #7 and pressing Enter")
    assert core.describe_command("press #4")[1] == "Pressing element #4"
    assert core.describe_command('click 10 20 (button "Save")')[1] == "Clicking “Save”"
    assert instant.match("scroll down").label == "Scroll down"
    assert instant.match("open downloads").label == "Open the Downloads folder"
    with pytest.raises(core.RequestError, match="In app"):
        core.client_command("x", 1, "hi", "background", None, 60)
    turn = core.turn_of("hi", [["act", "Reviewed, went on"], ["act", "Clicking “Save”"], ["done", "ok"]], "done")
    assert turn["did"] == "Clicking “Save”"


def test_a_sentence_not_meant_for_it_is_ignored_in_english_too(english):
    text = core.memory_text(core.Settings(), spoken=True)
    assert core.IGNORED in text and "microphone" in text


def test_what_the_english_texts_tell_the_user_to_say_works():
    assert core.voice_command("turn off") == "off"
    assert core.voice_command("stop") == "stop"
    assert core.remember_request("remember that I use Chrome") == "I use Chrome"
    assert instant.match("show the numbers").label and instant.match("click 7")
    kinds = {"record the routine Monday": "record", "stop recording": "stop", "run the routine Monday": "run"}
    assert {k: routines.parse(k).kind for k in kinds} == kinds


def test_portuguese_stays_as_written():
    assert i18n.set_language("pt-BR") == "pt-BR"
    assert core.describe_command("scroll 0 5")[1] == "Rolando a tela"
    assert i18n.tr("Rotina {name}: passo {i} de {n}", name="x", i=1, n=2) == "Rotina x: passo 1 de 2"


def test_auto_follows_the_system(monkeypatch):
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    assert i18n.set_language("auto") == "en"
    monkeypatch.setattr(i18n, "system_language", lambda: "pt-BR")
    assert i18n.set_language("auto") == "pt-BR"
    assert i18n.set_language("pt-BR") == "pt-BR"
