"""A task the user showed once: what they clicked and typed, step by step.

The client records it (`--teach`) by the control's role and name, never by
bare coordinates, and the app keeps it in a file on the user's PC. This module
checks a lesson that arrives (`input.text.append` `lesson`) and finds each
step's control in the live element table. server/lessons.py runs it.

Not a tasks/routines.py Routine: that one is built from what the model did and
never holds typed text. A lesson holds what the user typed themself, except in
a password field, which is never read: the app stops there and gives the
turn to the user.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..act.events import SCROLL_PX_PER_LINE
from ..commands import MAX_OPEN_CHARS, MAX_TYPE_CHARS, element_name, element_role, quote
from ..elements import ElementTable, _clean_text

MAX_STEPS = 80
ACTIONS = ("press", "double", "right", "type", "key", "scroll", "unclear")
ON_ELEMENT = ("press", "double", "right", "type")
# How far (as a share of the screen) a control may be from where it was when
# its name alone does not tell which one it is.
NEAR = 0.02
# "Inbox (3)" and "Inbox (12)" are the same control: a count in parentheses.
_COUNT = re.compile(r"\s*\(\d+\)")
_KEYS = re.compile(r"[a-z0-9]+(?:\+[a-z0-9]+)*")


@dataclass(frozen=True)
class Step:
    action: str
    app: str = ""  # the window's program ("msedge"), as `open` takes it
    window: str = ""  # its title when it was shown
    role: str = ""
    name: str = ""
    value: str = ""  # type: the whole text of the field; key: "return", "control+s"
    at: tuple[float, float] | None = None  # the control's centre, as a share of the screen
    ticks: int = 0  # scroll: wheel notches, + up, - down

    @classmethod
    def read(cls, d: object) -> Step:
        if not isinstance(d, dict) or d.get("action") not in ACTIONS:
            raise ValueError("invalid lesson step")
        action = d["action"]
        text = {k: _clean_text(d.get(k)) or "" for k in ("app", "window", "role")}
        name = element_name({k: v for k in ("title", "label", "id") if (v := _clean_text(d.get(k)))})
        value, at, ticks = d.get("value", ""), d.get("at"), d.get("ticks", 0)
        if not isinstance(value, str) or len(value) > MAX_TYPE_CHARS or len(text["app"]) > MAX_OPEN_CHARS:
            raise ValueError("invalid lesson text")
        if at is not None:
            if not (isinstance(at, list) and len(at) == 2 and all(type(v) in (int, float) and 0 <= v <= 1 for v in at)):
                raise ValueError("invalid lesson position")
            at = (float(at[0]), float(at[1]))
        if type(ticks) is not int or abs(ticks) > 100:
            raise ValueError("invalid lesson scroll")
        if action in ON_ELEMENT and not text["role"]:
            raise ValueError("a lesson step needs its control")
        if action == "key" and not _KEYS.fullmatch(value):
            raise ValueError("invalid lesson key")
        return cls(action, text["app"], text["window"], text["role"], name, value, at, ticks)

    def describe(self) -> str:
        """For the planner that repairs the step and for the log: no typed text."""
        what = f'{element_role({"role": self.role})} {quote(self.name)}' if self.name else self.role or "something"
        where = f" at about {self.at[0]:.0%} across and {self.at[1]:.0%} down the screen" if self.at else ""
        return {
            "press": f"click the {what}{'' if self.name else where}",
            "double": f"double-click the {what}{'' if self.name else where}",
            "right": f"right-click the {what}{'' if self.name else where}",
            "type": f"fill in the {what}{'' if self.name else where}",
            "key": f"press {self.value}",
            "scroll": "scroll " + ("up" if self.ticks > 0 else "down"),
            "unclear": f"click the spot{where}, which had no name",
        }[self.action]

    def find(self, table: ElementTable) -> tuple[int, dict] | None:
        """The one enabled control this step means, or None: the exact name,
        else the same name with another count. Several with that name: the one
        where it was, when only one is there."""
        same = [(n, el) for n, el in table.elements.items() if el["role"] == self.role and el.get("enabled") is not False]
        for key in (lambda s: s, lambda s: _COUNT.sub("", s)) if self.name else (lambda s: s,):
            hits = [(n, el) for n, el in same if key(element_name(el)) == key(self.name)]
            if len(hits) == 1 and self.name and not table.truncated:
                return hits[0]
            near = [(n, el) for n, el in hits if self._near(el, table)]
            if len(near) == 1:
                return near[0]
            if hits:
                return None  # it is there, but not which: never guess
        return None

    def _near(self, el: dict, table: ElementTable) -> bool:
        if self.at is None:
            return False
        x, y = (el["x"] + el["w"] / 2) / table.width, (el["y"] + el["h"] / 2) / table.height
        return abs(x - self.at[0]) <= NEAR and abs(y - self.at[1]) <= NEAR

    def line(self, table: ElementTable | None) -> str | None:
        """The command for this step on the live screen; None: not there."""
        if self.action == "key":
            return f"press {self.value}"
        if self.action == "scroll" and table is not None:
            x, y = self.at or (0.5, 0.5)
            return f"scroll {round(x * (table.width - 1))} {round(y * (table.height - 1))} 0 {-self.ticks * SCROLL_PX_PER_LINE}"
        if self.action not in ON_ELEMENT or table is None or (hit := self.find(table)) is None:
            return None
        n, el = hit
        if self.action == "press":
            return f"press #{n}"
        if self.action == "type":
            return f"type #{n} {quote(self.value)}"
        x, y = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
        return f"double {x} {y}" if self.action == "double" else f"click {x} {y} right"


@dataclass(frozen=True)
class Lesson:
    name: str
    steps: tuple[Step, ...]

    @classmethod
    def read(cls, d: object) -> Lesson:
        if not isinstance(d, dict) or set(d) != {"name", "steps"}:
            raise ValueError("invalid lesson")
        name, steps = _clean_text(d["name"]), d["steps"]
        if not name or not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            raise ValueError("invalid lesson")
        return cls(name, tuple(Step.read(s) for s in steps))
