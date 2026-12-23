"""The window: its local HTTP server (127.0.0.1, behind a per-run token) and the Edge app window."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import freedive_core as core
import i18n
from i18n import tr
import sheet

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from typing import TYPE_CHECKING

from app_paths import APP_DIR, DATA, HISTORY, SETTINGS, TITLE

if TYPE_CHECKING:
    from freedive_app import FreeDive


def make_handler(fd: FreeDive):
    ui = (APP_DIR / "ui.html").read_bytes()
    logo = (APP_DIR / "logo.svg").read_bytes()
    # The taskbar shows the window's favicon, and Edge caches favicons by address:
    # the address carries the picture's hash, so a new icon is never an old one.
    icon = (APP_DIR / "icon.png").read_bytes()
    icon_path = f"/icon-{hashlib.sha256(icon).hexdigest()[:8]}.png"
    ui = ui.replace(b"/icon.png", icon_path.encode())
    logo_path = f"/logo-{hashlib.sha256(logo).hexdigest()[:8]}.svg"
    ui = ui.replace(b"/logo.svg", logo_path.encode())
    # In English the page carries the translations; "<" escaped: they sit in a <script>.
    english = ui.replace(b"/*EN*/null", json.dumps(i18n.EN, ensure_ascii=False).replace("<", "\\u003c").encode())
    csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
           "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    class Handler(BaseHTTPRequestHandler):
        server_version = "FreeDive"
        sys_version = ""

        def log_message(self, *_):
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", csp)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            # Only this server's own origin: no DNS rebinding, no other page.
            origin = self.headers.get("Origin")
            return self.headers.get("Host") == f"127.0.0.1:{fd.port}" and origin in (None, f"http://127.0.0.1:{fd.port}")

        def _authed(self) -> bool:
            return self._host_ok() and hmac.compare_digest(self.headers.get("X-FD", ""), fd.token)

        def do_GET(self):
            url = urlsplit(self.path)
            if not self._host_ok():
                return self._send(403, b"", "text/plain")
            if url.path == "/":
                token = parse_qs(url.query).get("t", [""])[0]
                # The token comes once, in the URL Edge opens; a reload has it in sessionStorage.
                return self._send(200, english if i18n.language() == "en" else ui, "text/html; charset=utf-8") if token in ("", fd.token) else self._send(403, b"", "text/plain")
            if url.path == logo_path:
                return self._send(200, logo, "image/svg+xml")
            if url.path == icon_path:
                return self._send(200, icon, "image/png")
            if not self._authed():
                return self._json({"error": tr("sem acesso")}, 403)
            if url.path == "/api/state":
                query = parse_qs(url.query)
                since = query.get("v", ["-1"])[0]
                if query.get("wait") == ["1"] and since.lstrip("-").isdigit():
                    fd.wait_change(int(since))
                return self._json({"v": fd.v} if since == str(fd.v) else fd.state())
            if url.path == "/api/sheet/report":
                try:
                    return self._send(200, fd.sheet_report(), "text/csv; charset=utf-8")
                except core.RequestError as e:
                    return self._json({"error": str(e)}, 409)
            if url.path == "/api/shot":
                q = parse_qs(url.query)
                shot, which = q.get("id", [""])[0], q.get("w", [""])[0]
                path = HISTORY / f"{shot}-{which}.jpg"
                if shot.isdigit() and which in ("before", "after") and path.is_file():
                    return self._send(200, path.read_bytes(), "image/jpeg")
                return self._json({"error": tr("não encontrado")}, 404)
            if url.path == "/api/apps":
                try:
                    return self._json({"apps": core.apps_for_picker(osapi.visible_app_executables())})
                except OSError:
                    return self._json({"apps": []})
            return self._json({"error": tr("não encontrado")}, 404)

        def _voice(self):
            """A recording from the window: 16 kHz mono 16-bit PCM, at most a minute."""
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            limit = core.PCM_RATE * 2 * core.MAX_TALK_SECONDS + 1
            if not 0 <= size <= limit:
                return self._json({"error": tr("Fale no máximo {MAX_TALK_SECONDS} segundos por vez.",
                                              MAX_TALK_SECONDS=core.MAX_TALK_SECONDS)}, 413)
            pcm = self.rfile.read(size)
            try:
                text = fd.voice.transcribe(pcm, fd.settings, fd.keys)
            except core.RequestError as e:
                return self._json({"error": str(e)}, 409)
            except Exception as e:  # noqa: BLE001 - a network or model error, shown in the window
                return self._json({"error": tr("Não consegui transcrever: {e}", e=e)}, 502)
            return self._json({"text": text})

        def _agent(self):
            """Another AI on this PC (mcp_server.py): its own token, and only these requests."""
            if not (self._host_ok() and fd.agent_ok(self.headers.get("X-FD-Agent", ""))) or self.headers.get("Origin"):
                return self._json({"error": tr("sem acesso")}, 403)
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(max(size, 0), 65536)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json({"error": tr("pedido inválido")}, 400)
            try:
                return self._json(fd.agent_call(body))
            except core.RequestError as e:  # ConsentNeeded too: only the window can give it
                return self._json({"error": str(e)}, 409)

        def _sheet(self):
            """A spreadsheet the user picked: its bytes, its name and the routine in the query."""
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if not 0 < size <= sheet.MAX_BYTES:
                self.close_connection = True
                return self._json({"error": tr("A planilha passa de 5 MB. Divida em partes.")}, 413)
            data = self.rfile.read(size)
            q = parse_qs(urlsplit(self.path).query)
            try:
                fd.sheet_load(q.get("name", [""])[0], q.get("file", [""])[0], data)
            except core.RequestError as e:
                return self._json({"error": str(e)}, 409)
            return self._json({"ok": True})

        def _live_audio(self):
            """A slice of the microphone in Live mode: 24 kHz PCM16, at most 2 s."""
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if not 0 < size <= core.LIVE_RATE * 2 * 2 or size % 2:
                return self._json({"error": tr("áudio inválido")}, 400)
            pcm = self.rfile.read(size)
            try:
                fd.live.feed(pcm)
            except core.RequestError as e:
                return self._json({"error": str(e)}, 409)
            return self._json({"ok": True})

        def do_POST(self):
            if urlsplit(self.path).path == "/api/agent":
                return self._agent()
            if not self._authed():
                return self._json({"error": tr("sem acesso")}, 403)
            if urlsplit(self.path).path == "/api/voice":
                return self._voice()
            if urlsplit(self.path).path == "/api/live/audio":
                return self._live_audio()
            if urlsplit(self.path).path == "/api/sheet/load":
                return self._sheet()
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(size, 65536)) or b"{}") if size else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json({"error": tr("pedido inválido")}, 400)
            path = urlsplit(self.path).path
            try:
                if path == "/api/run":
                    fd.start_run(str(body.get("text") or ""), str(body.get("mode") or "dry-run"), body.get("app") or None)
                elif path == "/api/lesson/teach":
                    fd.teach_start(str(body.get("name") or ""))
                elif path == "/api/lesson/suggestion":
                    fd.suggestion(str(body.get("key") or ""), body.get("accept") is True)
                elif path == "/api/agents":
                    fd.allow_agents(body.get("on") is True)
                elif path == "/api/sheet/run":
                    cols = body.get("columns")
                    fd.sheet_run(str(body.get("id") or ""), cols if isinstance(cols, dict) else {},
                                 str(body.get("mode") or ""), body.get("app") or None)
                elif path == "/api/sheet/close":
                    fd.sheet_close()
                elif path == "/api/lesson/done":
                    fd.teach_stop()
                elif path == "/api/lesson/delete":
                    if not fd.lesson_delete(str(body.get("name") or "")):
                        raise core.RequestError(tr("Não achei a rotina “{name}”.", name=body.get("name")))
                elif path == "/api/consent":
                    fd.accept_drive_terms(body.get("drive") is True)
                elif path == "/api/stop":
                    fd.stop_run()
                elif path == "/api/settings":
                    before = i18n.language()
                    fp = fd.apply_settings(body)
                    return self._json({"ok": True, "key_fp": fp, "reload": i18n.language() != before})
                elif path == "/api/theme":
                    fd.set_theme(str(body.get("theme")))
                elif path == "/api/mode":
                    fd.set_mode(str(body.get("mode")))
                elif path == "/api/live/start":
                    fd.start_live(str(body.get("mode") or "dry-run"), body.get("app") or None)
                elif path == "/api/update":
                    choice = body.get("check")
                    if choice not in ("on", "off"):
                        raise core.RequestError(tr("Escolha sim ou não."))
                    with fd.lock:
                        fd.settings.update_check = choice
                        core.save_settings(SETTINGS, fd.settings)
                    fd.check_update(force=True)
                    fd.bump()
                elif path == "/api/memory":
                    fd.memory(body)
                elif path == "/api/confirm":
                    fd.answer(str(body.get("id") or ""), body.get("approved") is True)
                elif path == "/api/live/stop":
                    fd.live.stop()
                elif path == "/api/speaking":
                    # The window started or stopped reading a reply aloud: the mic hears it.
                    fd.local_live.echo.speaking(body.get("on") is True, time.monotonic())
                elif path == "/api/dev/bar" and os.environ.get("FREEDIVE_DEV") == "1":
                    # Development only: text as if typed in the bar and Enter, to test it.
                    fd.bar_submit(str(body.get("text") or ""))
                elif path == "/api/voice/install":
                    fd.voice.install(str(body.get("model") or fd.settings.voice_model))
                elif path == "/api/voice/warm":
                    fd.voice.warm(fd.settings)
                else:
                    return self._json({"error": tr("não encontrado")}, 404)
            except core.ConsentNeeded as e:
                return self._json({"error": str(e), "consent": "drive"}, 409)
            except core.RequestError as e:
                return self._json({"error": str(e)}, 409)
            except OSError as e:
                return self._json({"error": str(e)}, 500)
            return self._json({"ok": True})

    return Handler


PORT_FILE = DATA / "window-port.txt"


class ExclusiveServer(ThreadingHTTPServer):
    """No SO_REUSEADDR: on Windows it lets a second socket bind a port that is
    already listening. Exclusive use instead, so a taken port fails to bind."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def window_server(handler) -> ExclusiveServer:
    """The window's server, on the same port as last time when it is free.

    Edge keeps the microphone permission per origin, port included: a new
    port each run meant a new question each run, and Live stopped on it."""
    try:
        port = core.saved_port(PORT_FILE.read_text(encoding="utf-8"))
    except OSError:
        port = None
    server = None
    if port:
        try:
            server = ExclusiveServer(("127.0.0.1", port), handler)
        except OSError:  # taken by something else: any free one
            server = None
    if server is None:
        server = ExclusiveServer(("127.0.0.1", 0), handler)
    try:
        PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_FILE.write_text(str(server.server_address[1]), encoding="utf-8")
    except OSError:
        pass
    return server


