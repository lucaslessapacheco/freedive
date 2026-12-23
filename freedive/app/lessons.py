"""Taught routines: the user does a task once, FreeDive repeats it.

    "olha como eu faço o fechamento"  ...clicks and typing...  "pronto"
    "aprende a rotina fechamento", "watch me do the closing"

The client's recorder (`freedive-windows --teach`) says what was clicked and
typed, by the control's name; the brain repeats it without the model and asks
the model only for a step whose control is not there. This module is pure:
which request starts or ends a lesson, what a lesson file may hold, the parts
between two passwords, and each step in words.
"""

from __future__ import annotations

import hashlib
import json
import re

from i18n import tr
from instant import normalize
from routines import MAX_NAME, MAX_ROUTINES, name_of

MAX_STEPS = 80  # the brain's limit for one lesson
ACTIONS = ("press", "double", "right", "type", "key", "scroll", "unclear")
YOURS = "yours"  # a password field: the user types it each time
_TEXT = {"app": 200, "window": 200, "role": 64, "title": 200, "label": 200, "id": 200, "value": 2000}

_R = r"(?:a |uma |la |una |the )?(?:rotina|routine|rutina)"
_TEACH = re.compile(
    rf"^(?:aprende(?:r)?|aprenda|ensina(?:r)?|learn|teach|vou te ensinar|vou ensinar|let me teach you) {_R} (?P<name>.+)$"
)
_WATCH = re.compile(
    r"^(?:olha|olhe|observa|observe|veja|ve|presta atencao em|mira) (?:so )?como (?:eu |se )?(?:faco|faz|fazer|hago) (?P<name>.+)$"
    r"|^(?:watch me (?:do )?|watch how i (?:do )?|let me show you how to )(?P<en>.+)$"
)
_END = re.compile(
    r"^(?:pronto|terminei|acabei|e isso|para de gravar|parar de gravar|pare de gravar|para de olhar|done|i m done"
    r"|that s it|stop recording|stop watching|listo|ya esta)$"
)
_GO_ON = re.compile(r"^(?:continua(?:r)?|continue|pode continuar|segue|go on|continua la rutina|sigue)$")


def teaches(text: str) -> str:
    """The name of the routine a request wants to teach, or ""."""
    t = normalize(text)
    if m := _TEACH.match(t):
        return name_of(m.group("name"))
    if m := _WATCH.match(t):
        return name_of(re.sub(r"^(?:o|a|os|as|um|uma|the|el|la) ", "", m.group("name") or m.group("en")))
    return ""


def ends(text: str) -> bool:
    return bool(_END.match(normalize(text)))


def goes_on(text: str) -> bool:
    return bool(_GO_ON.match(normalize(text)))


REPEATS = 3  # the same request done this many times...
REPEAT_DAYS = 14  # ...in this many days is worth a routine
KEPT_REPEATS = 40


def count(repeats: object, text: str, now: float) -> dict[str, dict]:
    """The requests done lately, with this one counted. A request the user
    said no to ("no") stays in, so it is never suggested again."""
    out: dict[str, dict] = {}
    for k, v in (repeats.items() if isinstance(repeats, dict) else ()):
        if isinstance(v, dict) and isinstance(v.get("text"), str) and isinstance(v.get("at"), list):
            at = [t for t in v["at"] if type(t) in (int, float) and now - t < REPEAT_DAYS * 86400]
            if at or v.get("no"):
                out[k] = {"text": v["text"], "at": at, **({"no": True} if v.get("no") else {})}
    if key := normalize(text):
        old = out.pop(key, {"at": []})
        out[key] = {**old, "text": " ".join(text.split())[:300], "at": [*old["at"], now][-REPEATS:]}
    return dict(list(out.items())[-KEPT_REPEATS:])


def suggested(repeats: object, known: set[str]) -> dict | None:
    """The newest request worth teaching: its key, text and a name for it."""
    for k, v in reversed(list(repeats.items()) if isinstance(repeats, dict) else []):
        if isinstance(v, dict) and not v.get("no") and len(v.get("at") or []) >= REPEATS and name_of(k) not in known:
            return {"key": k, "text": v.get("text", k), "name": name_of(k)}
    return None


