"""Where an installed FreeDive keeps its files, and the names the app shares."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import freedive_core as core

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi


HOME = Path(os.environ.get("FREEDIVE_HOME") or Path(__file__).resolve().parent.parent)
APP_DIR = Path(__file__).resolve().parent
DATA = HOME / "data"
SETTINGS = DATA / "settings.json"
LOGS = DATA / "logs"
RUNS = DATA / "runs"
HISTORY = DATA / "history"  # before/after pictures of the latest requests, on this PC only
HISTORY_KEEP = 20
MEMORY_FILE = DATA / "memory.txt"
LESSONS = DATA / "lessons.json"  # routines the user taught by doing them once
LESSON_RUN = DATA / "lesson-run.json"  # the one running now, for the client
AGENTS = DATA / "agents.json"  # where another AI finds this app, only while the user allows it
CHAT_MEMORY = DATA / "memory-chat.txt"  # what a question asked while a request runs gets as context
CLIENT = HOME / "bin" / osapi.CLIENT_EXE
TITLE = core.APP_NAME  # the page's <title>, and so the Edge window's
LANGUAGES = ("pt-BR", "auto", "en", "es")