def launch_window(fd: FreeDive) -> subprocess.Popen | None:
    edge = osapi.browser_path()
    if not edge:
        return None
    url = f"http://127.0.0.1:{fd.port}/?t={fd.token}"
    if os.environ.get("FREEDIVE_DEV") == "1":
        # Development only: the URL, so a second browser can open the same window.
        (DATA / "dev-url.txt").write_text(url, encoding="utf-8")
    profile = osapi.browser_profile(edge, DATA / "edge")
    profile.mkdir(parents=True, exist_ok=True)
    def dock_when_open() -> None:
        # A side panel by default: once the window is up, on the left edge,
        # top to taskbar. The user can move or resize it after that.
        for _ in range(100):
            if hwnd := osapi.find_app_window(TITLE):
                time.sleep(0.2)
                osapi.dock_left(hwnd)
                return
            time.sleep(0.1)

    threading.Thread(target=dock_when_open, daemon=True, name="dock").start()
    return subprocess.Popen([
        edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=448,900", "--window-position=0,0",
        "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
        "--disable-features=Translate,msEdgeSidebarV2,msHubApps,msUndersideButton,msEdgeTextPrediction,msEdgeComposeInline,msEditorProofing",
        "--disable-spell-checking", *osapi.BROWSER_EXTRA,
    ], **osapi.POPEN)