def step(d: object) -> dict | None:
    """One recorded step, only with what the protocol takes, or None."""
    if not isinstance(d, dict) or d.get("action") not in (*ACTIONS, YOURS):
        return None
    out: dict = {"action": d["action"]}
    for k, limit in _TEXT.items():
        v = d.get(k)
        if isinstance(v, str) and (v.strip() or k == "value"):
            out[k] = v[:limit]
    at = d.get("at")
    if isinstance(at, list) and len(at) == 2 and all(type(v) in (int, float) and 0 <= v <= 1 for v in at):
        out["at"] = at
    if type(d.get("ticks")) is int and abs(d["ticks"]) <= 100:
        out["ticks"] = d["ticks"]
    if d["action"] == YOURS:
        out.pop("value", None)
    return out


def recorded(kind: str, d: object, steps: list[dict]) -> None:
    """Add what the recorder said (`taught` or `yours`) to the steps so far."""
    if isinstance(d, dict) and kind == YOURS:
        d = dict(d, action=YOURS)
    if (s := step(d)) is not None and len(steps) < MAX_STEPS:
        steps.append(s)


def without_escapes(steps: list[dict]) -> list[dict]:
    """Esc twice ended the lesson: those keys were for FreeDive, not the task."""
    end = len(steps)
    while end and len(steps) - end < 2 and steps[end - 1].get("action") == "key" and steps[end - 1].get("value") == "escape":
        end -= 1
    return steps[:end]


def clean(saved: object) -> dict[str, dict]:
    """The lessons file, as loaded: name -> {"steps", "approved"}."""
    out: dict[str, dict] = {}
    if not isinstance(saved, dict):
        return out
    for k, v in list(saved.items())[:MAX_ROUTINES]:
        name = name_of(k)[:MAX_NAME] if isinstance(k, str) else ""
        raw = v.get("steps") if isinstance(v, dict) else None
        steps = [step(s) for s in raw[:MAX_STEPS]] if isinstance(raw, list) else []
        if name and steps and None not in steps:
            ok = v.get("approved")
            out[name] = {"steps": steps, "approved": ok if isinstance(ok, str) else ""}
    return out


def fingerprint(steps: list[dict]) -> str:
    """What the user approved: any change to the steps asks again."""
    return hashlib.sha256(json.dumps(steps, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def parts(steps: list[dict]) -> list[tuple[int, list[dict]]]:
    """The stretches FreeDive does by itself: (where it starts, its steps).
    Between two of them the user types a password."""
    out: list[tuple[int, list[dict]]] = []
    start = 0
    for i, s in enumerate([*steps, {"action": YOURS}]):
        if s["action"] == YOURS:
            out.append((start, steps[start:i]))
            start = i + 1
    return out


def apps(steps: list[dict]) -> list[str]:
    return list(dict.fromkeys(s["app"] for s in steps if s.get("app")))


def names(steps: list[dict]) -> set[str]:
    """The controls the user approved, as a question from the brain names them."""
    return {" ".join(s[k].split()).lower() for s in steps for k in ("title", "label", "id") if s.get(k)}


def approved_before(summary: str, steps: list[dict]) -> bool:
    """Is this question about a control of the approved lesson?"""
    m = re.search(r'\((?:[^"()]*)"((?:[^"\\]|\\.)*)"[^"]*\)\s*$', summary)
    return bool(m) and " ".join(re.sub(r"\\(.)", r"\1", m.group(1)).split()).lower() in names(steps)


def describe(s: dict) -> str:
    """One step for the user to read."""
    name = s.get("title") or s.get("label") or s.get("id") or ""
    a = s["action"]
    if a == YOURS:
        return tr("Você digita a senha")
    if a == "type":
        text = s.get("value", "")
        text = text if len(text) <= 60 else text[:57] + "..."
        return tr("Escrever “{text}” em “{name}”", text=text, name=name) if name else tr("Escrever “{text}”", text=text)
    if a == "key":
        return tr("Tecla {v}", v=s.get("value", ""))
    if a == "scroll":
        return tr("Rolar a tela")
    if a == "unclear":
        return tr("Clicar num ponto sem nome (a IA procura)")
    if a == "double":
        return tr("Clique duplo em “{name}”", name=name)
    if a == "right":
        return tr("Clicar com o botão direito em “{name}”", name=name)
    return tr("Clicar em “{name}”", name=name) if name else tr("Clicar no campo")
