"""The interface's language: Portuguese, as written in the code, or English.

Every text the user reads goes through tr("texto em português"); lang_en.json
holds the English of each one, and the window (ui.html) gets the same file.
A text that is missing there shows in Portuguese, and test_i18n.py fails.
Values go in by name: tr("Não achei {app}.", app=name).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

UI_LANGUAGES = ("auto", "pt-BR", "en")
EN: dict[str, str] = json.loads((Path(__file__).resolve().parent / "lang_en.json").read_text(encoding="utf-8"))
_english = False


def system_language() -> str:
    """What the computer speaks: "pt-BR" where it is Portuguese, else "en"."""
    if sys.platform == "win32":
        try:
            import ctypes

            return "pt-BR" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x16 else "en"
        except (AttributeError, OSError):
            return "pt-BR"
    name = next((v for k in ("LC_ALL", "LC_MESSAGES", "LANG") if (v := os.environ.get(k))), "")
    return "pt-BR" if name.lower().startswith("pt") else "en"


def set_language(choice: str) -> str:
    """"auto" follows the system; returns the language in use."""
    global _english
    lang = choice if choice in ("pt-BR", "en") else system_language()
    _english = lang == "en"
    return lang


def language() -> str:
    return "en" if _english else "pt-BR"


def tr(text: str, /, **values) -> str:
    if _english:
        text = EN.get(text, text)
    return text.format(**values) if values else text

