"""Other AIs using this FreeDive (mcp_server.py), when the user allows it (mixed into FreeDive)."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import time

import freedive_core as core
from i18n import tr
import lessons
import routines

from app_brain import brain_python
from app_paths import AGENTS, APP_DIR, SETTINGS

AGENT_MODES = ("dry-run", "background", "drive")
MAX_WAIT_S = 50


class Agents:
    agent_token = ""  # "" while other AIs are not allowed
    agent_runs = False  # the request running now came from another AI: every question is the user's

    def open_door(self) -> None:
        """Write where this app listens, for mcp_server.py, or take it away."""
        if not self.settings.other_ais:
            self.close_door()
            return
        self.agent_token = secrets.token_urlsafe(32)
        AGENTS.parent.mkdir(parents=True, exist_ok=True)
        tmp = AGENTS.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"port": self.port, "token": self.agent_token}, f)
        os.replace(tmp, AGENTS)

    def close_door(self) -> None:
        self.agent_token = ""
        AGENTS.unlink(missing_ok=True)

    def allow_agents(self, on: bool) -> None:
        with self.lock:
            self.settings.other_ais = on
            core.save_settings(SETTINGS, self.settings)
        self.open_door()
        self.bump()

    def agents_state(self) -> dict:
        server = str(APP_DIR / "mcp_server.py")
        python = brain_python()
        return {"on": self.settings.other_ais, "command": f'claude mcp add freedive -- "{python}" "{server}"',
                "config": json.dumps({"mcpServers": {"freedive": {"command": python, "args": [server]}}}, indent=2)}

    def agent_ok(self, token: str) -> bool:
        return bool(self.agent_token) and hmac.compare_digest(token.encode(), self.agent_token.encode())

    def agent_call(self, body: dict) -> dict:
        op = body.get("op")
        if op == "run":
            return self._agent_run(str(body.get("text") or ""), str(body.get("mode") or "dry-run"), body.get("app"))
        if op == "status":
            ticket, wait = body.get("ticket"), body.get("wait")
            if type(ticket) is not int or ticket < 0:
                raise core.RequestError(tr("pedido inválido"))
            end = time.monotonic() + (min(max(wait, 0), MAX_WAIT_S) if type(wait) is int else 0)
            while self._busy() and not self.asks and time.monotonic() < end:
                time.sleep(0.2)
            return self._agent_status(ticket)
        if op == "routines":
            return {"routines": [{"name": n, "steps": list(v)} for n, v in self.settings.routines.items()]
                    + [{"name": n, "taught": True, "steps": len(v["steps"])} for n, v in self.lessons.items()]}
        if op == "stop":
            self.stop_run()
            return {"stopped": True}
        raise core.RequestError(tr("pedido inválido"))

    def _busy(self) -> bool:
        return self.running() or self.routine_running

    def _agent_run(self, text: str, mode: str, app: object) -> dict:
        if mode not in AGENT_MODES:
            raise core.RequestError(tr("Modo desconhecido: {mode}", mode=mode))
        rc = routines.parse(text)
        # Saved things outlive the request: only the user makes, changes or schedules them.
        if (rc is not None and rc.kind != "run") or core.remember_request(text) is not None or lessons.teaches(text) \
                or self.teaching is not None or self.lesson_wait is not None:
            raise core.RequestError(tr("Isso só o usuário pode pedir, na janela do FreeDive."))
        if self._busy() or self.asks:
            raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
        ticket = len(self.runs)
        self.start_run(text, mode, app if isinstance(app, str) and app else None, agent=True)
        return {"ticket": ticket, **self._agent_status(ticket)}

    def _agent_status(self, ticket: int) -> dict:
        with self.lock:
            runs = [{"request": r.text, "status": r.status, "result": r.title, "detail": r.detail,
                     "steps": [s[1] for s in r.steps][-30:]} for r in self.runs[ticket:][-10:]]
            waiting = [a["summary"] for a in self.asks.values() if a["deadline"] > time.time()]
        return {"finished": not self._busy() and not waiting, "waiting_for_user": waiting, "requests": runs}
