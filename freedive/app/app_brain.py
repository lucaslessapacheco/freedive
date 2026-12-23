"""The brain's process (the Python FreeDive engine), its keys and accounts."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import freedive_core as core
from i18n import tr

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from app_paths import DATA, HOME, LOGS, RUNS, TITLE


def brain_python() -> str:
    for p in (*osapi.runtime_python(HOME), Path(sys.executable).with_name("python.exe")):
        if p.exists():
            return str(p)
    return sys.executable


def read_keys() -> dict[str, str]:
    keys: dict[str, str] = {}
    for p in core.PROVIDERS.values():
        if p.key_env:
            try:
                if v := osapi.cred_read(core.CREDENTIAL_PREFIX + p.key_env):
                    keys[p.key_env] = v
            except OSError:
                pass
    return keys


def detect_accounts() -> dict[str, str]:
    """Agent CLIs signed in on this PC, by their own status commands (freedive.accounts).
    Only a category per CLI comes back; no output, no credential is read."""
    try:
        from freedive import accounts

        return accounts.detect()
    except Exception:  # noqa: BLE001 - an old brain, or no CLI support: nothing detected
        return {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def message_box(text: str) -> None:
    osapi.message_box(text, TITLE)


class Brain:
    """The FreeDive brain on loopback, started and stopped with the app."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.log_path = LOGS / "brain.log"

    def start(self, settings: core.Settings, keys: dict[str, str], accounts: dict[str, str] | None = None) -> None:
        self.stop()
        LOGS.mkdir(parents=True, exist_ok=True)
        RUNS.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        cmd = core.brain_command(brain_python(), settings, keys, self.port, str(RUNS))
        with open(self.log_path, "w", encoding="utf-8", errors="replace") as log:
            self.proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env=core.brain_env(dict(os.environ), keys, settings, accounts), **osapi.POPEN, cwd=str(DATA),
            )
        osapi.kill_child_with_me(self.proc)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(self.tail() or tr("o cérebro fechou ao iniciar"))
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.25)
        raise RuntimeError(tr("o cérebro demorou demais para iniciar"))

    def tail(self, n: int = 6) -> str:
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-n:])

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
